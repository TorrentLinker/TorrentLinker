"""The VPNs and proxies the app can use, and which service goes through which.

The app itself opens only plain proxies (SOCKS5, HTTP, HTTPS). Everything else is opened by
sing-box, an existing program under its own licence that runs beside the app as an ordinary user:
it creates no network interface and changes nothing for the rest of the computer. It gets its
settings on its standard input, so that no key is written to a file, and gives each connection a
door on this computer that only this app has the password of.

A service whose connection is starting, missing or down is blocked (`net.BLOCKED`), unless the
owner chose to go direct meanwhile.
"""

from __future__ import annotations

import atexit
import collections
import contextlib
import hashlib
import json
import logging
import os
import re
import secrets as random
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

from torrentlinker import net, vpn_config
from torrentlinker.vpn_config import ENGINE, KINDS, NATIVE

logger = logging.getLogger(__name__)
FIELDS = ("host", "port", "username", "brand", "interface", "exit_node")
SECRETS = ("config", "password", "key", "link")
LIMIT = 256 * 1024
WATCH = 20.0  # seconds between two looks at the connections in use
PATIENCE = 20.0  # for a connection to carry its first traffic
PROBES = (("1.1.1.1", 443), ("9.9.9.9", 443))
# What sing-box writes, as a sentence for the owner. Its lines are never shown: they name servers.
REASONS = (
    (
        r"auth.*(fail|reject|denied)|AUTH_FAILED|unable to authenticate|invalid auth|login failed"
        r"|bad (user|password)",
        "The VPN or proxy refused the username, password or key.",
    ),
    (
        r"host key",
        "This SSH server is not the one of the first connection. If you changed it, remove this "
        "connection and add it again.",
    ),
    (r"certificate|x509|tls: ", "The server's certificate was refused."),
    (r"no such (device|network)|bind.*device", "This network no longer exists on this computer."),
    (r"no such host|lookup .*(fail|no)|NXDOMAIN", "The server's name was not found."),
    (r"refused", "The server refuses the connection. Check the address and the port."),
)


SILENT = "No answer through this connection. Check its settings, then try again."


def engine_path() -> str | None:
    """TL_SING_BOX, the one the desktop app carries, or the one installed."""
    chosen = os.environ.get("TL_SING_BOX", "")
    if chosen:
        return chosen if os.access(chosen, os.X_OK) else None
    if carried := getattr(sys, "_MEIPASS", ""):  # where the app's own files are, or are unpacked
        own = Path(carried) / ("sing-box.exe" if sys.platform == "win32" else "sing-box")
        if os.access(own, os.X_OK):
            return str(own)
    return shutil.which("sing-box")


def tor_path() -> str | None:
    return shutil.which("tor")


def interfaces() -> list[dict[str, str]]:
    """The networks of this computer and their address, without the one that never leaves it."""
    if sys.platform != "linux":
        return []
    import fcntl
    import struct

    found = []
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        for _, name in socket.if_nameindex():
            address = ""
            with contextlib.suppress(OSError):  # SIOCGIFADDR: an IPv4 address, if it has one
                answer = fcntl.ioctl(probe, 0x8915, struct.pack("256s", name.encode()[:15]))
                address = socket.inet_ntoa(answer[20:24])
            if name != "lo":
                found.append({"name": name, "address": address})
    return found


def _is_engine(pid: int, folder: Path) -> bool:
    """Whether this process is an engine started for this folder, not one that got its number."""
    if sys.platform == "linux":
        try:
            words = Path(f"/proc/{pid}/cmdline").read_bytes().decode("utf-8", "replace")
        except OSError:
            return False
        return str(folder) in words.split("\0")
    ask = ["ps", "-ww", "-o", "args=", "-p", str(pid)]
    if sys.platform == "win32":
        ask = ["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"]
    try:
        said = subprocess.run(
            ask,
            capture_output=True,
            timeout=10,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ).stdout.decode("utf-8", "replace")
    except (OSError, subprocess.SubprocessError):
        return False
    return "sing-box.exe" in said if sys.platform == "win32" else f"-D {folder} " in said


def stop_left_behind(folder: Path) -> None:
    """An app that was killed or crashed could not stop its engine: the next start does."""
    for mark in folder.glob("engine-*.pid"):
        pid = int(mark.stem.removeprefix("engine-") or 0)
        if pid > 1 and _is_engine(pid, folder):
            with contextlib.suppress(OSError):
                if sys.platform == "win32":
                    os.kill(pid, signal.SIGTERM)  # Windows: ends it at once
                else:
                    os.killpg(pid, signal.SIGKILL)  # with its Tor
        mark.unlink(missing_ok=True)


class Engine:
    """One sing-box process and the doors it opens."""

    def __init__(
        self,
        connections: list[tuple[str, str, dict[str, Any], dict[str, str]]],
        folder: Path,
        *,
        names: bool,
        doors: Engine | None = None,
    ) -> None:
        path = engine_path()
        if path is None:
            raise ValueError("The VPN engine is not installed here.")
        # A new engine takes the doors of the one before: clients kept open still know them.
        self.user = "app"
        self.helpers = any(kind == "tor" for _, kind, *_ in connections)  # in its process group
        self.password: str = doors.password if doors else random.token_urlsafe(24)
        self.lines: collections.deque[str] = collections.deque(maxlen=60)
        self.ports: dict[str, int] = {}
        pieces = []
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        with contextlib.ExitStack() as held:
            for identifier, kind, values, secret in connections:
                state = folder / f"{kind}-{identifier}"
                place, settings, servers = vpn_config.piece(
                    kind, values, secret, state=str(state), tor=tor_path()
                )
                if kind in ("tailscale", "tor"):
                    state.mkdir(mode=0o700, parents=True, exist_ok=True)
                before = doors.ports.get(identifier, 0) if doors else 0
                try:
                    door = held.enter_context(socket.create_server(("127.0.0.1", before)))
                except OSError:
                    door = held.enter_context(socket.create_server(("127.0.0.1", 0)))
                self.ports[identifier] = door.getsockname()[1]
                pieces.append((identifier, self.ports[identifier], kind, place, settings, servers))
        settings = vpn_config.engine_settings(pieces, self.user, self.password, names=names)
        kept = ("PATH", "LANG", "TZ", "SSL_CERT_FILE", "SSL_CERT_DIR", "SYSTEMROOT", "TEMP")
        self.process = subprocess.Popen(
            [path, "run", "--disable-color", "-D", str(folder), "-c", "stdin"],
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            env={**{k: os.environ[k] for k in kept if k in os.environ}, "HOME": str(folder)},
            start_new_session=sys.platform != "win32",
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),  # no console on Windows
        )
        self.mark = folder / f"engine-{self.process.pid}.pid"
        self.mark.touch()
        assert self.process.stdin is not None
        with contextlib.suppress(BrokenPipeError):
            self.process.stdin.write(json.dumps(settings).encode())
            self.process.stdin.close()
        threading.Thread(target=self._listen, daemon=True, name="vpn-engine-log").start()
        atexit.register(self.stop)

    def _listen(self) -> None:
        assert self.process.stderr is not None
        for line in self.process.stderr:
            self.lines.append(line.decode("utf-8", "replace")[:500])

    @property
    def running(self) -> bool:
        return self.process.poll() is None

    def door(self, identifier: str) -> str:
        return f"socks5h://{self.user}:{self.password}@127.0.0.1:{self.ports[identifier]}"

    def reason(self) -> str:
        for line in reversed(list(self.lines)):
            for pattern, sentence in REASONS:
                if re.search(pattern, line, re.I):
                    return sentence
        return SILENT

    def stop(self) -> None:
        atexit.unregister(self.stop)
        if self.running:
            self.process.terminate()
            try:
                self.process.wait(3)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
        if self.helpers and sys.platform != "win32":
            # Tor outlives an engine that crashed, and its folder then refuses the next one.
            self.helpers = False
            with contextlib.suppress(OSError):
                os.killpg(self.process.pid, signal.SIGKILL)
        self.mark.unlink(missing_ok=True)


def carries(way: str) -> bool:
    """Whether a connection reaches the internet now."""
    import socks

    parts = net.urlsplit(way)
    for host, port in PROBES:
        try:
            if parts.scheme.startswith("socks5"):
                socks.create_connection(
                    (host, port),
                    timeout=6,
                    proxy_type=socks.SOCKS5,
                    proxy_addr=parts.hostname,
                    proxy_port=parts.port,
                    proxy_rdns=True,
                    proxy_username=net.unquote(parts.username or "") or None,
                    proxy_password=net.unquote(parts.password or "") or None,
                ).close()
            else:  # an HTTP proxy may allow few destinations: that it answers is enough
                socket.create_connection((parts.hostname or "", parts.port or 0), timeout=6).close()
            return True
        except OSError:
            continue
    return False


class Network:
    """The owner's connections. `settings.network` keeps what is not secret; keys, passwords
    and files are secrets, one by one, so that they are also removed from any text."""

    def __init__(self, setup: Any, folder: Path) -> None:
        self.setup, self.folder = setup, folder
        self.lock = setup.lock  # the settings' own: nothing is saved over a change made here
        self.wake, self.closing = threading.Event(), threading.Event()
        self.engine: Engine | None = None
        self.last: Engine | None = None  # stopped: its doors are used again
        self.mark = ""  # what the running engine was started with
        self.states: dict[str, str] = {}  # id: connecting, on, down
        self.reasons: dict[str, str] = {}
        self.tested: dict[str, dict[str, str]] = {}
        self.thread: threading.Thread | None = None
        self.tries = 0
        self.on_routes: Callable[[], None] | None = None  # the ways may have changed
        stop_left_behind(folder)
        self._adopt()
        self.apply()

    # What is kept -----------------------------------------------------------------------

    @property
    def data(self) -> dict[str, Any]:
        data = self.setup.settings.network
        data.setdefault("connections", [])
        data.setdefault("all", "")
        data.setdefault("by", {})
        data.setdefault("block", True)
        data.setdefault("dns", True)
        return data

    def _adopt(self) -> None:
        """The single proxy of earlier versions becomes a connection, used by what used it."""
        old, data = self.setup.settings.proxy, self.data
        if data.get("adopted") or not old.address.strip():
            return
        with contextlib.suppress(ValueError):
            parts = net.urlsplit(net.proxy_url(old.address) or "")
            kind = parts.scheme.replace("socks5h", "socks5")
            data["connections"].append(
                {
                    "id": "proxy",
                    "name": "Proxy",
                    "kind": kind,
                    "host": parts.hostname or "",
                    "port": parts.port,
                    "username": old.username,
                }
            )
            data["all"] = "by"
            data["by"] = dict.fromkeys(net.SERVICES, "proxy")
            data["dns"] = parts.scheme != "socks5"
            if old.torrent_client:
                data["clients"] = "proxy"
            if password := self.setup.secrets.get("proxy-password"):
                self.setup.secrets.update({"network:proxy:password": password})
        data["adopted"] = True
        self.setup.save()

    def _one(self, identifier: str) -> dict[str, Any]:
        for connection in self.data["connections"]:
            if connection["id"] == identifier:
                return dict(connection)
        raise KeyError(identifier)

    def _secret(self, identifier: str) -> dict[str, str]:
        found = {
            name: value
            for name in SECRETS
            if (value := self.setup.secrets.get(f"network:{identifier}:{name}"))
        }
        if identifier == "proxy" and "proxy-password" in self.setup.secrets.files:
            found["password"] = self.setup.secrets.get("proxy-password")
        return found

    def _chosen(self) -> dict[str, str]:
        """The connection each service was given; "" for none."""
        data = self.data
        if data["all"] == "by":
            by = data["by"]
            # A choice made before torrents could be chosen: with the trackers, never directly.
            return {
                name: by.get(name, by.get("trackers", "") if name == "torrents" else "")
                for name in net.SERVICES
            }
        return dict.fromkeys(net.SERVICES, data["all"])

    def _clients(self) -> tuple[str, bool]:
        """Torrent Clients and media servers: the whole app's connection for those on the
        internet, or the one an earlier version sent them all through."""
        data = self.data
        if data.get("clients"):
            return data["clients"], True
        return ("" if data["all"] == "by" else data["all"]), False

    def _used(self) -> list[str]:
        used = {*self._chosen().values(), self._clients()[0]} - {""}
        return [c["id"] for c in self.data["connections"] if c["id"] in used]

    # What the settings page asks ----------------------------------------------------------

    def snapshot(self) -> dict[str, Any]:
        with self.lock:
            data, used = self.data, set(self._used())
            rows = []
            for c in data["connections"]:
                secret = self._secret(c["id"])
                try:
                    server = vpn_config.described(c["kind"], c, secret)
                except ValueError:
                    server = ""
                rows.append(
                    {
                        **{k: c.get(k) for k in ("id", "name", "kind", *FIELDS)},
                        "secrets": sorted(secret),
                        "server": server,
                        "used": c["id"] in used,
                        "state": self.states.get(c["id"], "connecting") if c["id"] in used else "",
                        "reason": self.reasons.get(c["id"], ""),
                        **self.tested.get(c["id"], {}),
                    }
                )
            return {
                "connections": rows,
                "all": data["all"],
                "by": self._chosen(),
                "block": data["block"],
                "dns": data["dns"],
                "clients": bool(data.get("clients")),
                "engine": engine_path() is not None,
                "tor": tor_path() is not None,
                "interfaces": interfaces(),
            }

    def _read(self, body: dict[str, Any]) -> tuple[dict[str, Any], dict[str, str]]:
        """A connection as typed, completed with the secrets already kept, and checked."""
        identifier, kind = str(body.get("id") or ""), str(body.get("kind") or "")
        if identifier and not re.fullmatch(r"[a-z0-9]{1,16}", identifier):
            raise ValueError("Unknown connection.")
        if kind not in KINDS:
            raise ValueError("Unknown kind of connection.")
        kept: dict[str, str] = {}
        with contextlib.suppress(KeyError):
            if self._one(identifier)["kind"] == kind:
                kept = self._secret(identifier)
        connection: dict[str, Any] = {"id": identifier or random.token_hex(6), "kind": kind}
        for name in FIELDS:
            value = body.get(name)
            if value not in (None, ""):
                connection[name] = str(value).strip()[:512]
        if "host" in connection and kind != "openconnect":
            connection["host"] = vpn_config.host_name(connection["host"])
        if "port" in connection:
            connection["port"] = vpn_config.port_number(connection["port"])
        if kind == "ssh":
            connection["host_key"] = str(body.get("host_key") or "")
        for name in SECRETS:
            value = body.get(name)
            if value is not None and value != "":
                if not isinstance(value, str) or len(value) > LIMIT:
                    raise ValueError("This file is too large to be a VPN configuration.")
                kept[name] = value
            elif value == "" and name in kept:
                del kept[name]
        found = ""
        if kind == "link" and kept.get("link"):
            found = vpn_config.link(kept["link"])[1]
        connection["name"] = (str(body.get("name") or "").strip() or found or kind)[:80]
        if kind == "tor" and not tor_path():
            raise ValueError("Tor is not installed here.")
        # Read once whatever the kind, so that a mistake is said now and not when it connects.
        vpn_config.piece(kind, connection, kept, state=str(self.folder), tor=tor_path())
        return connection, kept

    def _ssh_server(self, body: dict[str, Any]) -> dict[str, Any]:
        """An SSH server is known by its key: read at the first connection, the only one accepted
        afterwards. The engine alone would give the password to whoever answers."""
        if body.get("kind") != "ssh":
            return body
        host = vpn_config.host_name(str(body.get("host") or ""))
        port = vpn_config.port_number(body.get("port"), 22)
        with self.lock, contextlib.suppress(KeyError):
            known = self._one(str(body.get("id") or ""))
            if (known.get("host"), known.get("port", 22)) == (host, port) and known.get("host_key"):
                return {**body, "host_key": known["host_key"]}
        import asyncio

        import asyncssh

        async def ask() -> Any:
            return await asyncio.wait_for(
                asyncssh.get_server_host_key(host, port, config=None), timeout=15
            )

        try:
            key = asyncio.run(ask())
        except (OSError, asyncssh.Error, TimeoutError):
            key = None
        if key is None:
            raise ValueError("This SSH server does not answer. Check its address and port.")
        return {**body, "host_key": key.export_public_key().decode().strip()}

    def save(self, body: dict[str, Any]) -> dict[str, Any]:
        body = self._ssh_server(body)
        with self.lock:
            connection, secret = self._read(body)
            identifier, rows = connection["id"], self.data["connections"]
            self.setup.secrets.update(
                {f"network:{identifier}:{name}": secret.get(name, "") for name in SECRETS}
            )
            known = [i for i, c in enumerate(rows) if c["id"] == identifier]
            if known:
                rows[known[0]] = connection
            else:
                rows.append(connection)
            self.tested.pop(identifier, None)
            self.setup.save()
            self.apply()
        return self.snapshot()

    def remove(self, identifier: str) -> dict[str, Any]:
        """What used it is blocked until another connection is chosen: its name stays there."""
        with self.lock:
            self._one(identifier)
            data = self.data
            data["connections"] = [c for c in data["connections"] if c["id"] != identifier]
            self.setup.secrets.update({f"network:{identifier}:{name}": "" for name in SECRETS})
            for kind in ("tailscale", "tor"):
                shutil.rmtree(self.folder / f"{kind}-{identifier}", ignore_errors=True)
            self.setup.save()
            self.apply()
        return self.snapshot()

    def choose(self, body: dict[str, Any]) -> dict[str, Any]:
        with self.lock:
            data = self.data
            known = {"": "", **{c["id"]: c["kind"] for c in data["connections"]}}
            whole = str(body.get("all") or "")
            asked = body.get("by") or {}
            asked = {"torrents": asked.get("trackers"), **asked}
            by = {name: str(asked.get(name) or "") for name in net.SERVICES}
            if known.get(whole) == "tor":
                raise ValueError(
                    "Tor is for searches and details only. Choose it service by service."
                )
            for value in by.values() if whole == "by" else [whole]:
                if value not in known:
                    raise ValueError("This connection no longer exists. Choose another one.")
            unfit = whole == "by" and known[by["torrents"]] in ("tor", "http", "https")
            if unfit and any(p.client == "builtin" for p in self.setup.settings.client_profiles):
                raise ValueError("Torrents need a VPN or a SOCKS proxy. Choose another connection.")
            data["all"], data["by"] = whole, by
            data["block"] = body.get("block") is not False
            data["dns"] = body.get("dns") is not False
            if body.get("clients") is False:
                data.pop("clients", None)
            self.setup.save()
            self.apply()
        return self.snapshot()

    def test(self, body: dict[str, Any]) -> dict[str, Any]:
        """The address c411 sees through a connection, saved or being typed."""
        identifier = str(body.get("id") or "")
        if set(body) == {"id"}:
            connection, secret = self._one(identifier), self._secret(identifier)
        else:
            connection, secret = self._read(self._ssh_server(body))
        with self._opened(connection, secret) as way:
            try:
                address, country = net.seen(way[0])
            except Exception:
                raise ValueError(way[1]()) from None
        found = {"address": address, "country": country}
        if set(body) == {"id"}:
            with self.lock:
                self.tested[identifier] = found
                if self.states.get(identifier) not in (None, "on"):
                    self.states[identifier] = "on"
                    self.reasons.pop(identifier, None)
                    self._routes()
        return {"id": connection["id"], **found}

    @contextlib.contextmanager
    def _opened(
        self, connection: dict[str, Any], secret: dict[str, str]
    ) -> Iterator[tuple[str, Any]]:
        """A connection for the time of a test; the one in use when it is the same."""
        identifier, kind = connection["id"], connection["kind"]
        if kind in NATIVE:
            refused = "This proxy does not answer. Check its address, username and password."
            yield self._native(connection, secret), lambda: refused
            return
        with self.lock:
            engine = self.engine
            same = engine is not None and engine.running and identifier in engine.ports
            if same:
                stored = [c for c in self.data["connections"] if c["id"] == identifier]
                same = stored == [connection] and self._secret(identifier) == secret
        if same and engine is not None:
            yield engine.door(identifier), engine.reason
            return
        engine = Engine(
            [(identifier, kind, connection, secret)], self.folder, names=self.data["dns"]
        )
        try:
            self._wait(engine, identifier)
            yield engine.door(identifier), engine.reason
        finally:
            engine.stop()

    @staticmethod
    def _wait(engine: Engine, identifier: str) -> bool:
        start = time.monotonic()
        while time.monotonic() < start + PATIENCE and engine.running:
            if carries(engine.door(identifier)):
                return True
            if time.monotonic() > start + 3 and engine.reason() != SILENT:
                return False  # a plain refusal: no point in waiting for the rest
            time.sleep(0.5)
        return False

    # Putting it to work ---------------------------------------------------------------------

    def _native(self, connection: dict[str, Any], secret: dict[str, str]) -> str:
        scheme = NATIVE[connection["kind"]]
        if scheme == "socks5" and self.data["dns"]:
            scheme = "socks5h"
        host = connection.get("host", "")
        default = {"socks5": 1080, "http": 8080, "https": 443}[connection["kind"]]
        address = (
            f"{scheme}://{f'[{host}]' if ':' in host else host}:{connection.get('port') or default}"
        )
        return (
            net.proxy_url(address, connection.get("username", ""), secret.get("password", ""))
            or net.BLOCKED
        )

    def _engine_wants(self) -> list[tuple[str, str, dict[str, Any], dict[str, str]]]:
        return [
            (c["id"], c["kind"], dict(c), self._secret(c["id"]))
            for c in (self._one(i) for i in self._used())
            if c["kind"] in ENGINE
        ]

    def _routes(self) -> None:
        """Tells `net` the way of each service, as things stand."""
        ways: dict[str, str | None] = {"": None}
        for c in self.data["connections"]:
            identifier = c["id"]
            try:
                if c["kind"] in NATIVE:
                    ways[identifier] = self._native(c, self._secret(identifier))
                elif self.engine and self.engine.running and identifier in self.engine.ports:
                    ways[identifier] = self.engine.door(identifier)
            except ValueError:
                pass
            if self.states.get(identifier) == "down":  # fails at once instead of waiting
                ways[identifier] = net.BLOCKED if self.data["block"] else None

        known = {"", *(c["id"] for c in self.data["connections"])}

        def way(identifier: str) -> str | None:
            if identifier not in known:
                return net.BLOCKED  # removed: only another choice opens it again
            return ways.get(identifier, net.BLOCKED if self.data["block"] else None)

        clients, local = self._clients()
        ways_of = {name: way(value) for name, value in self._chosen().items()}
        # Such a proxy carries no UDP: part of a torrent's traffic would go around it.
        if (ways_of["torrents"] or "").startswith("http"):
            ways_of["torrents"] = net.BLOCKED
        net.configure_services(ways_of, way(clients), local)
        if self.on_routes is not None:
            self.on_routes()

    def apply(self) -> None:
        """Puts the settings to work. Anything whose connection is not open yet is blocked from
        here on; the engine starts in the background."""
        with self.lock:
            wants = self._engine_wants()
            mark = hashlib.sha256(
                json.dumps([wants, self.data["dns"]], sort_keys=True).encode()
            ).hexdigest()
            if self.engine and (not wants or mark != self.mark):
                self.engine.stop()
                self.engine = None
            self.mark, self.tries = mark, 0
            used = self._used()
            self.states = {i: self.states.get(i, "connecting") for i in used}
            self.reasons = {}
            for identifier, *_ in wants:
                if self.engine is None:
                    self.states[identifier] = "connecting"
            self._routes()
            if used and self.thread is None and not self.closing.is_set():
                self.thread = threading.Thread(target=self._watch, daemon=True, name="network")
                self.thread.start()
            self.wake.set()

    def _watch(self) -> None:
        while not self.closing.is_set():
            self.wake.clear()
            try:
                self._look()
            except Exception:  # noqa: BLE001 - the text could name a server
                logger.warning("The network connections could not be checked.")
            waiting = any(state != "on" for state in list(self.states.values()))
            self.wake.wait(min(WATCH, 2.0 + 2.0 * self.tries) if waiting else WATCH)

    def _look(self) -> None:
        with self.lock:
            if self.closing.is_set():
                return
            wants = self._engine_wants()
            if wants and not (self.engine and self.engine.running):
                if self.engine:
                    self.engine.stop()  # what it left behind
                self.tries += 1
                try:
                    self.engine = Engine(
                        wants, self.folder, names=self.data["dns"], doors=self.last
                    )
                    self.last = self.engine
                except (ValueError, OSError) as error:
                    self.engine = None
                    said = (
                        str(error)
                        if isinstance(error, ValueError)
                        else "The VPN engine did not start."
                    )
                    for identifier, *_ in wants:
                        self.states[identifier], self.reasons[identifier] = "down", said
                self._routes()
            used, engine = self._used(), self.engine
            ways = {}
            for identifier in used:
                c = self._one(identifier)
                if c["kind"] in NATIVE:
                    ways[identifier] = self._native(c, self._secret(identifier))
                elif engine and identifier in engine.ports:
                    ways[identifier] = engine.door(identifier)
        for identifier, way in ways.items():
            on = carries(way)
            with self.lock:
                if self.engine is not engine or identifier not in self.states:
                    return  # the settings changed meanwhile: the next look is already due
                if on:
                    self.states[identifier], self.tries = "on", 0
                    self.reasons.pop(identifier, None)
                elif self.states[identifier] == "on" or self.tries >= 5:
                    self.states[identifier] = "down"
                    native = self._one(identifier)["kind"] in NATIVE
                    self.reasons[identifier] = (
                        "This proxy does not answer."
                        if native or engine is None
                        else engine.reason()
                    )
                if not on:
                    self.tries += 1
                self._routes()

    def close(self) -> None:
        self.closing.set()
        self.wake.set()
        with self.lock:
            if self.engine:
                self.engine.stop()
