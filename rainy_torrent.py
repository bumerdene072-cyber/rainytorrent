"""RAINY TORRENT desktop client."""
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from base64 import b32decode
from binascii import Error as BaseEncodingError
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import queue
import re
import subprocess
import sys
import threading
from time import monotonic
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from urllib.parse import parse_qsl, quote, unquote, urlencode, urljoin, urlsplit, urlunsplit
from urllib.request import Request, urlopen
import xml.etree.ElementTree as ET

APP_NAME = "RAINY TORRENT"
DATA = Path(os.environ.get("LOCALAPPDATA") or Path.home() / ".local/share") / "RainyTorrent"
MAX_RESPONSE = 12 * 1024 * 1024
OFFICIAL = {
    "Ubuntu": ("https://releases.ubuntu.com/24.04/", "https://releases.ubuntu.com/26.04/"),
    "Debian": ("https://cdimage.debian.org/debian-cd/current/amd64/bt-cd/",
               "https://cdimage.debian.org/debian-cd/current/amd64/bt-dvd/"),
    "Arch Linux": ("https://archlinux.org/download/",),
    "Linux Mint": ("https://linuxmint.com/download.php",),
    "Kali Linux": ("https://cdimage.kali.org/current/",),
}
FEEDS = {
    "FOSS Torrents": "https://fosstorrents.com/feed/torrents.xml",
    "LinuxTracker": "https://rss.linuxtracker.org/feed.xml",
    "Academic Torrents": "https://academictorrents.com/rss.xml",
}
BUILTIN_NAMES = ("Internet Archive", *FEEDS, *OFFICIAL)
_CACHE = {}
_CACHE_LOCK = threading.Lock()


@dataclass(frozen=True)
class Result:
    title: str
    url: str
    source: str
    seeds: int = -1
    size: int = -1
    infohash: str = ""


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
    if not url or any(char.isspace() for char in url):
        return False
    try:
        parts = urlsplit(url)
        if parts.scheme == "magnet":
            return any(key == "xt" and value.lower().startswith(("urn:btih:", "urn:btmh:"))
                       for key, value in parse_qsl(parts.query))
        return parts.scheme in ("http", "https") and bool(parts.hostname)
    except ValueError:
        return False


def hash_key(value):
    value = value.lower().removeprefix("urn:btih:").removeprefix("urn:btmh:")
    if re.fullmatch(r"[0-9a-f]{40}|1220[0-9a-f]{64}", value):
        return value
    if re.fullmatch(r"[a-z2-7]{32}", value):
        try:
            return b32decode(value.upper()).hex()
        except BaseEncodingError:
            return ""
    return ""


def result_identity(result):
    if result.infohash:
        key = hash_key(result.infohash)
        if key:
            return key
    if result.url.startswith("magnet:"):
        hashes = [hash_key(value) for key, value in parse_qsl(urlsplit(result.url).query)
                  if key == "xt"]
        return next((item for item in hashes if len(item) == 40),
                    next((item for item in hashes if item), result.url))
    return result.url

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
        unique.setdefault(result_identity(result), result)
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
            href = dict(attrs).get("href")
            if href:
                self.links.append(href)


def cached_fetch(url):
    with _CACHE_LOCK:
        entry = _CACHE.get(url)
    if entry and monotonic() - entry[0] < 240:
        return entry[1]
    data = fetch(url)
    with _CACHE_LOCK:
        if len(_CACHE) >= 64:
            _CACHE.pop(next(iter(_CACHE)))
        _CACHE[url] = (monotonic(), data)
    return data


def html_links(url):
    parser = Links()
    parser.feed(cached_fetch(url).decode("utf-8", errors="replace"))
    return [urljoin(url, href) for href in parser.links]


def catalog_page(name, url):
    results = []
    for link in html_links(url):
        path = unquote(urlsplit(link).path)
        file = Path(path).name
        if path.lower().endswith(".torrent") and usable(link):
            title = re.sub(r"\.(iso|img|7z|zip)\.torrent$", "", file, flags=re.I)
            title = title.removesuffix(".torrent").replace("linuxmint-", "Linux Mint-")
            results.append(Result(title.replace("-", " "), link, name))
        elif name == "Arch Linux" and re.fullmatch(r"/releng/releases/[0-9.]+/torrent/", path):
            results.append(Result(f"Arch Linux {path.split('/')[3]} x86_64", link, name))
    return results


def official_catalog(name, urls):
    if name == "Linux Mint":
        mint_pages = html_links(urls[0])
        urls = list(dict.fromkeys(link for link in mint_pages if
            urlsplit(link).hostname in ("linuxmint.com", "www.linuxmint.com")
            and urlsplit(link).path == "/edition.php"))[:8]
    results = []
    with ThreadPoolExecutor(max_workers=4) as pool:
        jobs = [pool.submit(catalog_page, name, url) for url in urls]
        for job in as_completed(jobs):
            try:
                results.extend(job.result())
            except (OSError, ValueError):
                continue
    if not results:
        raise ValueError("Каталогоос torrent холбоос олдсонгүй.")
    return results


def feed_results(data, endpoint, source=None):
    root = ET.fromstring(data)
    if root.tag.lower() == "error":
        raise ValueError("Эх сурвалж хүсэлтийг хүлээж авсангүй.")
    results = []
    for item in root.findall(".//{*}item") + root.findall(".//{*}entry"):
        attrs = {node.get("name"): node.get("value") for node in item.findall("{*}attr")}
        enclosure = item.find("{*}enclosure")
        if enclosure is None:
            enclosure = item.find("{*}link[@rel='enclosure']")
        title = item.findtext("{*}title")
        link = attrs.get("magneturl")
        if not link and enclosure is not None:
            link = enclosure.get("url") or enclosure.get("href")
        if not link:
            link = item.findtext("{*}link")
            if source and link and not (link.startswith("magnet:") or
                                        urlsplit(link).path.endswith(".torrent")):
                link = None
        if title and link:
            indexer = source or item.findtext("{*}indexer") or urlsplit(endpoint).hostname or "Torznab"
            size = item.findtext("{*}size") or (enclosure.get("length") if enclosure is not None else None)
            results.append(Result(title, urljoin(endpoint, link.strip()), indexer,
                                  number(attrs.get("seeders") or item.findtext("{*}seeders")),
                                  number(size), attrs.get("infohash") or ""))
    return results


def torznab_search(endpoint, query):
    parts = urlsplit(endpoint)
    params = [(key, value) for key, value in parse_qsl(parts.query) if key not in ("q", "t")]
    params.extend([("t", "search"), ("q", query)])
    url = urlunsplit(parts._replace(query=urlencode(params)))
    return feed_results(fetch(url), endpoint)


def rss_catalog(name, endpoint):
    return feed_results(cached_fetch(endpoint), endpoint, name)


def providers_for(endpoints, feeds, query):
    providers = [("Internet Archive", archive_search, (query,))]
    providers.extend((name, rss_catalog, (name, url)) for name, url in FEEDS.items())
    providers.extend((name, official_catalog, (name, urls)) for name, urls in OFFICIAL.items())
    providers.extend((f"Torznab {i}", torznab_search, (url, query))
                     for i, url in enumerate(endpoints, 1))
    providers.extend((f"RSS {i} · {urlsplit(url).hostname}", rss_catalog,
                      (f"RSS {i} · {urlsplit(url).hostname}", url))
                     for i, url in enumerate(feeds, 1))
    return providers


def search_all(query, endpoints=(), feeds=(), progress=None):
    providers = providers_for(endpoints, feeds, query)
    found, states = [], {}
    with ThreadPoolExecutor(max_workers=min(18, len(providers))) as executor:
        jobs = {executor.submit(fn, *args): name for name, fn, args in providers}
        for job in as_completed(jobs):
            name = jobs[job]
            try:
                rows = job.result()
                found.extend(rows)
                states[name] = len(ranked(query, rows))
            except (OSError, ValueError, TypeError, KeyError, ET.ParseError):
                states[name] = None
            if progress:
                progress(name, states[name], ranked(query, found))
    return ranked(query, found), states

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
        self.session.apply_settings({
            "enable_dht": True,
            "enable_lsd": True,
            "download_rate_limit": 0,
            "upload_rate_limit": 0,
            "connections_limit": 450,
        })
        self.session.resume()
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
        self.records = records
        self.handles[key] = handle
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
        self.searching = False
        self.results = []
        self.visible_results = {}
        self.source_states = {}
        self.settings = read_json(DATA / "settings.json", {})
        self.folder = tk.StringVar(value=self.settings.get("folder", str(Path.home() / "Downloads" / "RainyTorrent")))
        self.query = tk.StringVar()
        self.status = tk.StringVar(value=(
            f"{engine.restore_failed} таталтыг сэргээж чадсангүй." if engine.restore_failed
            else "Хайх зүйлээ нэрээр нь бичнэ үү."))
        self.match_count = tk.StringVar(value="Нэрээр хайна уу")
        self.source_count = tk.StringVar()
        self.transfer_stats = tk.StringVar(value="↓ 0 Б/с    ↑ 0 Б/с")
        self.download_count = tk.StringVar(value="0 идэвхтэй таталт")
        self.detail_title = tk.StringVar(value="Таталт сонгоно уу")
        self.detail_info = tk.StringVar(value="Сонгосон таталтын хэмжээ, хурд, үлдсэн хугацаа энд харагдана.")
        self.detail_percent = tk.StringVar(value="—")
        self.result_order = tk.StringVar(value="Тохирлоор")
        self.source_filter = tk.StringVar(value="Бүх эх сурвалж")
        self.page_name = "Хайлт"
        root.title(APP_NAME)
        root.geometry("1210x795")
        root.minsize(905, 650)
        root.configure(bg="#0b111a")
        self.style = ttk.Style(root)
        self.style.theme_use("clam")
        self.style.configure(".", font=("Segoe UI", 10), background="#0b111a", foreground="#edf4fc")
        self.style.configure("TFrame", background="#0b111a")
        self.style.configure("Card.TFrame", background="#142031")
        self.style.configure("Side.TFrame", background="#101a28")
        self.style.configure("TLabel", background="#0b111a", foreground="#edf4fc")
        self.style.configure("Muted.TLabel", foreground="#a4b5c9")
        self.style.configure("Side.TLabel", background="#101a28", foreground="#b9cbe0")
        self.style.configure("Brand.TLabel", background="#101a28", foreground="#72efd9", font=("Segoe UI", 15, "bold"))
        self.style.configure("Title.TLabel", font=("Segoe UI", 28, "bold"))
        self.style.configure("Section.TLabel", font=("Segoe UI", 13, "bold"))
        self.style.configure("Detail.TLabel", background="#142031", foreground="#edf4fc")
        self.style.configure("DetailTitle.TLabel", background="#142031", foreground="#edf4fc", font=("Segoe UI", 13, "bold"))
        self.style.configure("Percent.TLabel", background="#142031", foreground="#72efd9", font=("Segoe UI", 22, "bold"))
        self.style.configure("TButton", padding=(13, 8), background="#213249", foreground="#edf4fc",
                             borderwidth=0, focuscolor="#72efd9")
        self.style.map("TButton", background=[("active", "#29425d"), ("disabled", "#172437")],
                       foreground=[("disabled", "#8094ad")])
        self.style.configure("Primary.TButton", background="#72efd9", foreground="#092823", font=("Segoe UI", 10, "bold"))
        self.style.map("Primary.TButton", background=[("active", "#a2faeb"), ("disabled", "#203c40")])
        self.style.configure("Nav.TButton", anchor="w", background="#101a28")
        self.style.configure("ActiveNav.TButton", anchor="w", background="#20364a", foreground="#82f4df")
        self.style.configure("TEntry", fieldbackground="#142031", foreground="#edf4fc", insertcolor="#72efd9",
                             bordercolor="#304256", lightcolor="#304256", darkcolor="#304256", padding=8)
        self.style.configure("TCombobox", fieldbackground="#142031", foreground="#edf4fc",
                             arrowcolor="#72efd9", background="#213249", padding=4)
        self.style.map("TCombobox", fieldbackground=[("readonly", "#142031")],
                       foreground=[("readonly", "#edf4fc")])
        root.option_add("*TCombobox*Listbox.background", "#142031")
        root.option_add("*TCombobox*Listbox.foreground", "#edf4fc")
        root.option_add("*TCombobox*Listbox.selectBackground", "#26496a")
        self.style.configure("Treeview", rowheight=36, background="#131e2e", fieldbackground="#131e2e",
                             foreground="#edf4fc", borderwidth=0)
        self.style.configure("Treeview.Heading", background="#22334a", foreground="#d4e6f7",
                             borderwidth=0, padding=(8, 8), font=("Segoe UI", 10, "bold"))
        self.style.map("Treeview", background=[("selected", "#26496a")], foreground=[("selected", "#ffffff")])
        self.style.map("Treeview.Heading", background=[("active", "#2d4964")])
        self.style.configure("Horizontal.TProgressbar", troughcolor="#26394d", background="#72efd9",
                             borderwidth=0, lightcolor="#72efd9", darkcolor="#72efd9", thickness=10)
        self.style.configure("Vertical.TScrollbar", background="#31475e", troughcolor="#131e2e",
                             arrowcolor="#b7cde1", borderwidth=0)

        side = ttk.Frame(root, style="Side.TFrame", padding=(15, 23), width=178)
        side.pack(side="left", fill="y")
        side.pack_propagate(False)
        ttk.Label(side, text="RAINY\nTORRENT", style="Brand.TLabel", justify="left").pack(anchor="w", padx=9, pady=(3, 27))
        self.nav = {}
        for label in ("Хайлт", "Таталтууд", "Эх сурвалж"):
            button = ttk.Button(side, text=label, style="Nav.TButton", command=lambda name=label: self.show_page(name))
            button.pack(fill="x", pady=3)
            self.nav[label] = button
        ttk.Label(side, textvariable=self.source_count, style="Side.TLabel", wraplength=145).pack(side="bottom", anchor="w", padx=8)

        main = ttk.Frame(root, padding=(27, 22, 27, 15))
        main.pack(side="left", fill="both", expand=True)
        bottom = ttk.Frame(main)
        bottom.pack(side="bottom", fill="x", pady=(12, 0))
        ttk.Label(bottom, textvariable=self.transfer_stats, foreground="#72efd9").pack(side="right")
        ttk.Label(bottom, textvariable=self.download_count, style="Muted.TLabel").pack(side="left")
        self.pages = {}
        for name in self.nav:
            self.pages[name] = ttk.Frame(main)

        search = self.pages["Хайлт"]
        ttk.Label(search, text="Torrent хайх", style="Title.TLabel").pack(anchor="w")
        ttk.Label(search, textvariable=self.status, style="Muted.TLabel", wraplength=660).pack(anchor="w", pady=(5, 15))
        bar = ttk.Frame(search)
        bar.pack(fill="x")
        self.entry = ttk.Entry(bar, textvariable=self.query, font=("Segoe UI", 13))
        self.entry.pack(side="left", fill="x", expand=True)
        self.entry.bind("<Return>", lambda _event: self.start_search(True))
        self.search_button = ttk.Button(bar, text="Хайх", command=lambda: self.start_search(False))
        self.search_button.pack(side="left", padx=7)
        self.auto_button = ttk.Button(bar, text="Хайж татах", style="Primary.TButton",
                                      command=lambda: self.start_search(True))
        self.auto_button.pack(side="left")
        examples = ttk.Frame(search)
        examples.pack(fill="x", pady=(8, 17))
        for label, query in (("Ubuntu", "Ubuntu 26.04 desktop"), ("Linux Mint", "Linux Mint Cinnamon"),
                             ("Debian", "Debian amd64 netinst"), ("Arch Linux", "Arch Linux")):
            ttk.Button(examples, text=label, command=lambda value=query: self.quick_search(value)).pack(side="left", padx=(0, 7))
        filters = ttk.Frame(search)
        filters.pack(fill="x", pady=(0, 8))
        ttk.Label(filters, textvariable=self.match_count, style="Section.TLabel").pack(side="left")
        order = ttk.Combobox(filters, state="readonly", textvariable=self.result_order,
                             values=("Тохирлоор", "Түгээгчээр", "Хэмжээ ихээс"), width=14)
        order.pack(side="right")
        order.bind("<<ComboboxSelected>>", lambda _event: self.render_results())
        self.source_combo = ttk.Combobox(filters, state="readonly", textvariable=self.source_filter, width=19,
                                         values=("Бүх эх сурвалж",))
        self.source_combo.pack(side="right", padx=8)
        self.source_combo.bind("<<ComboboxSelected>>", lambda _event: self.render_results())
        self.result_list = self.table(search, [("Нэр", 330), ("Эх сурвалж", 145),
                                              ("Түгээгч", 75), ("Хэмжээ", 85)])
        self.result_list.bind("<Double-1>", lambda _event: self.download_selected())
        actions = ttk.Frame(search)
        actions.pack(fill="x", pady=(9, 0))
        ttk.Button(actions, text="Сонгосныг татах", style="Primary.TButton",
                   command=self.download_selected).pack(side="right")
        ttk.Button(actions, text="Magnet нэмэх", command=self.add_magnet).pack(side="left")
        ttk.Button(actions, text=".torrent нээх", command=self.add_file).pack(side="left", padx=6)

        downloads = self.pages["Таталтууд"]
        ttk.Label(downloads, text="Таталтууд", style="Title.TLabel").pack(anchor="w", pady=(0, 10))
        details = ttk.Frame(downloads, style="Card.TFrame", padding=16)
        details.pack(fill="x", pady=(0, 14))
        ttk.Label(details, textvariable=self.detail_percent, style="Percent.TLabel").pack(side="right", padx=(14, 0), anchor="n")
        info = ttk.Frame(details, style="Card.TFrame")
        info.pack(side="left", fill="x", expand=True)
        ttk.Label(info, textvariable=self.detail_title, style="DetailTitle.TLabel", wraplength=610).pack(anchor="w")
        self.download_bar = ttk.Progressbar(info, maximum=100)
        self.download_bar.pack(fill="x", pady=10)
        ttk.Label(info, textvariable=self.detail_info, style="Detail.TLabel", wraplength=610).pack(anchor="w")
        self.download_status = tk.StringVar()
        ttk.Label(downloads, textvariable=self.download_status, style="Muted.TLabel", wraplength=660).pack(anchor="w", pady=(0, 8))
        self.downloads = self.table(downloads, [("Нэр", 275), ("Явц", 65), ("Хурд", 90), ("Үлдсэн", 70),
                                                ("Түгээгч", 68), ("Төлөв", 122)])
        self.downloads.bind("<<TreeviewSelect>>", lambda _event: self.render_transfers())
        controls = ttk.Frame(downloads)
        controls.pack(fill="x", pady=(9, 0))
        self.toggle_button = ttk.Button(controls, text="Түр зогсоох", command=self.toggle)
        self.toggle_button.pack(side="left")
        ttk.Button(controls, text="Хавтас нээх", command=self.open_folder).pack(side="left", padx=7)
        ttk.Button(controls, text="Хадгалах хавтас", command=self.pick_folder).pack(side="right")
        ttk.Label(downloads, textvariable=self.folder, style="Muted.TLabel", wraplength=690).pack(anchor="w", pady=(7, 0))

        sources = self.pages["Эх сурвалж"]
        ttk.Label(sources, text="Эх сурвалж", style="Title.TLabel").pack(anchor="w")
        ttk.Label(sources, text="Сүүлд хийсэн хайлтын хариу болон олдсон үр дүн.", style="Muted.TLabel").pack(anchor="w", pady=(5, 16))
        self.source_table = self.table(sources, [("Эх сурвалж", 240), ("Төрөл", 150), ("Төлөв", 130), ("Олдсон", 80)])
        ttk.Button(sources, text="Torznab / RSS нэмэх", style="Primary.TButton",
                   command=self.configure_sources).pack(anchor="e", pady=(10, 0))
        self.show_page("Хайлт")
        self.render_sources()
        self.poll()

    def show_page(self, name):
        for label, page in self.pages.items():
            page.pack_forget()
            self.nav[label].configure(style="ActiveNav.TButton" if name == label else "Nav.TButton")
        self.pages[name].pack(fill="both", expand=True)
        self.page_name = name
        if name == "Хайлт":
            self.entry.focus_set()

    def quick_search(self, query):
        if not self.busy and not self.searching:
            self.query.set(query)
            self.start_search(False)

    def render_results(self):
        current = self.result_list.selection()
        selected = current[0] if current else None
        options = ("Бүх эх сурвалж", *sorted({row.source for row in self.results}, key=str.casefold))
        self.source_combo.configure(values=options)
        source = self.source_filter.get()
        if source not in options:
            source = options[0]
            self.source_filter.set(source)
        ordered = [(index, row) for index, row in enumerate(self.results) if source == options[0] or row.source == source]
        sort = self.result_order.get()
        if sort in ("Түгээгчээр", "Хэмжээ ихээс"):
            ordered.sort(key=lambda item: -getattr(item[1], "seeds" if sort == "Түгээгчээр" else "size"))
        self.result_list.delete(*self.result_list.get_children())
        self.visible_results.clear()
        for position, (_, row) in enumerate(ordered):
            key = result_identity(row)
            self.visible_results[key] = row
            self.result_list.insert("", "end", iid=key, tags=("odd" if position % 2 else "even",), values=(
                row.title, row.source, row.seeds if row.seeds >= 0 else "—", size_text(row.size)))
        if selected in self.visible_results:
            self.result_list.selection_set(selected)
        self.match_count.set(f"{len(ordered)} үр дүн")

    def render_sources(self):
        endpoints = self.settings.get("endpoints", [])
        feeds = self.settings.get("feeds", [])
        self.source_table.delete(*self.source_table.get_children())
        for index, (name, _, _) in enumerate(providers_for(endpoints, feeds, "")):
            kind = ("Албан ёсны" if name in OFFICIAL else "Torznab" if name.startswith("Torznab ")
                    else "Нийтийн индекс" if name == "Internet Archive" else "RSS")
            state = self.source_states.get(name, "Хүлээгдэж байна" if self.searching else "Бэлэн")
            label = "Хариу өгсөн" if isinstance(state, int) else "Хариу алга" if state is None else state
            self.source_table.insert("", "end", tags=("odd" if index % 2 else "even",),
                                     values=(name, kind, label, state if isinstance(state, int) else "—"))
        self.source_count.set(f"{len(BUILTIN_NAMES) + len(endpoints) + len(feeds)} эх сурвалж")

    def table(self, parent, headings):
        frame = ttk.Frame(parent)
        frame.pack(fill="both", expand=True)
        columns = tuple(str(i) for i in range(len(headings)))
        tree = ttk.Treeview(frame, columns=columns, show="headings", height=6, selectmode="browse")
        for key, (label, width) in zip(columns, headings):
            tree.heading(key, text=label)
            tree.column(key, width=width, minwidth=60, stretch=key == "0")
        tree.tag_configure("even", background="#131e2e")
        tree.tag_configure("odd", background="#172437")
        scrollbar = ttk.Scrollbar(frame, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side="right", fill="y")
        tree.pack(side="left", fill="both", expand=True)
        return tree

    def configure_sources(self):
        window = tk.Toplevel(self.root)
        window.title("Хайлтын эх сурвалж нэмэх")
        window.configure(bg="#0b111a")
        window.transient(self.root)
        window.grab_set()
        fields = {}
        for key, label in (("endpoints", "Torznab API хаяг · Jackett / Prowlarr"), ("feeds", "Torrent RSS / Atom холбоос")):
            ttk.Label(window, text=label).pack(anchor="w", padx=14, pady=(12, 4))
            field = tk.Text(window, width=68, height=4, bg="#142031", fg="#edf4fc",
                            insertbackground="#72efd9", borderwidth=0, padx=8, pady=6)
            field.pack(fill="both", expand=True, padx=14, pady=(0, 6))
            field.insert("1.0", "\n".join(self.settings.get(key, [])))
            fields[key] = field
        ttk.Label(window, text="Нэг мөрөнд нэг холбоос оруулна уу.").pack(anchor="w", padx=14)
        def save():
            updated = {key: list(dict.fromkeys(line.strip() for line in field.get("1.0", "end").splitlines()
                                              if line.strip())) for key, field in fields.items()}
            urls = updated["endpoints"] + updated["feeds"]
            if len(urls) > 32 or any(not usable(url) or url.startswith("magnet:") for url in urls):
                messagebox.showerror(APP_NAME, "32 хүртэл зөв HTTP/HTTPS хаяг оруулна уу.", parent=window)
                return
            self.settings.update(updated)
            if self.save_settings():
                self.source_states.clear()
                self.render_sources()
                window.destroy()
        ttk.Button(window, text="Хадгалах", style="Primary.TButton", command=save).pack(anchor="e", padx=14, pady=12)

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
                self.events.put(("done", (done, job(), None)))
            except Exception as error:
                self.events.put(("done", (None, None, error)))
        threading.Thread(target=run, daemon=True).start()

    def start_search(self, automatic):
        query = self.query.get().strip()
        if self.busy or self.searching:
            return
        if not words(query):
            self.status.set("Хайх нэрээ оруулна уу.")
            self.entry.focus_set()
            return
        endpoints = self.settings.get("endpoints", [])
        feeds = self.settings.get("feeds", [])
        self.searching = True
        self.results = []
        self.source_states = {}
        self.source_filter.set("Бүх эх сурвалж")
        self.render_sources()
        self.render_results()
        self.search_button.state(["disabled"])
        self.auto_button.state(["disabled"])
        total = len(providers_for(endpoints, feeds, query))
        self.status.set(f"0 / {total} эх сурвалж хариу өгсөн")
        def progress(name, state, rows):
            self.events.put(("progress", (name, state, rows, total)))
        def done(payload):
            self.searching = False
            self.search_button.state(["!disabled"])
            self.auto_button.state(["!disabled"])
            self.results, self.source_states = payload
            self.render_sources()
            self.render_results()
            failures = sum(state is None for state in self.source_states.values())
            suffix = f" · {failures} эх сурвалж хариу өгсөнгүй" if failures else ""
            self.status.set(f"{total - failures} / {total} эх сурвалж хариу өгсөн{suffix}")
            if automatic:
                candidates = [row for row in self.results if match_rank(query, row) >= 2]
                if candidates:
                    self.begin_download(candidates, suffix=suffix)
                elif self.results:
                    self.status.set("Нэрийн дараалал зөрж байна. Жагсаалтаас сонгоно уу." + suffix)
        self.work(lambda: search_all(query, endpoints, feeds, progress), done,
                  f"{total} эх сурвалжаас зэрэг хайж байна…")

    def download_selected(self):
        if self.searching:
            self.status.set("Хайлтыг дуусмагц сонгосон үр дүнг татаж болно.")
            return
        selected = self.result_list.selection()
        if selected and selected[0] in self.visible_results:
            self.begin_download([self.visible_results[selected[0]]])

    def add_magnet(self):
        from tkinter import simpledialog
        link = simpledialog.askstring(APP_NAME, "Magnet холбоосоо оруулна уу.", parent=self.root)
        if link:
            link = link.strip()
            if not link.startswith("magnet:") or not usable(link):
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
            self.download_status.set(f"{prefix} · {title}" + suffix)
            self.show_page("Таталтууд")
            self.render_transfers()
            if added:
                key = next(reversed(self.engine.handles))
                if self.downloads.exists(key):
                    self.downloads.selection_set(key)
                    self.downloads.see(key)
        self.work(job, done, "Torrent мэдээллийг нээж байна…")

    def toggle(self):
        selected = self.downloads.selection()
        if selected and not self.busy:
            try:
                self.engine.toggle(selected[0])
            except (OSError, RuntimeError):
                self.status.set("Таталтын төлөв солиход алдаа гарлаа.")

    def open_folder(self):
        selected = self.downloads.selection()
        folder = Path(self.engine.records[selected[0]]["folder"] if selected else self.folder.get())
        try:
            folder.mkdir(parents=True, exist_ok=True)
            if sys.platform == "win32":
                os.startfile(folder)
            else:
                subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", str(folder)])
        except OSError:
            self.download_status.set("Хадгалах хавтсыг нээж чадсангүй.")

    def render_transfers(self):
        handles = self.engine.handles.copy()
        records = self.engine.records
        selected = self.downloads.selection()
        selected = selected[0] if selected else next(reversed(handles), None)
        download_rate = upload_rate = active = 0
        for pos, (key, handle) in enumerate(handles.items()):
            if not handle.is_valid():
                continue
            status = handle.status()
            record = records[key]
            download_rate += status.download_payload_rate
            upload_rate += status.upload_payload_rate
            paused = record["paused"]
            done = status.is_seeding or status.is_finished
            if not paused and not done:
                active += 1
            if status.errc.value():
                state = "Таталтын алдаа"
            elif paused:
                state = "Түр зогссон"
            elif done:
                state = "Дууссан"
            elif not status.has_metadata:
                state = "Мэдээлэл хүлээж буй"
            elif str(status.state) in ("checking_files", "checking_resume_data"):
                state = "Файлыг шалгаж буй"
            elif status.download_payload_rate:
                state = "Татаж байна"
            else:
                state = "Түгээгч хайж буй"
            remaining = max(0, status.total_wanted - status.total_wanted_done)
            eta = time_text(remaining / status.download_payload_rate) if remaining and status.download_payload_rate else "—"
            speed = size_text(status.download_payload_rate) + "/с"
            title = status.name or record["name"]
            values = (title, f"{status.progress:.1%}", speed, eta, status.num_seeds, state)
            if self.downloads.exists(key):
                if tuple(map(str, self.downloads.item(key, "values"))) != tuple(map(str, values)):
                    self.downloads.item(key, values=values)
            else:
                self.downloads.insert("", "end", iid=key, values=values, tags=("odd" if pos % 2 else "even",))
            if key == selected:
                self.detail_title.set(title)
                self.detail_percent.set(f"{status.progress:.1%}")
                self.download_bar.configure(value=100 * status.progress)
                total = size_text(status.total_wanted) if status.has_metadata else "—"
                self.detail_info.set(
                    f"{state}  ·  {size_text(status.total_wanted_done)} / {total}  ·  ↓ {speed}  ·  "
                    f"Үлдсэн {eta}  ·  {status.num_seeds} түгээгч / {status.num_peers} холболт")
                self.toggle_button.configure(text="Үргэлжлүүлэх" if paused else "Түр зогсоох")
        self.toggle_button.state(["!disabled"] if self.downloads.selection() else ["disabled"])
        self.download_count.set(f"{active} идэвхтэй таталт")
        self.transfer_stats.set(f"↓ {size_text(download_rate)}/с    ↑ {size_text(upload_rate)}/с")

    def poll(self):
        while not self.events.empty():
            event, payload = self.events.get_nowait()
            if event == "progress":
                name, state, self.results, total = payload
                self.source_states[name] = state
                responded = sum(value is not None for value in self.source_states.values())
                self.status.set(f"{responded} / {total} эх сурвалж хариу өгсөн · Хайж байна…")
                self.render_sources()
                self.render_results()
                continue
            done, result, error = payload
            self.busy = False
            if error:
                self.searching = False
                self.search_button.state(["!disabled"])
                self.auto_button.state(["!disabled"])
                message = "Үйлдэл амжилтгүй боллоо. Холболт, файл болон хадгалах хавтсаа шалгана уу."
                self.status.set(message)
                self.download_status.set(message)
            else:
                done(result)
        self.render_transfers()
        self.root.after(400, self.poll)


def time_text(seconds):
    total = max(1, round(seconds))
    hours, minutes = divmod(total // 60, 60)
    if hours:
        return f"{hours} ц {minutes} мин"
    if minutes:
        return f"{minutes} мин"
    return f"{total} сек"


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
