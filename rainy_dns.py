"""Application-scoped DNS over HTTPS for HTTP and BitTorrent."""
import concurrent.futures
import contextlib
import http.client
import ipaddress
import json
import select
import socket
import socketserver
import threading
import time
import urllib.parse
import urllib.request

PROVIDERS = {
    "cloudflare": ("cloudflare-dns.com", "1.1.1.1", "/dns-query"),
    "google": ("dns.google", "8.8.8.8", "/resolve"),
}
LABELS = {"system": "Системийн DNS", "cloudflare": "Cloudflare DoH", "google": "Google DoH"}


class Resolver:
    def __init__(self, provider):
        self.host, self.bootstrap, self.path = PROVIDERS[provider]
        self.cache = {}
        self.lock = threading.Lock()
        self.queries = concurrent.futures.ThreadPoolExecutor(max_workers=8)

    def addresses(self, host):
        try:
            return (str(ipaddress.ip_address(host)),)
        except ValueError:
            pass
        # User-configured local indexers keep their local hostnames.
        host = host.rstrip(".").encode("idna").decode("ascii").lower()
        if "." not in host or host.endswith((".local", ".localhost")):
            return tuple(dict.fromkeys(info[4][0] for info in socket.getaddrinfo(host, None)))
        with self.lock:
            cached = self.cache.get(host)
        if cached and cached[0] > time.monotonic():
            return cached[1]
        jobs = [self.queries.submit(self.lookup, host, kind) for kind in (1, 28)]
        addresses, lifetimes = [], []
        for job in jobs:
            try:
                for ttl, address in job.result():
                    addresses.append(address)
                    lifetimes.append(ttl)
            except (OSError, ValueError, http.client.HTTPException):
                continue
        if not addresses:
            raise socket.gaierror(f"DoH lookup failed for {host}")
        result = tuple(dict.fromkeys(addresses))
        with self.lock:
            if len(self.cache) >= 1024:
                self.cache.clear()
            self.cache[host] = (time.monotonic() + min(300, *lifetimes), result)
        return result

    def lookup(self, name, kind):
        connection = http.client.HTTPSConnection(self.host, timeout=5)
        connection._create_connection = lambda _endpoint, *args: socket.create_connection(
            (self.bootstrap, 443), *args)
        with contextlib.closing(connection):
            query = urllib.parse.urlencode({"name": name, "type": kind})
            connection.request("GET", f"{self.path}?{query}", headers={"Accept": "application/dns-json"})
            response = connection.getresponse()
            if response.status != 200:
                raise OSError(f"DoH HTTP {response.status}")
            data = json.loads(response.read(65536))
        if data.get("Status") != 0:
            return []
        return [(max(0, int(answer["TTL"])), str(ipaddress.ip_address(answer["data"])))
                for answer in data.get("Answer", []) if answer["type"] == kind]

    def connect(self, endpoint, timeout=socket._GLOBAL_DEFAULT_TIMEOUT, source_address=None):
        host, port = endpoint
        error = None
        for address in self.addresses(host):
            try:
                return socket.create_connection((address, port), timeout, source_address)
            except OSError as exc:
                error = exc
        raise error or OSError("No usable address")

    def opener(self):
        def connect_with(connection_type):
            def factory(host, **kwargs):
                connection = connection_type(host, **kwargs)
                connection._create_connection = self.connect
                return connection
            return factory

        class HTTP(urllib.request.HTTPHandler):
            def http_open(handler, request):
                return handler.do_open(connect_with(http.client.HTTPConnection), request)

        class HTTPS(urllib.request.HTTPSHandler):
            def https_open(handler, request):
                return handler.do_open(connect_with(http.client.HTTPSConnection), request)

        return urllib.request.build_opener(urllib.request.ProxyHandler({}), HTTP(), HTTPS())


def read_exact(stream, size):
    value = bytearray()
    while len(value) < size:
        chunk = stream.read(size - len(value))
        if not chunk:
            raise EOFError
        value.extend(chunk)
    return bytes(value)


def endpoint(stream):
    kind = read_exact(stream, 1)[0]
    if kind == 3:
        host = read_exact(stream, read_exact(stream, 1)[0]).decode("ascii")
    elif kind in (1, 4):
        host = str(ipaddress.ip_address(read_exact(stream, 4 if kind == 1 else 16)))
    else:
        raise ValueError("Unsupported SOCKS address")
    return host, int.from_bytes(read_exact(stream, 2), "big")


def pack_endpoint(host, port):
    ip = ipaddress.ip_address(host)
    return bytes((1 if ip.version == 4 else 4,)) + ip.packed + port.to_bytes(2, "big")


class SocksHandler(socketserver.StreamRequestHandler):
    rbufsize = 0

    def handle(self):
        self.request.settimeout(15)
        try:
            version, count = read_exact(self.rfile, 2)
            if version != 5 or 0 not in read_exact(self.rfile, count):
                self.request.sendall(b"\x05\xff")
                return
            self.request.sendall(b"\x05\x00")
            version, command, _ = read_exact(self.rfile, 3)
            host, port = endpoint(self.rfile)
            if version != 5:
                return
            if command == 1:
                try:
                    remote = self.server.resolver.connect((host, port), 8)
                except OSError:
                    self.reply(4)
                    return
                with remote:
                    self.reply(0)
                    self.relay(remote)
            elif command == 3:
                self.relay_udp()
            else:
                self.reply(7)
        except (OSError, EOFError, ValueError):
            return

    def reply(self, code, address=("0.0.0.0", 0)):
        self.request.sendall(bytes((5, code, 0)) + pack_endpoint(*address))

    def relay(self, remote):
        while True:
            ready, _, _ = select.select((self.request, remote), (), (), 180)
            if not ready:
                return
            for source in ready:
                data = source.recv(65536)
                if not data:
                    return
                (remote if source is self.request else self.request).sendall(data)

    def relay_udp(self):
        import io

        with contextlib.ExitStack() as resources:
            receiver = resources.enter_context(socket.socket(socket.AF_INET, socket.SOCK_DGRAM))
            receiver.bind(("127.0.0.1", 0))
            outgoing = {4: resources.enter_context(socket.socket(socket.AF_INET, socket.SOCK_DGRAM))}
            try:
                outgoing[6] = resources.enter_context(socket.socket(socket.AF_INET6, socket.SOCK_DGRAM))
            except OSError:
                pass
            self.reply(0, receiver.getsockname())
            client = None
            destinations = {}
            while True:
                ready, _, _ = select.select((self.request, receiver, *outgoing.values()), (), ())
                if self.request in ready:
                    return
                for source in ready:
                    data, origin = source.recvfrom(65535)
                    if source is receiver:
                        if (client and client != origin) or data[:3] != b"\0\0\0":
                            continue
                        client = origin
                        try:
                            packet = io.BytesIO(data[3:])
                            host, port = endpoint(packet)
                            for address in self.server.resolver.addresses(host):
                                target = outgoing.get(ipaddress.ip_address(address).version)
                                if target is not None:
                                    target.sendto(packet.read(), (address, port))
                                    if len(destinations) >= 4096:
                                        destinations.pop(next(iter(destinations)))
                                    destinations[address, port] = None
                                    break
                        except (OSError, EOFError, ValueError):
                            continue
                    elif client and origin[:2] in destinations:
                        response = b"\0\0\0" + pack_endpoint(*origin[:2]) + data
                        receiver.sendto(response, client)


class DnsProxy(socketserver.ThreadingTCPServer):
    daemon_threads = True

    def __init__(self, resolver):
        self.resolver = resolver
        super().__init__(("127.0.0.1", 0), SocksHandler)
        threading.Thread(target=self.serve_forever, daemon=True).start()

    def settings(self, libtorrent):
        return {
            "proxy_type": int(libtorrent.proxy_type_t.socks5),
            "proxy_hostname": "127.0.0.1",
            "proxy_port": self.server_address[1],
            "proxy_hostnames": True,
            "proxy_peer_connections": True,
            "proxy_tracker_connections": True,
            "force_proxy": True,
        }
