"""Every HTTP connection the app makes is created here, so the proxy applies to all of them.

Internet services (c411, TMDb, the Zen Lab snapshot, images, the speed test) go through
the proxy when one is set. The Torrent Client, usually on this computer or the local
network, goes through it only when the user asks.

In the Web UI, `network.Network` chooses a connection (a VPN or a proxy) for each service.
Every client then looks its way up again at each request, so that a change, or a VPN that
drops, applies at once to connections already kept. A service whose connection is down gets
an address that answers nothing, never a direct connection.
"""

from __future__ import annotations

import base64
import ipaddress
import socket
import ssl
import threading
import time
import urllib.request
from collections.abc import Callable
from typing import Any, Literal
from urllib.parse import quote, unquote, urlsplit, urlunsplit

import httpcore
import httpx

SCHEMES = ("http", "https", "socks5", "socks5h")

Service = Literal["trackers", "torrents", "info", "notify", "assistant", "updates"]
SERVICES: tuple[Service, ...] = (
    "trackers",
    "torrents",  # the built-in client: what it exchanges with the other members
    "info",
    "notify",
    "assistant",
    "updates",
)
BLOCKED = "socks5h://127.0.0.1:9"  # nothing listens there: the request fails, and nothing leaks
HANDSHAKE = 30.0  # seconds a proxy may take to answer
_LOCAL_NAMES = (".local", ".lan", ".home", ".internal", ".localdomain", ".home.arpa", ".localhost")
_SHARED = ipaddress.ip_network("100.64.0.0/10")  # Tailscale, carriers: not on the internet

_NEWER = ("notify", "assistant")  # they ignored the proxy, and may be on the home network

_internet: str | None = None
_torrent_client: str | None = None
_services: dict[str, str | None] | None = None  # None: one proxy for everything, or none
_clients_local: bool = False
_resolved: dict[str, tuple[float, bool]] = {}


class TrackerTimeouts:
    """A 522 is an origin outage. Other searches and keys cannot get around it."""

    message = "The tracker did not respond (HTTP 522). Retry in one minute."

    def __init__(self, clock: Callable[[], float]) -> None:
        self._clock = clock
        self._until: dict[tuple[str, str | None, int | None], float] = {}
        self._lock = threading.Lock()

    def check(self, url: str) -> None:
        parts = urlsplit(url)
        origin = (parts.scheme, parts.hostname, parts.port)
        with self._lock:
            if self._until.get(origin, 0) > self._clock():
                raise httpx.ConnectTimeout(self.message)
            self._until.pop(origin, None)

    def observe(self, url: str, response: httpx.Response) -> None:
        if response.status_code == 522:
            parts = urlsplit(url)
            with self._lock:
                self._until[(parts.scheme, parts.hostname, parts.port)] = self._clock() + 60
            raise httpx.HTTPStatusError(self.message, request=response.request, response=response)


def proxy_url(address: str, username: str = "", password: str = "") -> str | None:
    """The proxy address with its credentials; None for no proxy. Raises ValueError when
    the address is not one the app can use."""
    address = address.strip()
    if not address:
        return None
    parts = urlsplit(address if "://" in address else f"http://{address}")
    if parts.scheme not in SCHEMES or not parts.hostname or not parts.port:
        raise ValueError(
            f"{address}: a proxy is http://, https://, socks5:// or socks5h:// "
            "followed by host:port"
        )
    netloc = f"{parts.hostname}:{parts.port}"
    if username:
        auth = quote(username, safe="")
        if password:
            auth += ":" + quote(password, safe="")
        netloc = f"{auth}@{netloc}"
    return urlunsplit((parts.scheme, netloc, "", "", ""))


def configure(proxy: str | None, for_torrent_client: bool = False) -> None:
    """Use `proxy` (from proxy_url) for every connection made from now on."""
    global _internet, _torrent_client, _services
    _internet = proxy
    _torrent_client = proxy if for_torrent_client else None
    _services = None


def configure_services(
    services: dict[str, str | None], clients: str | None = None, clients_local: bool = False
) -> None:
    """A way out for each service. `clients`: the one for Torrent Clients and media servers on
    the internet; those of the home network stay direct unless `clients_local`."""
    global _internet, _torrent_client, _services, _clients_local
    _services = {name: services.get(name) for name in SERVICES}
    _internet, _torrent_client, _clients_local = services.get("trackers"), clients, clients_local


def _is_local(address: str) -> bool:
    ip = ipaddress.ip_address(address.split("%")[0])
    return not ip.is_global or ip in _SHARED


def is_local(host: str, *, look_up: bool = False) -> bool:
    """Whether a host is on this computer or the home network. A name is judged by its form,
    or by its address with `look_up` (for the servers the owner set up)."""
    host = host.strip("[]").rstrip(".").lower()
    try:
        return _is_local(host)
    except ValueError:
        pass
    if "." not in host or host.endswith(_LOCAL_NAMES):
        return True
    if not look_up:
        return False
    known = _resolved.get(host)
    if known and known[0] > time.monotonic():
        return known[1]
    try:
        found = {str(item[4][0]) for item in socket.getaddrinfo(host, None)}
        local = bool(found) and all(_is_local(address) for address in found)
    except (OSError, ValueError):
        return False
    _resolved[host] = time.monotonic() + 300, local
    return local


def route(service: Service, host: str = "", *, torrent_client: bool = False) -> str | None:
    """The proxy that carries this service to `host` now; None for a direct connection."""
    if _services is None:
        if service in _NEWER and host and is_local(host):
            return None
        return _torrent_client if torrent_client else _internet
    if torrent_client:
        if _torrent_client is None or (
            not _clients_local and host and is_local(host, look_up=True)
        ):
            return None
        return _torrent_client
    way = _services.get(service)
    return None if way is None or (host and is_local(host)) else way


class _Stream(httpcore.NetworkStream):
    """httpcore waits for a SOCKS5 proxy's answers without any limit: a VPN that drops at that
    moment would hold the caller for ever. TLS starts a stream of its own, without this limit."""

    def __init__(self, stream: httpcore.NetworkStream) -> None:
        self.stream = stream

    def read(self, max_bytes: int, timeout: float | None = None) -> bytes:
        return self.stream.read(max_bytes, HANDSHAKE if timeout is None else timeout)

    def write(self, buffer: bytes, timeout: float | None = None) -> None:
        self.stream.write(buffer, timeout)

    def close(self) -> None:
        self.stream.close()

    def start_tls(self, *args: Any, **kwargs: Any) -> httpcore.NetworkStream:
        return self.stream.start_tls(*args, **kwargs)

    def get_extra_info(self, info: str) -> Any:
        return self.stream.get_extra_info(info)


class _Backend(httpcore.SyncBackend):
    def connect_tcp(self, *args: Any, **kwargs: Any) -> httpcore.NetworkStream:
        return _Stream(super().connect_tcp(*args, **kwargs))


def _transport(way: str | None, options: dict[str, Any]) -> httpx.HTTPTransport:
    made = httpx.HTTPTransport(proxy=way, **options)
    if way and way.startswith("socks"):
        made._pool._network_backend = _Backend()
    return made


class _Way(httpx.BaseTransport):
    """Sends each request by the way its service takes at that moment."""

    def __init__(self, service: Service, torrent_client: bool, options: dict[str, Any]) -> None:
        self.service, self.torrent_client, self.options = service, torrent_client, options
        self.lock = threading.Lock()
        self.open: dict[str | None, httpx.HTTPTransport] = {}

    def _environment(self, url: httpx.URL) -> str | None:
        """The system's proxy (HTTPS_PROXY…), as httpx follows it for a direct connection."""
        if not self.options.get("trust_env", True):
            return None
        proxies = urllib.request.getproxies()
        found = proxies.get(url.scheme) or proxies.get("all")
        if not found or urllib.request.proxy_bypass(url.host):
            return None
        return found if "://" in found else f"http://{found}"

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        way = route(self.service, request.url.host, torrent_client=self.torrent_client)
        way = way or self._environment(request.url)
        with self.lock:
            transport = self.open.get(way)
            if transport is None:
                transport = self.open[way] = _transport(way, self.options)
        return transport.handle_request(request)

    def close(self) -> None:
        with self.lock:
            transports, self.open = list(self.open.values()), {}
        for transport in transports:
            transport.close()


def current() -> tuple[str | None, str | None]:
    """The proxies in use, internet and Torrent Client: connections kept open compare it
    to know when to be made again."""
    return _internet, _torrent_client


_TRANSPORT = ("verify", "cert", "trust_env", "http1", "http2", "limits")


def client(
    *, service: Service = "info", torrent_client: bool = False, **kwargs: Any
) -> httpx.Client:
    """An httpx client through the proxy that applies to this kind of connection."""
    if kwargs.get("transport") is not None:
        return httpx.Client(**kwargs)
    kwargs.pop("transport", None)
    if _services is None and service not in _NEWER:
        return httpx.Client(proxy=route(service, torrent_client=torrent_client), **kwargs)
    options = {name: kwargs.pop(name) for name in _TRANSPORT if name in kwargs}
    return httpx.Client(transport=_Way(service, torrent_client, options), **kwargs)


def transport(service: Service, host: str, **options: Any) -> httpx.HTTPTransport:
    """One connection's transport, for callers that choose the address themselves."""
    return _transport(route(service, host), options)


def connect(service: Service, host: str, port: int, timeout: float) -> socket.socket:
    """A plain TCP connection by the way of this service: IRC, email, the sign-in window."""
    way = route(service, host)
    if way is None:
        return socket.create_connection((host, port), timeout=timeout)
    parts = urlsplit(way)
    user, password = unquote(parts.username or ""), unquote(parts.password or "")
    assert parts.hostname and parts.port
    if parts.scheme.startswith("socks5"):
        import socks

        try:
            return socks.create_connection(
                (host, port),
                timeout=timeout,
                proxy_type=socks.SOCKS5,
                proxy_addr=parts.hostname,
                proxy_port=parts.port,
                proxy_rdns=parts.scheme == "socks5h",
                proxy_username=user or None,
                proxy_password=password or None,
            )
        except socks.ProxyError as error:
            raise ConnectionError("The connection through the VPN or proxy failed.") from error
    sock = socket.create_connection((parts.hostname, parts.port), timeout=timeout)
    try:
        if parts.scheme == "https":
            sock = ssl.create_default_context().wrap_socket(sock, server_hostname=parts.hostname)
        name = f"[{host}]:{port}" if ":" in host else f"{host}:{port}"
        head = f"CONNECT {name} HTTP/1.1\r\nHost: {name}\r\n"
        if user:
            login = base64.b64encode(f"{user}:{password}".encode()).decode()
            head += f"Proxy-Authorization: Basic {login}\r\n"
        sock.sendall(head.encode() + b"\r\n")
        answer = bytearray()
        while not answer.endswith(b"\r\n\r\n"):
            byte = sock.recv(1)  # what follows the blank line belongs to the caller
            if not byte or len(answer) > 16384:
                raise ConnectionError("The proxy closed the connection.")
            answer += byte
        if answer.split(None, 2)[1:2] != [b"200"]:
            raise ConnectionError("The proxy refused the connection.")
        return sock
    except BaseException:
        sock.close()
        raise


def addresses(service: Service, host: str, port: int) -> list[str]:
    """The addresses of a host, asked by the same way as the connection itself."""
    way = route(service, host)
    try:
        return [str(ipaddress.ip_address(host.strip("[]")))]
    except ValueError:
        pass
    if way is None or not way.startswith("socks5h"):
        return [str(item[4][0]) for item in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)]
    with httpx.Client(proxy=way, timeout=15, trust_env=False) as http:
        answer = http.get(
            "https://1.1.1.1/dns-query",
            params={"name": host, "type": "A"},
            headers={"Accept": "application/dns-json"},
        )
        answer.raise_for_status()
        return [r["data"] for r in answer.json().get("Answer", []) if r.get("type") == 1]


def requests_proxies(address: str = "") -> dict[str, str]:
    """The Torrent Client's proxy as the requests library takes it (qBittorrent's adapter);
    empty for a direct connection."""
    parts = urlsplit(address if "://" in address else f"//{address}")
    way = route("info", parts.hostname or "", torrent_client=True)
    return {"http": way, "https": way} if way else {}


class Relay:
    """A proxy on this computer for the sign-in window's browser, which cannot give a proxy its
    password: it opens each HTTPS connection by the way of `service`. Open with the window."""

    def __init__(self, service: Service) -> None:
        self.service = service
        self.server = socket.create_server(("127.0.0.1", 0))
        self.port = int(self.server.getsockname()[1])
        threading.Thread(target=self._accept, daemon=True, name="relay").start()

    def _accept(self) -> None:
        while True:
            try:
                near, _ = self.server.accept()
            except OSError:
                return
            threading.Thread(target=self._carry, args=(near,), daemon=True, name="relay").start()

    def _carry(self, near: socket.socket) -> None:
        with near:
            try:
                near.settimeout(20)
                head = b""
                while b"\r\n\r\n" not in head and len(head) < 65536:
                    if not (data := near.recv(4096)):
                        return
                    head += data
                verb, target, *_ = head.split(None, 2)
                host, _, port = target.decode("ascii").rpartition(":")
                if verb != b"CONNECT" or not port.isdigit():
                    near.sendall(b"HTTP/1.1 405 Method Not Allowed\r\n\r\n")
                    return
                try:
                    far = connect(self.service, host.strip("[]"), int(port), 20)
                except OSError:
                    near.sendall(b"HTTP/1.1 502 Bad Gateway\r\n\r\n")
                    return
                with far:
                    near.sendall(b"HTTP/1.1 200 OK\r\n\r\n")
                    near.settimeout(None)
                    far.settimeout(None)
                    back = threading.Thread(target=self._pump, args=(far, near), daemon=True)
                    back.start()
                    self._pump(near, far)
                    back.join()
            except (OSError, ValueError):
                return

    @staticmethod
    def _pump(source: socket.socket, target: socket.socket) -> None:
        try:
            while data := source.recv(65536):
                target.sendall(data)
        except OSError:
            pass
        for end in (source, target):  # one side is over: so is the connection
            try:
                end.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    def close(self) -> None:
        try:
            self.server.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self.server.close()


def redacted(proxy: str | None) -> str:
    """The proxy address without its password, for messages and logs."""
    if not proxy:
        return ""
    parts = urlsplit(proxy)
    netloc = f"{parts.hostname}:{parts.port}"
    if parts.username:
        netloc = f"{parts.username}@{netloc}"
    return urlunsplit((parts.scheme, netloc, "", "", ""))


TRACE_URL = "https://c411.org/cdn-cgi/trace"  # c411 is behind Cloudflare, which echoes it


def seen(proxy: str | None) -> tuple[str, str]:
    """The IP address c411 sees when the app connects through `proxy`, and its country code."""
    with httpx.Client(proxy=proxy, timeout=20) as http:
        r = http.get(TRACE_URL)
        r.raise_for_status()
    values = dict(line.split("=", 1) for line in r.text.splitlines() if "=" in line)
    if not values.get("ip"):
        raise ValueError("c411 answered without saying which address it sees")
    return values["ip"], values.get("loc", "")


def address_seen(proxy: str | None) -> str:
    return seen(proxy)[0]
