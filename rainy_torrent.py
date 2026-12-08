"""RAINY TORRENT desktop client."""
from collections import deque
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from base64 import b32decode
from binascii import Error as BaseEncodingError
from html.parser import HTMLParser
import json
import os
import platform as host_platform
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
from urllib.error import HTTPError, URLError
import xml.etree.ElementTree as ET

from rainy_dashboard import Dashboard
from rainy_dns import DnsProxy, LABELS as DNS_LABELS, Resolver

APP_NAME = "RAINY TORRENT"
VERSION = "4.6 DNS Beta"
HTTP_OPENER = None
PUBLIC_TRACKERS = (
    "udp://tracker.opentrackr.org:1337/announce",
    "udp://open.demonii.com:1337/announce",
)
MAC_ARCH = host_platform.machine().lower() if sys.platform == "darwin" else None
DATA = (Path.home() / "Library" / "Application Support" if MAC_ARCH
        else Path(os.environ.get("LOCALAPPDATA") or Path.home() / ".local/share")) / "RainyTorrent"
MAX_RESPONSE = 12 * 1024 * 1024
OFFICIAL = {
    "Ubuntu": ("https://releases.ubuntu.com/24.04/", "https://releases.ubuntu.com/26.04/"),
    "Debian": ("https://cdimage.debian.org/debian-cd/current/amd64/bt-cd/",
               "https://cdimage.debian.org/debian-cd/current/amd64/bt-dvd/"),
    "Arch Linux": ("https://archlinux.org/download/",),
    "Linux Mint": ("https://linuxmint.com/download.php",),
    "Kali Linux": ("https://cdimage.kali.org/current/",),
    "Raspberry Pi OS": ("https://www.raspberrypi.com/software/operating-systems/",),
    "Kubuntu": ("https://cdimage.ubuntu.com/kubuntu/releases/26.04/release/",),
    "Xubuntu": ("https://cdimage.ubuntu.com/xubuntu/releases/26.04/release/",),
    "Lubuntu": ("https://cdimage.ubuntu.com/lubuntu/releases/resolute/release/",),
}
FEEDS = {
    "FOSS Torrents": "https://fosstorrents.com/feed/torrents.xml",
    "LinuxTracker RSS": "https://rss.linuxtracker.org/feed.xml",
    "FOSS · Програм RSS": "https://fosstorrents.com/feed/software.xml",
    "FOSS · Тоглоом RSS": "https://fosstorrents.com/feed/game.xml",
    "FOSS · Linux / BSD RSS": "https://fosstorrents.com/feed/distribution.xml",
    "Torlock · Програм RSS": "https://www.torlock.com/software/rss.xml",
    "Torlock · Тоглоом RSS": "https://www.torlock.com/games/rss.xml",
    "Academic Torrents": "https://academictorrents.com/rss.xml",
}
FOSS_CATALOGS = {
    "FOSS · Програм": "softwares",
    "FOSS · Тоглоом": "games",
    "FOSS · Linux / BSD": "distributions",
}
PUBLIC_APIS = {
    "Knaben API": "https://api.knaben.org/v2/search",
    "Torrents.csv API": "https://torrents-csv.com/service/search",
    "Torlock Torznab": "https://www.torlock.com/torznab/api",
}
BUILTIN_NAMES = ("Internet Archive", "LinuxTracker", *FOSS_CATALOGS, *PUBLIC_APIS, *FEEDS, *OFFICIAL)
ALIASES = {
    "amd64": "x64", "x86_64": "x64", "win64": "windows x64",
    "win32": "windows x86", "win": "windows", "mac": "macos",
}
PLATFORMS = ("Бүх платформ", "Windows", "macOS", "Linux")
FORMATS = ("Бүх төрөл", "Суулгац", "Portable", "Repack", "ISO", "Эх код")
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
    detail: str = ""


def fetch(url, body=None):
    if urlsplit(url).scheme not in ("https", "http"):
        raise ValueError("HTTP эсвэл HTTPS хаяг шаардлагатай.")
    headers = {"User-Agent": f"RainyTorrent/{VERSION}", "Accept": "*/*"}
    if body is not None:
        headers["Content-Type"] = "application/json"
    open_url = HTTP_OPENER.open if HTTP_OPENER else urlopen
    with open_url(Request(url, data=body, headers=headers), timeout=9) as response:
        data = response.read(MAX_RESPONSE + 1)
    if len(data) > MAX_RESPONSE:
        raise ValueError("Эх сурвалжийн хариу хэт том байна.")
    return data


def words(value):
    normalized = re.sub(r"x86[-_]64", "x64", value.casefold())
    return [item for token in re.findall(r"[^\W_]+", normalized)
            for item in ALIASES.get(token, token).split()]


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
    if result.detail == "foss":
        project = words(result.title.partition(" · ")[0])
        if wanted[:len(project)] == project and project:
            return 2
    width = len(wanted)
    return 2 if any(title[i:i + width] == wanted for i in range(len(title))) else 1


def release_version(row):
    match = re.search(r"(?<![0-9])v?([0-9]{1,4}(?:\.[0-9]{1,4}){1,4})(?![0-9])", row.title)
    if not match:
        return (0,) * 5
    values = tuple(int(piece) for piece in match[1].split("."))
    return values + (0,) * (5 - len(values))


def option_rank(query, row):
    tokens = set(words(row.title))
    explicit = {"macos", "linux", "arm64", "arm", "source", "portable", "repack"} & set(words(query))
    compatible = int(row.source in FOSS_CATALOGS and (
        ("windows" in tokens and "arm64" not in tokens and "portable" not in tokens)
        or bool(explicit & tokens)
    ))
    upstream = 2 if row.source in OFFICIAL or row.source in FOSS_CATALOGS else 0 if row.source == "Internet Archive" else 1
    return (-match_rank(query, row), -upstream, -compatible, -max(0, row.seeds),
            tuple(-n for n in release_version(row)), row.title.casefold(), row.url)


def ranked(query, results):
    unique = {}
    for result in sorted(results, key=lambda row: option_rank(query, row)):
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


class CatalogMarkup(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.anchors = []
        self.href = None
        self.fragments = []
        self.heading = []
        self.in_heading = False
        self.label = ""

    def handle_starttag(self, tag, attrs):
        if tag == "h3":
            self.heading = []
            self.in_heading = True
        elif tag == "a":
            self.href = dict(attrs).get("href")
            self.fragments = []

    def handle_endtag(self, tag):
        if tag == "h3" and self.in_heading:
            self.label = " ".join(" ".join(self.heading).split())
            self.in_heading = False
        elif tag == "a" and self.href:
            self.anchors.append((self.href, " ".join(" ".join(self.fragments).split()), self.label))
            self.href = None

    def handle_data(self, data):
        if self.in_heading:
            self.heading.append(data)
        if self.href:
            self.fragments.append(data)


def catalog_markup(url):
    parser = CatalogMarkup()
    parser.feed(cached_fetch(url).decode("utf-8", errors="replace"))
    return [(urljoin(url, link), label, heading) for link, label, heading in parser.anchors]


def foss_project(page, source, query):
    project = urlsplit(page).path.strip("/").split("/")[-1].replace("-", " ")
    results = []
    for href, _, heading in catalog_markup(page):
        parts = urlsplit(href)
        params = dict(parse_qsl(parts.query))
        if parts.hostname != "fosstorrents.com" or parts.path.rstrip("/") != "/thankyou":
            continue
        if params.get("hybrid") != "0" or "id" not in params or not heading:
            continue
        row = Result(f"{project.title()} · {heading}", href, source, detail="foss")
        if match_rank(query, row):
            results.append(row)
    return results


def foss_search(source, category, query):
    home = f"https://fosstorrents.com/{category}/"
    requested = set(words(query))
    pages = {}
    for href, caption, _ in catalog_markup(home):
        part = urlsplit(href)
        if part.hostname != "fosstorrents.com" or not re.fullmatch(fr"/{category}/[a-z0-9-]+/", part.path):
            continue
        slug = part.path.strip("/").split("/")[-1].replace("-", " ")
        overlap = len(requested & (set(words(slug)) | set(words(caption))))
        name_overlap = len(requested & set(words(slug)))
        if overlap and name_overlap:
            pages[href] = max(pages.get(href, (0, 0)), (name_overlap, overlap))
    ordered = sorted(pages, key=lambda link: (-pages[link][0], -pages[link][1], link))[:6]
    if not ordered:
        project = []
        for token in words(query):
            if token in {"windows", "linux", "macos", "portable", "repack", "installer", "x64", "latest"} or token.isdecimal():
                break
            project.append(token)
        if project:
            slug = "-".join(project[:5])
            try:
                return foss_project(urljoin(home, slug + "/"), source, query)
            except HTTPError as error:
                if error.code != 404:
                    raise
        return []
    found = []
    with ThreadPoolExecutor(max_workers=4) as pool:
        jobs = [pool.submit(foss_project, page, source, query) for page in ordered]
        for job in as_completed(jobs):
            try:
                found.extend(job.result())
            except (OSError, ValueError):
                if len(ordered) == 1:
                    raise
    return found


def linuxtracker_search(query):
    terms = " ".join(words(query))
    page = "https://www.linuxtracker.org/torrents/?" + urlencode({"q": terms})
    results = []
    for href, label, _ in catalog_markup(page):
        match = re.fullmatch(r"/torrents/([0-9a-f]{40})/", urlsplit(href).path)
        if match and label and urlsplit(href).hostname in ("linuxtracker.org", "www.linuxtracker.org"):
            results.append(Result(label, urljoin(href, "download/"), "LinuxTracker", infohash=match[1]))
    return results


def torrent_metadata(row):
    if row.detail != "foss":
        return fetch(row.url)
    for href, _, _ in catalog_markup(row.url):
        parts = urlsplit(href)
        file = dict(parse_qsl(parts.query)).get("file", "")
        if (parts.hostname == "fosstorrents.com" and parts.path == "/files/download.php"
                and file.lower().endswith(".torrent")):
            return fetch(href)
    raise ValueError("FOSS Torrents torrent файлын холбоос олдсонгүй.")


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
            if name == "Raspberry Pi OS":
                title = f"Raspberry Pi OS {title}"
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
    if not results and name == "Raspberry Pi OS":
        prefix = "https://downloads.raspberrypi.com/"
        release = "2026-12-05"
        for folder, suffix, title in (
            ("raspios_armhf", "", "Desktop"),
            ("raspios_full_armhf", "-full", "Full"),
            ("raspios_lite_armhf", "-lite", "Lite"),
        ):
            path = f"{folder}/images/{folder}-{release}/{release}-raspios-trixie-armhf{suffix}.img.xz.torrent"
            results.append(Result(f"Raspberry Pi OS {title} armhf {release}", prefix + path, name))
    if not results:
        raise ValueError("Каталогоос torrent холбоос олдсонгүй.")
    return results


def feed_results(data, endpoint, source=None, query=None):
    root = ET.fromstring(data)
    tag = root.tag.rsplit("}", 1)[-1].lower()
    if tag == "error":
        code = root.get("code", "")
        raise ValueError(f"Torznab · {code}" if code.isdecimal() else "Torznab хариу алдаатай")
    if tag not in ("rss", "feed", "rdf"):
        raise ValueError("RSS / Atom формат танигдсангүй")
    results = []
    project_links = {}
    for item in root.findall(".//{*}item") + root.findall(".//{*}entry"):
        attrs = {node.get("name"): node.get("value") for node in item.findall("{*}attr")}
        enclosure = item.find("{*}enclosure")
        if enclosure is None:
            enclosure = item.find("{*}link[@rel='enclosure']")
        title = (item.findtext("{*}title") or "").strip()
        infohash = attrs.get("infohash") or item.findtext("{*}infoHash") or item.findtext("{*}infohash") or ""
        link = attrs.get("magneturl") or item.findtext("{*}magnetURI") or item.findtext("{*}magnet")
        if not link and enclosure is not None:
            candidate = enclosure.get("url") or enclosure.get("href")
            mime = (enclosure.get("type") or "").lower()
            if candidate and (not source or mime in ("", "application/x-bittorrent", "application/bittorrent")
                              or ".torrent" in candidate.lower()):
                link = candidate
        if not link:
            anchor = item.find("{*}link")
            candidate = (anchor.text or anchor.get("href")) if anchor is not None else None
            candidate = candidate.strip() if candidate else ""
            url = urljoin(endpoint, candidate)
            parts = urlsplit(url)
            if candidate and (not source or candidate.startswith("magnet:") or
                              parts.path.lower().endswith((".torrent", "/download/"))):
                link = url
            elif (query and source and title and parts.hostname == "fosstorrents.com"
                  and re.fullmatch(r"/(softwares|games|distributions)/[a-z0-9-]+/", parts.path)
                  and match_rank(query, Result(title, url, source))):
                project_links[url] = source
            elif infohash and title:
                link = magnet_for(title, infohash)
        if title and link:
            indexer = source or item.findtext("{*}indexer") or urlsplit(endpoint).hostname or "Torznab"
            size = item.findtext("{*}size") or (enclosure.get("length") if enclosure is not None else None)
            results.append(Result(title, urljoin(endpoint, link.strip()), indexer,
                                  number(attrs.get("seeders") or item.findtext("{*}seeders")),
                                  number(size), infohash))
    for project, name in list(project_links.items())[:3]:
        try:
            results.extend(foss_project(project, name, query))
        except (OSError, ValueError):
            continue
    return results


def magnet_for(title, value):
    digest = hash_key(value)
    if not digest:
        return ""
    scheme = "btih" if len(digest) == 40 else "btmh"
    return "magnet:?" + urlencode({"xt": f"urn:{scheme}:{digest}", "dn": title})


def torznab_search(endpoint, query, source=None):
    parts = urlsplit(endpoint)
    params = [(key, value) for key, value in parse_qsl(parts.query) if key not in ("q", "t")]
    params.extend([("t", "search"), ("q", query)])
    path = parts.path.rstrip("/")
    if path.endswith("/torznab"):
        path += "/api"
    url = urlunsplit(parts._replace(path=path, query=urlencode(params)))
    try:
        return feed_results(cached_fetch(url), endpoint, source)
    except (HTTPError, URLError, ET.ParseError, ValueError):
        if source != "Torlock Torznab":
            raise
        mirror = urlsplit(url)._replace(netloc="www.torlock2.com")
        return feed_results(cached_fetch(urlunsplit(mirror)), endpoint, source)


def public_api_search(name, endpoint, query):
    if name == "Torlock Torznab":
        return torznab_search(endpoint, query, name)
    if name == "Knaben API":
        params = {"q": query, "sf": "title", "s": 70, "o": "seeders"}
        try:
            rows = json.loads(cached_fetch(endpoint + "?" + urlencode(params)))["hits"]
        except (HTTPError, URLError, ValueError, KeyError):
            body = json.dumps({"query": query, "search_field": "title", "size": 70,
                               "hide_xxx": True, "hide_unsafe": True}).encode()
            rows = json.loads(fetch("https://api.knaben.org/v1", body))["hits"]
    else:
        params = {"q": query, "size": 70}
        rows = json.loads(cached_fetch(endpoint + "?" + urlencode(params)))["torrents"]
    results = []
    for item in rows:
        title = item.get("title") or item.get("name")
        digest = item.get("hash") or item.get("infohash") or item.get("infoHash") or ""
        if title:
            link = item.get("magnetUrl") or item.get("magnet") or magnet_for(title, digest)
            if link and usable(link):
                results.append(Result(title, link, name, number(item.get("seeders")),
                                      number(item.get("bytes") or item.get("size_bytes")), digest))
    return results


def rss_catalog(name, endpoint, query=None):
    try:
        return feed_results(cached_fetch(endpoint), endpoint, name, query)
    except (HTTPError, URLError, ET.ParseError, ValueError):
        parts = urlsplit(endpoint)
        if not name.startswith("Torlock ·"):
            raise
        mirror = urlunsplit(parts._replace(netloc="www.torlock2.com"))
        return feed_results(cached_fetch(mirror), mirror, name, query)


def mac_compatible(row, architecture):
    title = row.title.casefold()
    path = unquote(urlsplit(row.url).path).casefold()
    description = f"{title} {path}"
    tokens = set(words(description))
    if not (tokens & {"macos", "osx", "darwin", "macbook", "dmg"} or
            re.search(r"\b(?:mac\s+os(?:\s+x)?|apple silicon)\b|\.pkg(?:\.|$)", description)):
        return False
    universal = bool(tokens & {"universal", "universal2"})
    intel = bool(tokens & {"x64", "intel", "x86"})
    arm = bool(tokens & {"arm64", "aarch64", "m1", "m2", "m3", "m4", "m5"}) or "apple silicon" in description
    if universal or (intel and arm):
        return True
    return not ((architecture == "arm64" and intel) or (architecture == "x86_64" and arm))


def mac_query(query):
    if set(words(query)) & {"macos", "osx", "darwin", "macbook", "dmg"} or re.search(r"\bmac\s+os\b", query, re.I):
        return query
    return f"{query} macOS"


def providers_for(endpoints, feeds, query, use_archive=True, mac_arch=None):
    providers = [("Internet Archive", archive_search, (query,))] if use_archive else []
    if not mac_arch:
        providers.append(("LinuxTracker", linuxtracker_search, (query,)))
    providers.extend((name, foss_search, (name, category, query)) for name, category in FOSS_CATALOGS.items())
    remote_query = mac_query(query) if mac_arch and query else query
    providers.extend((name, public_api_search, (name, url, remote_query)) for name, url in PUBLIC_APIS.items())
    providers.extend((name, rss_catalog, (name, url, query)) for name, url in FEEDS.items())
    if not mac_arch:
        providers.extend((name, official_catalog, (name, urls)) for name, urls in OFFICIAL.items())
    providers.extend((f"Torznab {i}", torznab_search, (url, remote_query))
                     for i, url in enumerate(endpoints, 1))
    providers.extend((f"RSS {i} · {urlsplit(url).hostname}", rss_catalog,
                      (f"RSS {i} · {urlsplit(url).hostname}", url, query))
                     for i, url in enumerate(feeds, 1))
    return providers


def search_all(query, endpoints=(), feeds=(), progress=None, use_archive=True, mac_arch=None):
    providers = providers_for(endpoints, feeds, query, use_archive, mac_arch)
    found, states = [], {}
    with ThreadPoolExecutor(max_workers=min(18, len(providers))) as executor:
        jobs = {executor.submit(fn, *args): name for name, fn, args in providers}
        for job in as_completed(jobs):
            name = jobs[job]
            try:
                rows = job.result()
                if mac_arch:
                    rows = [row for row in rows if mac_compatible(row, mac_arch)]
                found.extend(rows)
                states[name] = len(ranked(query, rows))
            except (OSError, ValueError, TypeError, KeyError, ET.ParseError) as error:
                states[name] = source_error(error)
            if progress:
                progress(name, states[name], ranked(query, found))
    return ranked(query, found), states

def source_error(error):
    if isinstance(error, HTTPError):
        return f"HTTP {error.code}"
    if isinstance(error, (TimeoutError, URLError)):
        return "Холболт амжилтгүй"
    return "Мэдээлэл уншигдсангүй"


def read_json(path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def write_json(path, value):
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
    temp.replace(path)


class DownloadError(Exception):
    pass


class Engine:
    def __init__(self, libtorrent, directory, resolver=None):
        self.lt = libtorrent
        self.directory = directory
        self.directory.mkdir(parents=True, exist_ok=True)
        self.dns_proxy = DnsProxy(resolver) if resolver else None
        settings = {
            "enable_dht": True,
            "enable_lsd": True,
            "announce_to_all_tiers": True,
            "download_rate_limit": 0,
            "upload_rate_limit": 0,
            "connections_limit": 450,
        }
        if self.dns_proxy:
            settings.update(self.dns_proxy.settings(libtorrent))
        self.session = libtorrent.session(settings)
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
            if not params.trackers:
                params.trackers = list(PUBLIC_TRACKERS)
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
            if self.records[key]["paused"]:
                self.toggle(key)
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

    def remove(self, key):
        records = dict(self.records)
        records.pop(key)
        write_json(self.directory / "downloads.json", records)
        self.session.remove_torrent(self.handles[key])
        self.handles.pop(key)
        self.records = records

    def toggle(self, key):
        record = self.records[key]
        records = {**self.records, key: {**record, "paused": not record["paused"]}}
        write_json(self.directory / "downloads.json", records)
        self.records = records
        if records[key]["paused"]:
            self.handles[key].pause()
        else:
            self.handles[key].resume()


def transfer_finished(status):
    if status.errc.value() or not status.has_metadata:
        return False
    if status.is_seeding or status.is_finished:
        return True
    if str(status.state) in ("checking_files", "checking_resume_data"):
        return False
    return status.total_wanted > 0 and status.total_wanted_done >= status.total_wanted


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
        self.pending_download = None
        self.results = []
        self.visible_results = {}
        self.source_states = {}
        self.settings = read_json(DATA / "settings.json", {})
        self.dns_provider = next((key for key in DNS_LABELS if key == self.settings.get("dns_provider")), "system")
        self.use_archive = tk.BooleanVar(value=self.settings.get("use_archive", True))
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
        self.platform_choices = ("macOS",) if MAC_ARCH else PLATFORMS
        self.format_choices = FORMATS
        self.platform_filter = tk.StringVar(value=self.platform_choices[0])
        self.format_filter = tk.StringVar(value=FORMATS[0])
        self.result_detail = tk.StringVar(value="Файлын мэдээллийг харах бол үр дүнгээс сонгоно уу.")
        self.page_name = "Хайлт"
        root.title(f"{APP_NAME} {VERSION}")
        icon_file = Path(__file__).with_name("rainy-icon.png.b64")
        if icon_file.is_file():
            try:
                self.icon = tk.PhotoImage(data=icon_file.read_text(encoding="ascii").strip())
                root.iconphoto(True, self.icon)
            except (OSError, tk.TclError):
                pass
        screen_width, screen_height = root.winfo_screenwidth(), root.winfo_screenheight()
        width = min(1320, round(screen_width * 0.90), round(screen_height * 0.86 * 1.536))
        height = round(width / 1.536)
        left, top = (screen_width - width) // 2, (screen_height - height) // 2
        root.geometry(f"{width}x{height}+{left}+{top}")
        root.minsize(min(860, width), min(560, height))
        root.configure(bg="#eff4fc")
        self.style = ttk.Style(root)
        self.style.theme_use("clam")
        self.style.configure(".", font=("Segoe UI", 10), background="#eff4fc", foreground="#0c1d3b")
        self.style.configure("TFrame", background="#eff4fc")
        self.style.configure("Card.TFrame", background="#f9fbff")
        self.style.configure("Side.TFrame", background="#e8effb")
        self.style.configure("TLabel", background="#eff4fc", foreground="#0c1d3b")
        self.style.configure("Muted.TLabel", foreground="#526784")
        self.style.configure("Side.TLabel", background="#e8effb", foreground="#415978")
        self.style.configure("Brand.TLabel", background="#e8effb", foreground="#006de8", font=("Segoe UI", 20, "bold"))
        self.style.configure("Title.TLabel", font=("Segoe UI", 27, "bold"))
        self.style.configure("Metric.TLabel", font=("Segoe UI", 19, "bold"), background="#f9fbff")
        self.style.configure("Section.TLabel", font=("Segoe UI", 13, "bold"))
        self.style.configure("Detail.TLabel", background="#f9fbff", foreground="#0c1d3b")
        self.style.configure("DetailTitle.TLabel", background="#f9fbff", foreground="#0c1d3b", font=("Segoe UI", 13, "bold"))
        self.style.configure("Percent.TLabel", background="#f9fbff", foreground="#006de8", font=("Segoe UI", 22, "bold"))
        self.style.configure("TButton", padding=(13, 8), background="#e6eefb", foreground="#0c1d3b",
                             borderwidth=0, focuscolor="#006de8")
        self.style.map("TButton", background=[("active", "#d6e6fc"), ("disabled", "#edf3fc")],
                       foreground=[("disabled", "#657b99")])
        self.style.configure("Primary.TButton", background="#006de8", foreground="#ffffff", font=("Segoe UI", 10, "bold"))
        self.style.map("Primary.TButton", background=[("active", "#005fce"), ("disabled", "#a9c8ef")])
        self.style.configure("Nav.TButton", anchor="w", background="#e8effb")
        self.style.configure("ActiveNav.TButton", anchor="w", background="#0074ee", foreground="#ffffff")
        self.style.configure("TEntry", fieldbackground="#f9fbff", foreground="#0c1d3b", insertcolor="#006de8",
                             bordercolor="#c9d9ee", lightcolor="#c9d9ee", darkcolor="#c9d9ee", padding=8)
        self.style.configure("TCombobox", fieldbackground="#f9fbff", foreground="#0c1d3b",
                             arrowcolor="#006de8", background="#e6eefb", padding=4)
        self.style.map("TCombobox", fieldbackground=[("readonly", "#f9fbff")],
                       foreground=[("readonly", "#0c1d3b")])
        root.option_add("*TCombobox*Listbox.background", "#f9fbff")
        root.option_add("*TCombobox*Listbox.foreground", "#0c1d3b")
        root.option_add("*TCombobox*Listbox.selectBackground", "#cde3ff")
        self.style.configure("Treeview", rowheight=30, background="#fafcff", fieldbackground="#fafcff",
                             foreground="#0c1d3b", borderwidth=0)
        self.style.configure("Treeview.Heading", background="#e9f0fb", foreground="#213753",
                             borderwidth=0, padding=(8, 8), font=("Segoe UI", 10, "bold"))
        self.style.map("Treeview", background=[("selected", "#cde3ff")], foreground=[("selected", "#082349")])
        self.style.map("Treeview.Heading", background=[("active", "#dce9fb")])
        self.style.configure("Horizontal.TProgressbar", troughcolor="#dfe8f5", background="#006de8",
                             borderwidth=0, lightcolor="#006de8", darkcolor="#006de8", thickness=10)
        self.style.configure("Vertical.TScrollbar", background="#c5d7f0", troughcolor="#fafcff",
                             arrowcolor="#425f88", borderwidth=0)

        side = ttk.Frame(root, style="Side.TFrame", padding=(17, 24), width=224)
        side.pack(side="left", fill="y")
        side.pack_propagate(False)
        self.navigation_panel = side
        sidebar_footer = ttk.Frame(side, style="Side.TFrame")
        sidebar_footer.pack(side="bottom", fill="x")
        ttk.Label(sidebar_footer, text=f"RAINY STUDIO  v{VERSION}", style="Side.TLabel").pack(anchor="w", padx=9)
        ttk.Label(sidebar_footer, textvariable=self.source_count, style="Side.TLabel").pack(anchor="w", padx=9)
        waves = tk.Canvas(side, width=190, height=235, background="#e8effb", highlightthickness=0)
        waves.pack(side="bottom", fill="x", pady=(0, 12))
        for height, tint in ((0, "#f7fbff"), (24, "#dcecff"), (41, "#a7d1ff"),
                             (61, "#68b1fb"), (87, "#459cf6"), (113, "#b2d9ff")):
            waves.create_polygon(0, 111 + height, 65, 99 + height, 128, 63 + height,
                                 201, 8 + height, 207, 239, 0, 239,
                                 fill=tint, outline="#e7f3ff", smooth=True, splinesteps=22)
        if hasattr(self, "icon"):
            factor = max(1, self.icon.width() // 64)
            self.nav_icon = self.icon.subsample(factor, factor)
            ttk.Label(side, image=self.nav_icon, style="Side.TLabel").pack(anchor="center", pady=(6, 10))
        ttk.Label(side, text="RAINY\nTORRENT", style="Brand.TLabel", justify="center").pack(anchor="center", pady=(3, 26))
        self.nav = {}
        for glyph, label in (("↓", "Таталтууд"), ("⊕", "Эх сурвалж"),
                             ("▥", "Статистик"), ("⚙", "Тохиргоо"), ("?", "Тусламж")):
            button = ttk.Button(side, text=f"{glyph}    {label}", style="Nav.TButton",
                                command=lambda name=label: self.show_page(name))
            button.pack(fill="x", pady=3)
            self.nav[label] = button

        main = ttk.Frame(root, padding=(20, 14, 20, 11))
        main.pack(side="left", fill="both", expand=True)
        self.page_panel = main
        bottom = ttk.Frame(main)
        bottom.pack(side="bottom", fill="x", pady=(12, 0))
        ttk.Label(bottom, textvariable=self.transfer_stats, foreground="#006de8").pack(side="right")
        ttk.Label(bottom, textvariable=self.download_count, style="Muted.TLabel").pack(side="left")
        self.pages = {}
        for name in self.nav:
            self.pages[name] = ttk.Frame(main)

        global_bar = ttk.Frame(main, style="Card.TFrame", padding=(9, 7))
        global_bar.pack(fill="x", pady=(0, 11))
        ttk.Label(global_bar, text="⌕", style="DetailTitle.TLabel", foreground="#006de8").pack(side="left", padx=(6, 9))
        self.entry = ttk.Entry(global_bar, textvariable=self.query, font=("Segoe UI", 13))
        self.entry.pack(side="left", fill="x", expand=True)
        self.entry.bind("<Return>", lambda _event: self.navigate_search())
        self.search_button = ttk.Button(global_bar, text="Хайх", style="Primary.TButton", command=self.navigate_search)
        self.search_button.pack(side="left", padx=(7, 0))
        root.bind("<Control-f>", lambda _event: self.dashboard.entry.focus_set())
        search = ttk.Frame(main)
        hero = ttk.Frame(search, style="Card.TFrame", padding=(16, 13))
        hero.pack(fill="x", pady=(0, 10))
        self.style.configure("Hero.TLabel", background="#f9fbff", foreground="#0b224c",
                             font=("Segoe UI", 26, "bold"))
        ttk.Label(hero, text="Програм ба torrent хайх", style="Hero.TLabel").pack(anchor="w")
        ttk.Label(search, textvariable=self.status, style="Muted.TLabel", wraplength=660).pack(anchor="w", pady=(5, 15))
        bar = ttk.Frame(search)
        bar.pack(fill="x")
        self.auto_button = ttk.Button(bar, text="Хайж татах", style="Primary.TButton",
                                      command=lambda: self.start_search(True))
        self.auto_button.pack(side="right")
        examples = ttk.Frame(search)
        examples.pack(fill="x", pady=(8, 17))
        examples_list = (("Blender", "Blender"), ("Krita", "Krita"), ("LibreOffice", "LibreOffice")) if MAC_ARCH else (
            ("Blender", "Blender Windows"), ("Krita Portable", "Krita Portable"),
            ("LibreOffice", "LibreOffice Windows"), ("Ubuntu", "Ubuntu desktop"),
        )
        for label, query in examples_list:
            ttk.Button(examples, text=label, command=lambda value=query: self.quick_search(value)).pack(side="left", padx=(0, 7))
        filters = ttk.Frame(search)
        filters.pack(fill="x", pady=(0, 8))
        ttk.Label(filters, textvariable=self.match_count, style="Section.TLabel").pack(side="left")
        order = ttk.Combobox(filters, state="readonly", textvariable=self.result_order,
                             values=("Тохирлоор", "Шинэ хувилбар", "Түгээгчээр", "Хэмжээ ихээс"), width=14)
        order.pack(side="right")
        order.bind("<<ComboboxSelected>>", lambda _event: self.render_results())
        self.source_combo = ttk.Combobox(filters, state="readonly", textvariable=self.source_filter, width=19,
                                         values=("Бүх эх сурвалж",))
        self.source_combo.pack(side="right", padx=8)
        self.source_combo.bind("<<ComboboxSelected>>", lambda _event: self.render_results())
        formats = ttk.Frame(search)
        formats.pack(fill="x", pady=(0, 8))
        for variable, values in ((self.platform_filter, ("macOS",) if MAC_ARCH else PLATFORMS), (self.format_filter, FORMATS)):
            box = ttk.Combobox(formats, state="readonly", textvariable=variable, values=values, width=17)
            box.pack(side="left", padx=(0, 8))
            box.bind("<<ComboboxSelected>>", lambda _event: self.render_results())
        ttk.Button(formats, text="Шүүлтүүр цэвэрлэх", command=self.reset_filters).pack(side="left")
        self.result_list = self.table(search, [("Нэр", 330), ("Эх сурвалж", 145),
                                              ("Түгээгч", 75), ("Хэмжээ", 85)])
        self.result_list.bind("<Double-1>", lambda _event: self.download_selected())
        self.result_list.bind("<<TreeviewSelect>>", self.show_result_detail)
        ttk.Label(search, textvariable=self.result_detail, style="Muted.TLabel",
                  wraplength=675).pack(anchor="w", pady=(8, 0))
        actions = ttk.Frame(search)
        actions.pack(fill="x", pady=(9, 0))
        ttk.Button(actions, text="Сонгосныг татах", style="Primary.TButton",
                   command=self.download_selected).pack(side="right")
        ttk.Button(actions, text="Magnet нэмэх", command=self.add_magnet).pack(side="left")
        ttk.Button(actions, text=".torrent нээх", command=self.add_file).pack(side="left", padx=6)

        downloads = self.pages["Таталтууд"]
        self.metrics = [tk.StringVar(value="—") for _ in range(4)]
        summary = ttk.Frame(downloads)
        summary.pack(fill="x", pady=(0, 10))
        for i, (glyph, title, color) in enumerate((
            ("↓", "Таталт", "#0076ef"), ("↑", "Илгээх", "#008e55"),
            ("▤", "Нийт таталт", "#5826dc"), ("✓", "Дууссан", "#52688a"),
        )):
            summary.columnconfigure(i, weight=1, uniform="metric")
            card = tk.Canvas(summary, height=87, bg="#eff4fc", highlightthickness=0)
            card.grid(row=0, column=i, sticky="nsew", padx=(0, 8 if i < 3 else 0))
            variable = self.metrics[i]
            def redraw(_event=None, canvas=card, value=variable, symbol=glyph, label=title, tint=color):
                self.draw_metric(canvas, value.get(), symbol, label, tint)
            card.bind("<Configure>", redraw)
            variable.trace_add("write", lambda *_args, draw=redraw: draw())
        self.samples = deque(maxlen=3600)
        self.graph_span = tk.StringVar(value="1 цаг")
        self.graphs = [self.make_graph(downloads, 132)]
        toolbar = ttk.Frame(downloads)
        toolbar.pack(fill="x", pady=(10, 7))
        self.transfer_filter = "Бүгд"
        self.transfer_tabs = {}
        for label in ("Бүгд", "Идэвхтэй", "Дууссан", "Зогссон", "Алдаа"):
            tab = ttk.Button(toolbar, text=label, command=lambda value=label: self.filter_transfers(value))
            tab.pack(side="left", padx=(0, 5))
            self.transfer_tabs[label] = tab
        self.toggle_button = ttk.Button(toolbar, text="Түр зогсоох", command=self.toggle)
        self.toggle_button.pack(side="right")
        ttk.Button(toolbar, text="Хасах", command=self.remove_download).pack(side="right", padx=5)
        ttk.Button(toolbar, text="+ Magnet", command=self.add_magnet).pack(side="right")
        self.download_status = tk.StringVar(value="Хайлтаас файл сонгох эсвэл Magnet холбоос нэмнэ үү.")
        ttk.Label(downloads, textvariable=self.download_status, style="Muted.TLabel").pack(anchor="w")

        body = ttk.Frame(downloads)
        body.pack(fill="both", expand=True)
        details = ttk.Frame(body, style="Card.TFrame", padding=15, width=246)
        details.pack(side="right", fill="y", padx=(9, 0))
        details.pack_propagate(False)
        ttk.Label(details, text="Дэлгэрэнгүй", style="DetailTitle.TLabel").pack(anchor="w")
        if hasattr(self, "nav_icon"):
            preview = tk.Canvas(details, width=210, height=104, bg="#102e62", highlightthickness=0)
            preview.pack(fill="x", pady=9)
            for i, color in enumerate(("#1a4f9b", "#1966c5", "#1882ed")):
                preview.create_polygon(0, 91-i*8, 102, 37+i*4, 230, 8+i*12, 230, 110, 0, 110,
                                       fill=color, outline="", smooth=True)
            preview.create_image(103, 52, image=self.nav_icon)
        ttk.Label(details, textvariable=self.detail_title, style="DetailTitle.TLabel", wraplength=190).pack(anchor="w", pady=(5, 0))
        self.download_bar = ttk.Progressbar(details, maximum=100)
        self.download_bar.pack(fill="x", pady=(9, 4))
        ttk.Label(details, textvariable=self.detail_percent, style="Percent.TLabel").pack(anchor="w")
        ttk.Label(details, textvariable=self.detail_info, style="Detail.TLabel", wraplength=192, justify="left").pack(anchor="w")
        ttk.Button(details, text="Хавтас нээх", command=self.open_folder).pack(anchor="w", pady=(9, 0))
        content = ttk.Frame(body)
        content.pack(side="left", fill="both", expand=True)
        self.downloads = self.table(content, [("Нэр", 200), ("Хэмжээ", 72), ("Явц", 112),
                                              ("Таталт", 84), ("Илгээх", 78), ("Үлдсэн", 70), ("Төлөв", 125)])
        self.downloads.bind("<<TreeviewSelect>>", lambda _event: self.render_transfers())
        self.downloads.bind("<Double-1>", lambda _event: self.open_folder())
        trackers = ttk.Frame(content, style="Card.TFrame", padding=(12, 9))
        trackers.pack(fill="x", pady=(9, 0))
        ttk.Label(trackers, text="Сонгосон таталтын tracker", style="DetailTitle.TLabel").pack(anchor="w")
        self.tracker_text = tk.StringVar(value="Таталт сонгоно уу.")
        ttk.Label(trackers, textvariable=self.tracker_text, style="Detail.TLabel", wraplength=630,
                  justify="left").pack(anchor="w", pady=(4, 0))

        sources = self.pages["Эх сурвалж"]
        ttk.Label(sources, text="Эх сурвалж", style="Title.TLabel").pack(anchor="w")
        ttk.Label(sources, text="Сүүлд хийсэн хайлтын хариу болон олдсон үр дүн.", style="Muted.TLabel").pack(anchor="w", pady=(5, 16))
        self.source_table = self.table(sources, [("Эх сурвалж", 240), ("Төрөл", 150), ("Төлөв", 130), ("Олдсон", 80)])
        source_actions = ttk.Frame(sources)
        source_actions.pack(fill="x", pady=(10, 0))
        ttk.Checkbutton(source_actions, text="Internet Archive багтаах", variable=self.use_archive,
                        command=self.toggle_archive).pack(side="left")
        ttk.Button(source_actions, text="Torznab / RSS нэмэх", style="Primary.TButton",
                   command=self.configure_sources).pack(side="right")
        stats = self.pages["Статистик"]
        ttk.Label(stats, text="Статистик", style="Title.TLabel").pack(anchor="w", pady=(0, 12))
        self.graphs.append(self.make_graph(stats, 235))
        ttk.Label(stats, textvariable=self.transfer_stats, style="Section.TLabel").pack(anchor="w", pady=14)
        ttk.Label(stats, textvariable=self.download_count, style="Muted.TLabel").pack(anchor="w")
        settings = self.pages["Тохиргоо"]
        ttk.Label(settings, text="Тохиргоо", style="Title.TLabel").pack(anchor="w", pady=(0, 14))
        ttk.Label(settings, text="Таталт хадгалах хавтас", style="Section.TLabel").pack(anchor="w")
        ttk.Label(settings, textvariable=self.folder, wraplength=700).pack(anchor="w", pady=8)
        ttk.Button(settings, text="Хавтас солих", command=self.pick_folder).pack(anchor="w")
        ttk.Button(settings, text="Эх сурвалж удирдах", command=lambda: self.show_page("Эх сурвалж")).pack(anchor="w", pady=12)
        help_page = self.pages["Тусламж"]
        ttk.Label(help_page, text="Тусламж", style="Title.TLabel").pack(anchor="w", pady=(0, 16))
        for title, body in (
            ("Нэрээр хайх", "Дээд талын мөрөнд нэрээ бичээд Хайх товч дарна. Үр дүнгээ шүүгээд татах файлаа сонгоно."),
            ("Magnet болон torrent", "Magnet холбоосыг Таталтууд хэсэгт нэмнэ. .torrent файлыг Хайлт хэсгээс нээнэ."),
            ("Эх сурвалж", "RSS болон Torznab хаягийг Эх сурвалж хэсгээс нэмнэ. Хайлтын дараа эх сурвалж бүрийн төлөвийг харна."),
        ):
            card = ttk.Frame(help_page, style="Card.TFrame", padding=14)
            card.pack(fill="x", pady=(0, 8))
            ttk.Label(card, text=title, style="DetailTitle.TLabel").pack(anchor="w")
            ttk.Label(card, text=body, style="Detail.TLabel", wraplength=650).pack(anchor="w", pady=(5, 0))
        self.dashboard = Dashboard(root, self)
        self.show_page("Таталтууд")
        self.render_sources()
        self.poll()

    def draw_metric(self, canvas, value, glyph, label, color):
        width, height = canvas.winfo_width(), canvas.winfo_height()
        if width < 60 or height < 25:
            return
        canvas.delete("all")
        canvas.create_polygon(1, 17, 1, 1, 17, 1, width - 17, 1, width - 2, 1,
                              width - 2, 17, width - 2, height - 17, width - 2, height - 2,
                              width - 17, height - 2, 17, height - 2, 1, height - 2,
                              1, height - 17, smooth=True, splinesteps=22,
                              fill="#f9fbff", outline="#d5e3f7")
        y = height / 2
        canvas.create_oval(16, y - 24, 64, y + 24, fill=color, outline="")
        canvas.create_oval(22, y - 20, 53, y - 7, fill="#ffffff", outline="", stipple="gray25")
        canvas.create_text(40, y, text=glyph, fill="white", font=("Segoe UI", 19, "bold"))
        canvas.create_text(78, y - 9, text=value, anchor="w", fill="#0b224c",
                           font=("Segoe UI", 18, "bold"))
        canvas.create_text(79, y + 15, text=label, anchor="w", fill="#526784",
                           font=("Segoe UI", 10))

    def navigate_search(self):
        self.show_page("Таталтууд")
        self.dashboard.search_mode = True
        self.dashboard.page_offsets["Хайлт"] = 0
        self.start_search(False)
        self.dashboard.schedule()

    def make_graph(self, parent, height):
        panel = ttk.Frame(parent, style="Card.TFrame", padding=(12, 8))
        panel.pack(fill="x")
        legend = ttk.Frame(panel, style="Card.TFrame")
        legend.pack(fill="x")
        ttk.Label(legend, text="Хурдны график", style="DetailTitle.TLabel").pack(side="left")
        span = ttk.Combobox(legend, textvariable=self.graph_span, state="readonly", width=9,
                            values=("1 мин", "5 мин", "15 мин", "1 цаг"))
        span.pack(side="right")
        span.bind("<<ComboboxSelected>>", lambda _event: self.render_graphs())
        for label, color in (("● Илгээх", "#008e55"), ("● Таталт", "#006de8")):
            ttk.Label(legend, text=label, style="Detail.TLabel", foreground=color).pack(side="right", padx=9)
        canvas = tk.Canvas(panel, height=height, bg="#f9fbff", highlightthickness=0)
        canvas.pack(fill="x", pady=(5, 0))
        canvas.bind("<Configure>", lambda _event: self.draw_graph(canvas))
        return canvas

    def render_graphs(self):
        for graph in self.graphs:
            if graph.winfo_viewable():
                self.draw_graph(graph)

    def draw_graph(self, canvas):
        canvas.delete("all")
        width, height = canvas.winfo_width(), canvas.winfo_height()
        if width < 70 or height < 30:
            return
        span = {"1 мин": 60, "5 мин": 300, "15 мин": 900, "1 цаг": 3600}[self.graph_span.get()]
        now = monotonic()
        samples = [row for row in self.samples if row[0] >= now - span]
        available = min(span, max(30, now - self.samples[0][0])) if self.samples else span
        left, right, top, bottom = 70, width - 9, 10, height - 13
        peak = max((max(row[1:]) for row in samples), default=0)
        peak = max(1024, peak * 1.12)
        for column in range(13):
            x = left + (right - left) * column / 12
            canvas.create_line(x, top, x, bottom, fill="#e8eff9")
        for row in range(4):
            y = top + (bottom - top) * row / 3
            canvas.create_line(left, y, right, y, fill="#dae7f8")
            canvas.create_text(left - 7, y, text=size_text(peak * (1 - row / 3)) + "/с",
                               anchor="e", fill="#526784", font=("Segoe UI", 8))
        if len(samples) < 2:
            return
        for index, line, shade in ((1, "#0078ff", "#cfe7ff"), (2, "#09a658", "#daf6e7")):
            coords = []
            for stamp, down, up in samples:
                x = max(left, right - ((now - stamp) / available) * (right - left))
                y = bottom - (down if index == 1 else up) / peak * (bottom - top)
                coords.extend((x, y))
            canvas.create_polygon(coords[0], bottom, *coords, coords[-2], bottom, fill=shade, outline="")
            canvas.create_line(*coords, fill=line, width=2)

    def filter_transfers(self, value):
        self.transfer_filter = value
        self.render_transfers()

    def remove_download(self):
        selection = self.downloads.selection()
        if self.busy or not selection:
            return
        key = selection[0]
        if not messagebox.askyesno(APP_NAME, "Таталтыг жагсаалтаас хасах уу? Татсан файл хавтсандаа үлдэнэ.",
                                   parent=self.root):
            return
        try:
            self.engine.remove(key)
            self.downloads.delete(key)
            self.render_transfers()
        except (OSError, RuntimeError):
            self.download_status.set("Таталтыг жагсаалтаас хасаж чадсангүй.")

    def show_page(self, name):
        self.page_name = name
        self.dashboard.search_mode = False
        self.navigation_panel.pack_forget()
        self.page_panel.pack_forget()
        self.dashboard.show()

    def quick_search(self, query):
        if not self.busy and not self.searching:
            self.query.set(query)
            self.navigate_search()

    def render_results(self):
        current = self.result_list.selection()
        selected = current[0] if current else None
        options = ("Бүх эх сурвалж", *sorted({row.source for row in self.results}, key=str.casefold))
        self.source_combo.configure(values=options)
        source = self.source_filter.get()
        if source not in options:
            source = options[0]
            self.source_filter.set(source)
        ordered = [(index, row) for index, row in enumerate(self.results)
                   if (source == options[0] or row.source == source) and self.passes_filters(row)]
        sort = self.result_order.get()
        if sort == "Шинэ хувилбар":
            ordered.sort(key=lambda pair: release_version(pair[1]), reverse=True)
        elif sort in ("Түгээгчээр", "Хэмжээ ихээс"):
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
        total = len(self.results)
        self.match_count.set(f"{len(ordered)} / {total} үр дүн" if len(ordered) != total else f"{total} үр дүн")
        self.show_result_detail()
        if hasattr(self, "dashboard"):
            self.dashboard.schedule()

    def reset_filters(self):
        self.source_filter.set("Бүх эх сурвалж")
        self.platform_filter.set("macOS" if MAC_ARCH else PLATFORMS[0])
        self.format_filter.set(FORMATS[0])
        self.render_results()

    def passes_filters(self, row):
        platform = self.platform_filter.get()
        format_name = self.format_filter.get()
        tokens = set(words(f"{row.title} {unquote(urlsplit(row.url).path)}"))
        platform_tokens = {"Windows": {"windows", "msi", "msix", "exe"},
                           "macOS": {"macos", "dmg", "darwin"}, "Linux": {"linux", "appimage", "deb", "rpm"}}
        format_tokens = {"Суулгац": {"installer", "msi", "msix", "setup", "netinst", "dmg", "pkg"},
                         "Portable": {"portable"}, "Repack": {"repack"},
                         "ISO": {"iso", "netinst", "desktop", "live"},
                         "Эх код": {"source", "src"}}
        compatible = (mac_compatible(row, MAC_ARCH) if MAC_ARCH
                      else platform == PLATFORMS[0] or bool(tokens & platform_tokens[platform]))
        return compatible and (format_name == FORMATS[0] or bool(tokens & format_tokens[format_name]))

    def show_result_detail(self, _event=None):
        selected = self.result_list.selection()
        row = self.visible_results.get(selected[0]) if selected else None
        if row:
            seeders = str(row.seeds) if row.seeds >= 0 else "мэдээлэлгүй"
            self.result_detail.set(f"{row.title}  ·  {row.source}  ·  Түгээгч {seeders}")
        else:
            self.result_detail.set("Файлын мэдээллийг харах бол үр дүнгээс сонгоно уу.")

    def render_sources(self):
        endpoints = self.settings.get("endpoints", [])
        feeds = self.settings.get("feeds", [])
        self.source_table.delete(*self.source_table.get_children())
        providers = providers_for(endpoints, feeds, "", mac_arch=MAC_ARCH)
        for index, (name, _, _) in enumerate(providers):
            kind = ("Албан ёсны" if name in OFFICIAL else "Torznab" if name.startswith("Torznab ") or name in PUBLIC_APIS
                    else "Нийтийн индекс" if name in ("Internet Archive", "LinuxTracker", *FOSS_CATALOGS) else "RSS")
            state = self.source_states.get(name, "Хүлээгдэж байна" if self.searching else "Бэлэн")
            if name == "Internet Archive" and not self.use_archive.get():
                state = "Идэвхгүй"
            label = ("Үр дүн олдсон" if state else "Тохирох үр дүнгүй") if isinstance(state, int) else state
            self.source_table.insert("", "end", tags=("odd" if index % 2 else "even",),
                                     values=(name, kind, label, state if isinstance(state, int) else "—"))
        self.source_count.set(f"{len(providers) - int(not self.use_archive.get())} эх сурвалж")
        if hasattr(self, "dashboard"):
            self.dashboard.schedule()

    def toggle_archive(self):
        if self.searching:
            self.use_archive.set(self.settings.get("use_archive", True))
            return
        self.settings["use_archive"] = self.use_archive.get()
        self.save_settings()
        self.render_sources()

    def table(self, parent, headings):
        frame = ttk.Frame(parent)
        frame.pack(fill="both", expand=True)
        columns = tuple(str(i) for i in range(len(headings)))
        tree = ttk.Treeview(frame, columns=columns, show="headings", height=6, selectmode="browse")
        for key, (label, width) in zip(columns, headings):
            tree.heading(key, text=label)
            tree.column(key, width=width, minwidth=60, stretch=key == "0")
        tree.tag_configure("even", background="#fafcff")
        tree.tag_configure("odd", background="#edf3fc")
        scrollbar = ttk.Scrollbar(frame, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side="right", fill="y")
        tree.pack(side="left", fill="both", expand=True)
        return tree

    def configure_sources(self):
        window = tk.Toplevel(self.root)
        window.title("Хайлтын эх сурвалж нэмэх")
        window.configure(bg="#eff4fc")
        window.transient(self.root)
        window.grab_set()
        fields = {}
        for key, label in (("endpoints", "Torznab API хаяг · Jackett / Prowlarr"), ("feeds", "Torrent RSS / Atom холбоос")):
            ttk.Label(window, text=label).pack(anchor="w", padx=14, pady=(12, 4))
            field = tk.Text(window, width=68, height=4, bg="#f9fbff", fg="#0c1d3b",
                            insertbackground="#006de8", borderwidth=0, padx=8, pady=6)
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

    def configure_dns(self):
        window = tk.Toplevel(self.root)
        window.title("DNS тохиргоо")
        window.transient(self.root)
        window.grab_set()
        choice = tk.StringVar(value=self.dns_provider)
        for provider, label in DNS_LABELS.items():
            ttk.Radiobutton(window, text=label, variable=choice, value=provider).pack(
                anchor="w", padx=18, pady=6)
        ttk.Label(window, text="Сонголт программаа дахин нээхэд хэрэгжинэ.").pack(
            anchor="w", padx=18, pady=8)

        def apply():
            previous = self.dns_provider
            self.settings["dns_provider"] = choice.get()
            if self.save_settings():
                self.dns_provider = choice.get()
                self.dashboard.schedule()
                window.destroy()
            else:
                self.settings["dns_provider"] = previous

        ttk.Button(window, text="Хадгалах", command=apply).pack(anchor="e", padx=18, pady=12)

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
            self.dashboard.entry.focus_set()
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
        use_archive = self.use_archive.get()
        total = len(providers_for(endpoints, feeds, query, use_archive, MAC_ARCH))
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
            failures = sum(not isinstance(state, int) for state in self.source_states.values())
            suffix = f" · {failures} эх сурвалж хариу өгсөнгүй" if failures else ""
            self.status.set(f"{total - failures} / {total} эх сурвалж хариу өгсөн{suffix}")
            if self.pending_download is not None:
                row, self.pending_download = self.pending_download, None
                self.begin_download([row])
            elif automatic:
                candidates = [row for row in self.results if match_rank(query, row) >= 2
                              and self.passes_filters(row)]
                if self.result_order.get() == "Шинэ хувилбар":
                    candidates.sort(key=release_version, reverse=True)
                if candidates:
                    self.begin_download(candidates, suffix=suffix)
                elif self.results:
                    self.status.set("Нэрийн дараалал зөрж байна. Жагсаалтаас сонгоно уу." + suffix)
        self.work(lambda: search_all(query, endpoints, feeds, progress, use_archive, MAC_ARCH), done,
                  f"{total} эх сурвалжаас зэрэг хайж байна…")

    def download_selected(self):
        selected = self.result_list.selection()
        if not selected or selected[0] not in self.visible_results:
            self.status.set("Татах файлаа жагсаалтаас сонгоно уу.")
            return
        row = self.visible_results[selected[0]]
        if self.searching:
            self.pending_download = row
            self.status.set("Сонгосон файл хайлт дуусмагц таталтын жагсаалтад орно.")
            return
        self.begin_download([row])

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
                        payload = None
                        if not row.url.startswith("magnet:"):
                            try:
                                payload = torrent_metadata(row)
                                self.engine.lt.torrent_info(payload)
                            except (OSError, RuntimeError, ValueError):
                                fallback = magnet_for(row.title, row.infohash)
                                if not fallback:
                                    raise
                                return row.title, self.engine.add(row.title, folder, fallback)
                    added = self.engine.add(row.title, folder, row.url, payload)
                    return row.title, added
                except (OSError, RuntimeError, ValueError) as error:
                    last_error = error
            if isinstance(last_error, PermissionError):
                raise DownloadError("Хадгалах хавтас руу бичих эрхгүй байна.") from last_error
            if isinstance(last_error, HTTPError):
                raise DownloadError(f"Эх сурвалж torrent файлыг өгөөгүй (HTTP {last_error.code}).") from last_error
            raise DownloadError("Torrent мэдээллийг нээж чадсангүй. Өөр эх сурвалжийн үр дүн сонгоно уу.") from last_error
        def done(payload):
            title, added = payload
            prefix = "Таталтын жагсаалтад нэмлээ" if added else "Таталтын жагсаалтад байна"
            self.status.set(f"{prefix} · {title}" + suffix)
            self.download_status.set(f"{prefix} · {title}" + suffix)
            self.transfer_filter = "Бүгд"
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
        selected = selected[0] if selected else None
        download_rate = upload_rate = total_bytes = 0
        counts = dict.fromkeys(self.transfer_tabs, 0)
        detail_found = False
        dashboard_rows = []
        for pos, (key, handle) in enumerate(handles.items()):
            if not handle.is_valid():
                continue
            status = handle.status()
            record = records[key]
            upload_rate += status.upload_payload_rate
            paused = record["paused"]
            done = transfer_finished(status)
            current_download = 0 if done else status.download_payload_rate
            progress = 1.0 if done else status.progress
            download_rate += current_download
            total_bytes += status.total_wanted_done
            group = "Алдаа" if status.errc.value() else "Дууссан" if done else "Зогссон" if paused else "Идэвхтэй"
            counts[group] += 1
            counts["Бүгд"] += 1
            if status.errc.value():
                state = "Таталтын алдаа"
            elif done:
                state = "Дууссан"
            elif paused:
                state = "Түр зогссон"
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
            speed = size_text(current_download) + "/с"
            title = status.name or record["name"]
            total = size_text(status.total_wanted) if status.has_metadata else "—"
            upload = size_text(status.upload_payload_rate) + "/с"
            if self.transfer_filter not in ("Бүгд", group):
                if self.downloads.exists(key):
                    self.downloads.delete(key)
                continue
            dashboard_rows.append({
                "key": key, "title": title, "size": total, "progress": progress,
                "down": speed, "up": upload, "eta": eta, "state": state, "group": group,
                "paused": paused, "seeds": status.num_seeds, "peers": status.num_peers,
            })
            blocks = min(6, max(0, round(progress * 6)))
            meter = "━" * blocks + "╌" * (6 - blocks)
            values = (title, total, f"{meter}  {progress:.0%}", speed, upload, eta, state)
            if self.downloads.exists(key):
                if tuple(map(str, self.downloads.item(key, "values"))) != tuple(map(str, values)):
                    self.downloads.item(key, values=values)
            else:
                self.downloads.insert("", "end", iid=key, values=values, tags=("odd" if pos % 2 else "even",))
            if key == selected:
                detail_found = True
                self.detail_title.set(title)
                self.detail_percent.set(f"{progress:.1%}")
                self.download_bar.configure(value=100 * progress)
                self.detail_info.set(
                    f"{state}\n{size_text(status.total_wanted_done)} / {total}\n\n"
                    f"↓ Таталт  {speed}\n↑ Илгээх  {upload}\nҮлдсэн  {eta}\n\n"
                    f"{status.num_seeds} түгээгч · {status.num_peers} холболт")
                tracker_urls = []
                for tracker in handle.trackers()[:3]:
                    parts = urlsplit(tracker["url"])
                    tracker_urls.append(urlunsplit(parts._replace(query="", fragment="")))
                self.tracker_text.set("\n".join(tracker_urls) or "Энэ таталтад tracker бүртгэлгүй.")
                self.toggle_button.configure(text="Үргэлжлүүлэх" if paused else "Түр зогсоох")
        if not detail_found:
            self.detail_title.set("Таталт сонгоно уу")
            self.detail_percent.set("—")
            self.detail_info.set("Явц, хурд, үлдсэн хугацаа энд харагдана.")
            self.download_bar.configure(value=0)
            self.tracker_text.set("Таталт сонгоно уу.")
        self.toggle_button.state(["!disabled"] if detail_found else ["disabled"])
        for label, button in self.transfer_tabs.items():
            button.configure(text=f"{label} ({counts[label]})",
                             style="Primary.TButton" if label == self.transfer_filter else "TButton")
        for variable, value in zip(self.metrics, (size_text(download_rate) + "/с",
                                                   size_text(upload_rate) + "/с", size_text(total_bytes),
                                                   str(counts["Дууссан"]))):
            if variable.get() != value:
                variable.set(value)
        self.download_count.set(f"{counts['Идэвхтэй']} идэвхтэй таталт")
        self.transfer_stats.set(f"↓ {size_text(download_rate)}/с    ↑ {size_text(upload_rate)}/с")
        now = monotonic()
        if not self.samples or now - self.samples[-1][0] >= 1:
            self.samples.append((now, download_rate, upload_rate))
            self.render_graphs()
        self.dashboard.update(dashboard_rows, counts, selected)

    def poll(self):
        while not self.events.empty():
            event, payload = self.events.get_nowait()
            if event == "progress":
                name, state, self.results, total = payload
                self.source_states[name] = state
                responded = sum(isinstance(value, int) for value in self.source_states.values())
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
                self.pending_download = None
                message = (str(error) if isinstance(error, DownloadError)
                           else "Үйлдэл амжилтгүй боллоо. Холболт, файл болон хадгалах хавтсаа шалгана уу.")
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
    global HTTP_OPENER
    root = tk.Tk()
    root.withdraw()
    try:
        import libtorrent
        provider = read_json(DATA / "settings.json", {}).get("dns_provider")
        resolver = Resolver(provider) if provider in ("cloudflare", "google") else None
        HTTP_OPENER = resolver.opener() if resolver else None
        engine = Engine(libtorrent, DATA, resolver)
    except (ImportError, OSError, RuntimeError):
        messagebox.showerror(APP_NAME, "Таталтын хөдөлгүүрийг нээж чадсангүй.")
        root.destroy()
        return
    App(root, engine)
    root.deiconify()
    root.mainloop()


if __name__ == "__main__":
    if "--check-runtime" in sys.argv:
        import libtorrent
        from rainy_dashboard import font
        assert tk.Tcl().eval("info patchlevel")
        assert libtorrent.version and libtorrent.session().get_settings()
        font(15)
        font(15, True)
        for asset in ("rainy-icon.png.b64", "rainy-reference-art.png.b64"):
            assert Path(__file__).with_name(asset).is_file(), asset
    else:
        main()
