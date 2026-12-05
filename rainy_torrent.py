"""RAINY TORRENT desktop client."""
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import queue
import re
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from urllib.parse import parse_qsl, quote, urlencode, urljoin, urlsplit, urlunsplit
from urllib.request import Request, urlopen
import xml.etree.ElementTree as ET

APP_NAME = "RAINY TORRENT"
DATA = Path(os.environ.get("LOCALAPPDATA") or Path.home() / ".local/share") / "RainyTorrent"
MAX_RESPONSE = 12 * 1024 * 1024


@dataclass(frozen=True)
class Result:
    title: str
    url: str
    source: str
    seeds: int = -1
    size: int = -1


def fetch(url):
    if urlsplit(url).scheme not in ("https", "http"):
        raise ValueError("HTTP эсвэл HTTPS хаяг шаардлагатай.")
    with urlopen(Request(url, headers={"User-Agent": "RainyTorrent/1.0"}), timeout=12) as response:
        data = response.read(MAX_RESPONSE + 1)
    if len(data) > MAX_RESPONSE:
        raise ValueError("Эх сурвалжийн хариу хэт том байна.")
    return data


def words(value):
    return re.findall(r"[^\W_]+", value.casefold())


def number(value):
    try:
        return int(value)
    except (ValueError, TypeError):
        return -1


def usable(url):
    return bool(url) and (
        url.startswith("magnet:?xt=")
        or (urlsplit(url).scheme in ("http", "https") and urlsplit(url).hostname)
    ) and not any(char.isspace() for char in url)


def match_rank(query, result):
    wanted, title = words(query), words(result.title)
    if not wanted or not set(wanted).issubset(title):
        return 0
    if wanted == title:
        return 3
    width = len(wanted)
    return 2 if any(title[i:i + width] == wanted for i in range(len(title))) else 1


def ranked(query, results):
    unique = {}
    for result in sorted(results, key=lambda row: (-match_rank(query, row), -row.seeds,
                                                    row.title.casefold(), row.url)):
        if not usable(result.url) or not match_rank(query, result):
            continue
        key = result.url
        if key.startswith("magnet:"):
            hashes = dict(parse_qsl(urlsplit(key).query))
            key = hashes.get("xt", key).lower()
        unique.setdefault(key, result)
    return list(unique.values())


def archive_search(query):
    phrase = " ".join(words(query))
    params = [("q", f'title:("{phrase}") AND format:"Archive BitTorrent"'),
              ("fl[]", "identifier"), ("fl[]", "title"), ("rows", "35"), ("output", "json")]
    payload = json.loads(fetch("https://archive.org/advancedsearch.php?" + urlencode(params)))
    results = []
    for doc in payload["response"]["docs"]:
        slug = quote(doc["identifier"], safe="")
        results.append(Result(doc.get("title") or doc["identifier"],
                              f"https://archive.org/download/{slug}/{slug}_archive.torrent",
                              "Internet Archive"))
    return results


class Links(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links = []

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            href = dict(attrs).get("href") or ""
            if href.endswith(".iso.torrent"):
                self.links.append(href)


def ubuntu_search(version):
    url = f"https://releases.ubuntu.com/{version}/"
    parser = Links()
    parser.feed(fetch(url).decode("utf-8", errors="replace"))
    return [Result(Path(link).name.removesuffix(".iso.torrent"), urljoin(url, link),
                   "Ubuntu албан ёсны сайт") for link in parser.links]


def torznab_search(endpoint, query):
    parts = urlsplit(endpoint)
    params = [(key, value) for key, value in parse_qsl(parts.query) if key not in ("q", "t")]
    params.extend([("t", "search"), ("q", query)])
    root = ET.fromstring(fetch(urlunsplit(parts._replace(query=urlencode(params)))))
    if root.tag.lower() == "error":
        raise ValueError("Torznab хүсэлтийг хүлээж авсангүй.")
    results = []
    for item in root.findall(".//item"):
        attrs = {node.get("name"): node.get("value") for node in item.findall("{*}attr")}
        enclosure = item.find("enclosure")
        title = item.findtext("title")
        link = attrs.get("magneturl") or (enclosure.get("url") if enclosure is not None else None)
        link = link or item.findtext("link")
        if title and link:
            source = item.findtext("{*}indexer") or parts.hostname or "Torznab"
            size = item.findtext("size") or (enclosure.get("length") if enclosure is not None else None)
            results.append(Result(title, urljoin(endpoint, link.strip()), source,
                                  number(attrs.get("seeders")), number(size)))
    return results


def search_all(query, endpoints):
    providers = [("Internet Archive", archive_search, (query,))]
    if "ubuntu" in words(query):
        providers += [(f"Ubuntu {version}", ubuntu_search, (version,))
                      for version in ("24.04", "26.04")]
    providers += [(f"Torznab {i}", torznab_search, (url, query))
                  for i, url in enumerate(endpoints, 1)]
    found, failures = [], []
    with ThreadPoolExecutor(max_workers=8) as executor:
        jobs = {executor.submit(fn, *args): name for name, fn, args in providers}
        for job in as_completed(jobs):
            try:
                found.extend(job.result())
            except (OSError, ValueError, TypeError, KeyError, ET.ParseError):
                failures.append(jobs[job])
    return ranked(query, found), sorted(failures)


def read_json(path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def write_json(path, value):
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
    temp.replace(path)


class Engine:
    def __init__(self, libtorrent, directory):
        self.lt = libtorrent
        self.directory = directory
        self.directory.mkdir(parents=True, exist_ok=True)
        self.session = libtorrent.session()
        self.records = read_json(directory / "downloads.json", {})
        self.handles = {}
        self.restore_failed = 0
        for key, record in self.records.items():
            try:
                self.handles[key] = self.session.add_torrent(self.params(record))
            except (OSError, RuntimeError, ValueError):
                self.restore_failed += 1

    def params(self, record, payload=None):
        if record.get("magnet"):
            params = self.lt.parse_magnet_uri(record["magnet"])
        else:
            params = self.lt.add_torrent_params()
            params.ti = self.lt.torrent_info(payload if payload is not None else record["metadata"])
        params.save_path = record["folder"]
        params.flags &= ~self.lt.torrent_flags.auto_managed
        if record["paused"]:
            params.flags |= self.lt.torrent_flags.paused
        else:
            params.flags &= ~self.lt.torrent_flags.paused
        return params

    def add(self, title, folder, link="", payload=None):
        path = Path(folder).expanduser().resolve()
        path.mkdir(parents=True, exist_ok=True)
        magnet = link if link.startswith("magnet:") else ""
        record = {"name": title, "folder": str(path), "magnet": magnet, "paused": False}
        params = self.params(record, payload)
        hashes = params.info_hashes if magnet else params.ti.info_hashes()
        key = str(hashes.v1 if hashes.has_v1() else hashes.v2)
        if key in self.handles:
            return False
        if not magnet:
            meta = self.directory / f"{key}.torrent"
            meta.write_bytes(payload)
            record["metadata"] = str(meta)
        handle = self.session.add_torrent(params)
        records = {**self.records, key: record}
        try:
            write_json(self.directory / "downloads.json", records)
        except OSError:
            self.session.remove_torrent(handle)
            raise
        self.records, self.handles[key] = records, handle
        return True

    def toggle(self, key):
        record = self.records[key]
        records = {**self.records, key: {**record, "paused": not record["paused"]}}
        write_json(self.directory / "downloads.json", records)
        self.records = records
        if records[key]["paused"]:
            self.handles[key].pause()
        else:
            self.handles[key].resume()


def size_text(size):
    if size < 0:
        return "—"
    for unit in ("Б", "КБ", "МБ", "ГБ", "ТБ"):
        if size < 1024 or unit == "ТБ":
            return f"{size:.1f} {unit}"
        size /= 1024


class App:
    def __init__(self, root, engine):
        self.root, self.engine = root, engine
        self.events = queue.Queue()
        self.busy = False
        self.results = []
        self.settings = read_json(DATA / "settings.json", {})
        self.folder = tk.StringVar(value=self.settings.get("folder", str(Path.home() / "Downloads" / "RainyTorrent")))
        self.query = tk.StringVar()
        self.status = tk.StringVar(value=(
            f"{engine.restore_failed} таталтыг сэргээж чадсангүй." if engine.restore_failed
            else "Хайх зүйлээ нэрээр нь оруулна уу."))
        root.title(APP_NAME)
        root.geometry("1040x720")
        root.minsize(760, 580)
        root.configure(bg="#101d2b")
        style = ttk.Style(root)
        style.theme_use("clam")
        style.configure("TFrame", background="#101d2b")
        style.configure("TLabel", background="#101d2b", foreground="#e3eef8", padding=4)
        style.configure("Title.TLabel", font=("Segoe UI", 24, "bold"), foreground="#75e5cc")
        style.configure("TButton", padding=(10, 7))
        style.configure("Primary.TButton", background="#92e6d3", foreground="#10251f")
        style.configure("Treeview", rowheight=28)

        main = ttk.Frame(root, padding=20)
        main.pack(fill="both", expand=True)
        top = ttk.Frame(main)
        top.pack(fill="x")
        ttk.Label(top, text=APP_NAME, style="Title.TLabel").pack(side="left")
        ttk.Button(top, text="Эх сурвалж", command=self.configure_sources).pack(side="right")
        search = ttk.Frame(main)
        search.pack(fill="x", pady=(12, 5))
        self.entry = ttk.Entry(search, textvariable=self.query, font=("Segoe UI", 12))
        self.entry.pack(side="left", fill="x", expand=True, ipady=6)
        self.entry.bind("<Return>", lambda _event: self.start_search(True))
        ttk.Button(search, text="Хайх", command=lambda: self.start_search(False)).pack(side="left", padx=6)
        ttk.Button(search, text="Хайж татах", style="Primary.TButton",
                   command=lambda: self.start_search(True)).pack(side="left")
        ttk.Label(main, textvariable=self.status, wraplength=720).pack(anchor="w")
        self.result_list = self.table(main, [("Нэр", 360), ("Эх сурвалж", 150),
                                            ("Түгээгч", 75), ("Хэмжээ", 90)])
        self.result_list.bind("<Double-1>", lambda _event: self.download_selected())
        actions = ttk.Frame(main)
        actions.pack(fill="x", pady=5)
        ttk.Button(actions, text="Сонгосныг татах", command=self.download_selected).pack(side="left")
        ttk.Button(actions, text="Magnet нэмэх", command=self.add_magnet).pack(side="left", padx=6)
        ttk.Button(actions, text=".torrent нээх", command=self.add_file).pack(side="left")
        ttk.Button(actions, text="Хадгалах хавтас", command=self.pick_folder).pack(side="right")
        ttk.Label(main, textvariable=self.folder).pack(anchor="w")
        ttk.Label(main, text="Таталтууд").pack(anchor="w", pady=(4, 0))
        self.downloads = self.table(main, [("Нэр", 360), ("Явц", 75), ("Хурд", 105),
                                           ("Холболт", 75), ("Төлөв", 160)])
        ttk.Button(main, text="Зогсоох / Үргэлжлүүлэх", command=self.toggle).pack(anchor="w", pady=(6, 0))
        self.entry.focus_set()
        self.poll()

    def table(self, parent, headings):
        frame = ttk.Frame(parent)
        frame.pack(fill="both", expand=True)
        columns = tuple(str(i) for i in range(len(headings)))
        tree = ttk.Treeview(frame, columns=columns, show="headings", height=6, selectmode="browse")
        for key, (label, width) in zip(columns, headings):
            tree.heading(key, text=label)
            tree.column(key, width=width, minwidth=60, stretch=key == "0")
        scrollbar = ttk.Scrollbar(frame, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side="right", fill="y")
        tree.pack(side="left", fill="both", expand=True)
        return tree

    def configure_sources(self):
        window = tk.Toplevel(self.root)
        window.title("Хайлтын эх сурвалж")
        window.transient(self.root)
        ttk.Label(window, text="Internet Archive болон Ubuntu анхнаасаа холбогдсон.").pack(anchor="w", padx=10)
        ttk.Label(window, text="Torznab хаяг бүрийг шинэ мөрөнд бичнэ. API түлхүүрийг хаягт оруулж болно.").pack(anchor="w", padx=10)
        field = tk.Text(window, width=75, height=7)
        field.pack(fill="both", expand=True, padx=10, pady=6)
        field.insert("1.0", "\n".join(self.settings.get("endpoints", [])))
        def save():
            urls = list(dict.fromkeys(line.strip() for line in field.get("1.0", "end").splitlines() if line.strip()))
            if len(urls) > 16 or any(not usable(url) or url.startswith("magnet:") for url in urls):
                messagebox.showerror(APP_NAME, "16 хүртэлх HTTP/HTTPS хаяг оруулна уу.", parent=window)
                return
            self.settings["endpoints"] = urls
            if self.save_settings():
                window.destroy()
        ttk.Button(window, text="Хадгалах", command=save).pack(pady=8)

    def save_settings(self):
        try:
            write_json(DATA / "settings.json", self.settings)
            return True
        except OSError:
            messagebox.showerror(APP_NAME, "Тохиргоог хадгалж чадсангүй.")
            return False

    def pick_folder(self):
        path = filedialog.askdirectory()
        if path:
            self.folder.set(path)
            self.settings["folder"] = path
            self.save_settings()

    def work(self, job, done, message):
        if self.busy:
            return
        self.busy = True
        self.status.set(message)
        def run():
            try:
                self.events.put((done, job(), None))
            except Exception as error:
                self.events.put((None, None, error))
        threading.Thread(target=run, daemon=True).start()

    def start_search(self, automatic):
        query = self.query.get().strip()
        if self.busy or not words(query):
            return
        endpoints = self.settings.get("endpoints", [])
        def done(payload):
            self.results, errors = payload
            self.result_list.delete(*self.result_list.get_children())
            for index, row in enumerate(self.results):
                self.result_list.insert("", "end", iid=str(index), values=(
                    row.title, row.source, row.seeds if row.seeds >= 0 else "—", size_text(row.size)))
            suffix = f" Хариу өгөөгүй: {', '.join(errors)}." if errors else ""
            self.status.set(f"{len(self.results)} тохирох үр дүн." + suffix)
            if automatic:
                candidates = [row for row in self.results if match_rank(query, row) >= 2]
                if candidates:
                    self.begin_download(candidates, suffix=suffix)
                elif self.results:
                    self.status.set("Нэрийн дараалал зөрж байна. Жагсаалтаас сонгоно уу." + suffix)
        self.work(lambda: search_all(query, endpoints), done, "Эх сурвалжуудаас хайж байна…")

    def download_selected(self):
        selected = self.result_list.selection()
        if selected:
            self.begin_download([self.results[int(selected[0])]])

    def add_magnet(self):
        from tkinter import simpledialog
        link = simpledialog.askstring(APP_NAME, "Magnet холбоосоо оруулна уу.", parent=self.root)
        if link:
            link = link.strip()
            if not link.startswith("magnet:?xt=") or not usable(link):
                self.status.set("Magnet холбоос буруу байна.")
                return
            title = dict(parse_qsl(urlsplit(link).query)).get("dn", "Magnet")
            self.begin_download([Result(title, link, "Magnet")])

    def add_file(self):
        name = filedialog.askopenfilename(filetypes=[("Torrent файл", "*.torrent")])
        if name:
            self.begin_download([Result(Path(name).stem, "", "Файл")], file=Path(name))

    def begin_download(self, candidates, file=None, suffix=""):
        folder = self.folder.get()
        def job():
            for row in candidates[:5]:
                try:
                    if file:
                        with file.open("rb") as stream:
                            payload = stream.read(MAX_RESPONSE + 1)
                        if len(payload) > MAX_RESPONSE:
                            raise ValueError("Torrent файл хэт том.")
                    else:
                        payload = None if row.url.startswith("magnet:") else fetch(row.url)
                    added = self.engine.add(row.title, folder, row.url, payload)
                    return row.title, added
                except (OSError, RuntimeError, ValueError):
                    if len(candidates) == 1:
                        raise
            raise ValueError("Тохирох үр дүнгийн torrent мэдээллийг нээж чадсангүй.")
        def done(payload):
            title, added = payload
            prefix = "Таталт эхэллээ" if added else "Таталтын жагсаалтад байна"
            self.status.set(f"{prefix} · {title}" + suffix)
        self.work(job, done, "Torrent мэдээллийг нээж байна…")

    def toggle(self):
        selected = self.downloads.selection()
        if selected and not self.busy:
            try:
                self.engine.toggle(selected[0])
            except (OSError, RuntimeError):
                self.status.set("Таталтын төлөв солиход алдаа гарлаа.")

    def poll(self):
        while not self.events.empty():
            done, result, error = self.events.get_nowait()
            self.busy = False
            if error:
                self.status.set("Таталт эсвэл хайлтыг гүйцэтгэж чадсангүй. Файл, холболт, хавтсаа шалгана уу.")
            else:
                done(result)
        if not self.busy:
            for key, handle in self.engine.handles.items():
                if not handle.is_valid():
                    continue
                status = handle.status()
                record = self.engine.records[key]
                if status.errc.value():
                    state = "Таталтын алдаа"
                elif record["paused"]:
                    state = "Зогссон"
                elif status.is_seeding or status.is_finished:
                    state = "Татаж дууссан"
                elif not status.has_metadata:
                    state = "Мэдээлэл хүлээж байна"
                elif status.download_rate:
                    state = "Татаж байна"
                else:
                    state = "Холболт хүлээж байна"
                values = (status.name or record["name"], f"{status.progress:.1%}",
                          size_text(status.download_rate) + "/с", status.num_peers, state)
                if self.downloads.exists(key):
                    self.downloads.item(key, values=values)
                else:
                    self.downloads.insert("", "end", iid=key, values=values)
        self.root.after(350, self.poll)


def main():
    root = tk.Tk()
    root.withdraw()
    try:
        import libtorrent
        engine = Engine(libtorrent, DATA)
    except (ImportError, OSError, RuntimeError):
        messagebox.showerror(APP_NAME, "Таталтын хөдөлгүүрийг нээж чадсангүй.")
        root.destroy()
        return
    App(root, engine)
    root.deiconify()
    root.mainloop()


if __name__ == "__main__":
    main()
