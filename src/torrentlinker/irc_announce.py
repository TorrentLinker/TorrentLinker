"""Grab releases from IRC announces (#291).

A tracker announces each new upload in an IRC channel. Per Indexer and opt-in, TorrentLinker joins
that channel with the tracker's own rules (server, channel, nick, an invite or key command, the
bots it listens to), reads each announce with a per-tracker regex and hands the title to the
follows and the RSS rules of that Indexer, which look at once instead of at the next poll. The
announce is never a release: the follow or rule finds the release through the Indexer, verifies
it, and queues or proposes it under the same review and limits. Nothing here talks to an Indexer
that has IRC off, and nothing downloads on its own.

The client is a few dozen lines over a socket: no dependency. Its secrets (the invite key and
the server or NickServ password) live in `setup.secrets` under `irc-key-<id>` and
`irc-password-<id>`; the invite command carries `{nick}`, `{key}`, `{password}` and `{channel}`.
"""

from __future__ import annotations

import re
import socket
import ssl
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

from torrentlinker import net

if TYPE_CHECKING:
    from torrentlinker.feed_control import FeedControl

# A tracker's announce rarely changes shape inside one tracker, but differs between trackers; this
# default reads the common "New Torrent: <name> :: ... :: <url>" family: the name is what follows
# an optional "New Torrent:" up to the first separator, a link, a size and a category are looked
# for anywhere in the line. A tracker whose lines differ gets its own pattern.
DEFAULT_PATTERN = (
    r"^\W*(?:(?:New\s+(?:Torrent|Upload|Release)s?|NEW)\s*[:\-»]*\s*)?"
    r"(?P<title>[^\s:|»\[\]<>][^|»\[\]<>]*?[^\s:|»\[\]<>])"
    r"\s*(?:::|\||»|\[|<|https?://|\s-\s|$)"
)
SIZE = re.compile(r"(?P<n>\d+(?:[.,]\d+)?)\s*(?P<u>[KMGT]i?B)\b", re.IGNORECASE)
LINK = re.compile(r"https?://[^\s<>\]|»]+")
CATEGORY = re.compile(
    r"Cat(?:egory|égorie)?\s*[:=]\s*(?P<c>[^:|»\[\]<>]+?)\s*(?:::|\||»|\[|$)", re.I
)
CONTROL = re.compile(r"\x03(?:\d{1,2}(?:,\d{1,2})?)?|[\x02\x0f\x1d\x1f\x16]")
MAX_NAME = 300
RETRY_LISTING_AFTER = (30, 90, 300)
MAX_PENDING_PER_INDEXER = 64


class IrcSettings(BaseModel):
    """One Indexer's IRC announce channel. `announcers` are the bots whose lines are read (none
    named: anyone in the channel)."""

    enabled: bool = False
    server: str = Field(default="", max_length=253)
    port: int = Field(default=6697, ge=1, le=65535)
    tls: bool = True
    nick: str = Field(default="", max_length=30)
    channel: str = Field(default="", max_length=100)
    announcers: list[str] = Field(default_factory=list, max_length=20)
    invite_command: str = Field(default="", max_length=1000)
    pattern: str = Field(default="", max_length=1000)

    @field_validator("server")
    @classmethod
    def _server(cls, value: str) -> str:
        value = value.strip()
        if value and not re.fullmatch(r"[A-Za-z0-9.\-:\[\]]+", value):
            raise ValueError("Enter the IRC server's host name.")
        return value

    @field_validator("nick")
    @classmethod
    def _nick(cls, value: str) -> str:
        value = value.strip()
        if value and not re.fullmatch(r"[A-Za-z\[\]\\`_^{|}][A-Za-z0-9\[\]\\`_^{|}\-]*", value):
            raise ValueError("This IRC nick is not valid.")
        return value

    @field_validator("channel")
    @classmethod
    def _channel(cls, value: str) -> str:
        value = value.strip()
        if value and value[0] not in "#&":
            value = "#" + value
        if value and not re.fullmatch(r"[#&][^\s,\x07]+", value):
            raise ValueError("This IRC channel is not valid.")
        return value

    @field_validator("announcers")
    @classmethod
    def _announcers(cls, value: list[str]) -> list[str]:
        return [v.strip() for v in value if v.strip()]

    @field_validator("pattern")
    @classmethod
    def _pattern(cls, value: str) -> str:
        value = value.strip()
        if value:
            try:
                compiled = re.compile(value)
            except re.error as error:
                raise ValueError(f"This announce pattern is not a valid regex: {error}") from None
            if "title" not in compiled.groupindex:
                raise ValueError("The announce pattern needs a (?P<title>...) group.")
        return value

    def complete(self) -> bool:
        return bool(self.server and self.nick and self.channel)


class IrcEntry(BaseModel):
    """What the settings dialog sends: any of the settings, and the secrets when they change."""

    model_config = ConfigDict(extra="forbid")
    enabled: bool | None = None
    server: str | None = None
    port: int | None = None
    tls: bool | None = None
    nick: str | None = None
    channel: str | None = None
    announcers: list[str] | None = None
    invite_command: str | None = None
    pattern: str | None = None
    key: str | None = Field(default=None, max_length=4096)
    password: str | None = Field(default=None, max_length=4096)


@dataclass(frozen=True)
class Announce:
    """What a tracker announced: its name for the release, and whatever else the line said."""

    title: str
    url: str = ""
    size: int = 0
    category: str = ""
    raw: str = ""

    def matches(self, release: str) -> bool:
        """Compare complete release names across IRC and the Indexer's separator choices."""
        return re.findall(r"[^\W_]+", self.title.casefold()) == re.findall(
            r"[^\W_]+", release.casefold()
        )


def clean(text: str) -> str:
    return CONTROL.sub("", text).strip()


def parse_announce(text: str, pattern: str = "") -> Announce | None:
    """Read one channel line: None when it is not an announce this pattern understands."""
    line = clean(text)
    if not line:
        return None
    found = re.search(pattern or DEFAULT_PATTERN, line)
    if found is None:
        return None
    groups = found.groupdict()
    title = (groups.get("title") or "").strip()
    if not title or len(title) > MAX_NAME:
        return None
    url = groups.get("url") or ""
    if not url and (link := LINK.search(line)):
        url = link.group(0)
    size_text = groups.get("size") or ""
    size = 0
    if m := SIZE.search(size_text or line):
        unit = m.group("u").upper().replace("I", "")
        size = int(float(m.group("n").replace(",", ".")) * 1024 ** "KMGT".index(unit[0]) * 1024)
    category = (groups.get("category") or "").strip()
    if not category and (m := CATEGORY.search(line)):
        category = m.group("c").strip()
    return Announce(title, url, size, category, line)


def _substitute(command: str, values: dict[str, str]) -> str:
    for name, value in values.items():
        command = command.replace("{" + name + "}", value.replace("\r", "").replace("\n", ""))
    return command


def raw_lines(command: str, values: dict[str, str]) -> list[str]:
    """The IRC lines an invite command stands for, one per line: raw IRC, or `/msg bot text`."""
    lines = []
    for line in command.splitlines():
        line = _substitute(line.strip(), values)
        if not line:
            continue
        if line.startswith("/"):
            verb, _, rest = line[1:].partition(" ")
            if verb.lower() in ("msg", "query", "notice"):
                target, _, text = rest.strip().partition(" ")
                kind = "NOTICE" if verb.lower() == "notice" else "PRIVMSG"
                line = f"{kind} {target} :{text.strip()}"
            else:
                line = f"{verb.upper()} {rest}".strip()
        lines.append(line)
    return lines


class IrcSession:
    """One connection to one channel, run in the caller's thread until it is closed, lost or
    stopped. It answers PING, registers, runs the invite command, joins, and gives each channel
    line from an allowed bot to `on_line`."""

    def __init__(
        self,
        cfg: IrcSettings,
        key: str,
        password: str,
        on_line: Callable[[str, str], None],
        stop: threading.Event,
        on_state: Callable[[str], None] = lambda state: None,
        *,
        silence: float = 300.0,
    ) -> None:
        self.cfg, self.key, self.password = cfg, key, password
        self.on_line, self.stop, self.on_state = on_line, stop, on_state
        self.silence = silence
        self.nick = cfg.nick
        self.sock: socket.socket | None = None
        self.buffer = b""

    def _open(self) -> socket.socket:
        sock = net.connect("notify", self.cfg.server, self.cfg.port, 15)
        if self.cfg.tls:
            sock = ssl.create_default_context().wrap_socket(sock, server_hostname=self.cfg.server)
        sock.settimeout(0.5)
        return sock

    def send(self, line: str) -> None:
        assert self.sock is not None
        self.sock.sendall(line.replace("\r", "").replace("\n", "")[:480].encode() + b"\r\n")

    def _read(self) -> list[str]:
        assert self.sock is not None
        try:
            data = self.sock.recv(4096)
        except (TimeoutError, ssl.SSLWantReadError):
            return []
        if not data:
            raise ConnectionError("The IRC server closed the connection.")
        self.buffer += data
        *lines, self.buffer = self.buffer.split(b"\n")
        return [line.rstrip(b"\r").decode("utf-8", "replace") for line in lines]

    def run(self) -> None:
        self.sock = self._open()
        try:
            self.send(f"NICK {self.nick}")
            self.send(f"USER {self.nick} 0 * :{self.nick}")
            heard = pinged = time.monotonic()
            while not self.stop.is_set():
                lines = self._read()
                now = time.monotonic()
                if lines:
                    heard = pinged = now
                elif now - heard > self.silence:
                    raise ConnectionError("The IRC server stopped answering.")
                elif now - pinged > self.silence / 2:
                    self.send("PING :keepalive")
                    pinged = now
                for line in lines:
                    self._handle(line)
        finally:
            try:
                self.sock.close()
            except OSError:
                pass

    def _handle(self, line: str) -> None:
        sender = ""
        if line.startswith(":"):
            sender, _, line = line[1:].partition(" ")
        command, _, rest = line.partition(" ")
        command = command.upper()
        if command == "PING":
            self.send("PONG " + rest)
        elif command == "001":
            self.on_state("registered")
            self._enter()
        elif command == "433":  # nick in use
            self.nick += "_"
            self.send(f"NICK {self.nick}")
        elif command == "JOIN" and sender.split("!", 1)[0].casefold() == self.nick.casefold():
            self.on_state("joined")
        elif command == "INVITE" and rest.split(" ", 1)[-1].lstrip(":").casefold() == (
            self.cfg.channel.casefold()
        ):
            self._join()
        elif command == "ERROR":
            raise ConnectionError(clean(rest.lstrip(":")) or "The IRC server refused us.")
        elif command == "PRIVMSG":
            target, _, text = rest.partition(" :")
            if target.casefold() != self.cfg.channel.casefold():
                return
            nick = sender.split("!", 1)[0]
            if self.cfg.announcers and nick.casefold() not in {
                a.casefold() for a in self.cfg.announcers
            }:
                return
            self.on_line(nick, text)

    def _values(self) -> dict[str, str]:
        return {
            "nick": self.nick, "key": self.key, "password": self.password,
            "channel": self.cfg.channel,
        }  # fmt: skip

    def _enter(self) -> None:
        for line in raw_lines(self.cfg.invite_command, self._values()):
            self.send(line)
        self._join()

    def _join(self) -> None:
        # With no `{key}` in the invite command, the key is the channel's own.
        keyed = self.key and "{key}" not in self.cfg.invite_command
        self.send(f"JOIN {self.cfg.channel}" + (f" {self.key}" if keyed else ""))


@dataclass
class IrcStatus:
    """What the Owner sees of one Indexer's listener (reported, never hidden)."""

    state: str = "off"  # off | connecting | connected | joined | disconnected
    error: str = ""
    since: float = 0.0
    retry_in: float = 0.0
    reconnects: int = 0
    announces: int = 0
    matched: int = 0
    pending: dict[str, tuple[float, int]] = field(default_factory=dict)
    last_announce: dict[str, Any] = field(default_factory=dict)


@dataclass
class _Listener:
    cfg: IrcSettings
    secrets: tuple[str, str]
    stop: threading.Event
    thread: threading.Thread
    status: IrcStatus


class IrcAnnounces:
    """The listeners of every Indexer with IRC on: started and stopped by `sync`, which the
    monitor loop and the settings call, and ended by `close`."""

    def __init__(self, control: FeedControl) -> None:
        self.control = control
        self.lock = threading.RLock()
        self.listeners: dict[str, _Listener] = {}
        self.status_of: dict[str, IrcStatus] = {}
        self.backoff = (5.0, 300.0)  # first wait, longest wait
        self.stable = 60.0  # a connection this long forgets its failures
        self.silence = 300.0
        self.closed = False

    # -- Settings ----------------------------------------------------------------------------

    @property
    def setup(self):
        return self.control.service.setup

    def settings_of(self, identifier: str) -> IrcSettings:
        entry = next((i for i in self.setup.settings.indexers if i.id == identifier), None)
        if entry is None:
            raise ValueError("Unknown Indexer.")
        return IrcSettings.model_validate(entry.irc or {})

    def secrets_of(self, identifier: str) -> tuple[str, str]:
        secrets = self.setup.secrets
        return (
            str(secrets.get(f"irc-key-{identifier}") or ""),
            str(secrets.get(f"irc-password-{identifier}") or ""),
        )

    def view(self, identifier: str) -> dict[str, Any]:
        """The settings with no secret in them, and what the listener is doing."""
        cfg = self.settings_of(identifier)
        key, password = self.secrets_of(identifier)
        with self.lock:
            status = self.status_of.get(identifier) or IrcStatus()
            current = {
                "state": status.state if cfg.enabled else "off", "error": status.error,
                "since": status.since, "retry_in": status.retry_in,
                "reconnects": status.reconnects, "announces": status.announces,
                "matched": status.matched, "last_announce": status.last_announce,
            }  # fmt: skip
        return {
            "settings": {**cfg.model_dump(), "has_key": bool(key), "has_password": bool(password)},
            "status": current,
        }

    def views(self) -> dict[str, Any]:
        return {i.id: self.view(i.id) for i in self.setup.settings.indexers}

    def save(self, identifier: str, body: dict[str, Any]) -> dict[str, Any]:
        """Keep an Indexer's IRC settings (the secrets are written only when given) and start
        or stop its listener now."""
        current = self.settings_of(identifier)
        fields = {k: v for k, v in body.items() if k in IrcSettings.model_fields}
        cfg = IrcSettings.model_validate({**current.model_dump(), **fields})
        if cfg.enabled and not cfg.complete():
            raise ValueError("Enter the IRC server, your nick and the channel first.")
        values = {}
        if body.get("key") is not None:
            values[f"irc-key-{identifier}"] = str(body["key"])
        if body.get("password") is not None:
            values[f"irc-password-{identifier}"] = str(body["password"])
        if values:
            self.setup.secrets.update(values)
        with self.setup.lock:
            entry = next(i for i in self.setup.settings.indexers if i.id == identifier)
            entry.irc = cfg.model_dump()
            self.setup.save()
        self.sync()
        return self.view(identifier)

    # -- Listeners ---------------------------------------------------------------------------

    def sync(self) -> None:
        """Make the listeners match the settings: one per Indexer with IRC on and complete; a
        changed or dropped one is stopped first."""
        if self.closed:
            return
        wanted: dict[str, tuple[IrcSettings, tuple[str, str]]] = {}
        for entry in list(self.setup.settings.indexers):
            try:
                cfg = IrcSettings.model_validate(entry.irc or {})
            except ValueError:
                continue
            if entry.enabled and cfg.enabled and cfg.complete():
                wanted[entry.id] = (cfg, self.secrets_of(entry.id))
        with self.lock:
            for identifier in list(self.listeners):
                held = self.listeners[identifier]
                if identifier not in wanted or wanted[identifier] != (held.cfg, held.secrets):
                    self._end(identifier)
            for identifier, (cfg, secrets) in wanted.items():
                if identifier not in self.listeners:
                    self._begin(identifier, cfg, secrets)

    def _begin(self, identifier: str, cfg: IrcSettings, secrets: tuple[str, str]) -> None:
        status = IrcStatus(state="connecting", since=time.time())
        self.status_of[identifier] = status
        stop = threading.Event()
        thread = threading.Thread(
            target=self._listen,
            args=(identifier, cfg, secrets, stop, status),
            daemon=True,
            name=f"irc-{identifier}",
        )
        self.listeners[identifier] = _Listener(cfg, secrets, stop, thread, status)
        thread.start()

    def _end(self, identifier: str) -> None:
        held = self.listeners.pop(identifier, None)
        if held is None:
            return
        held.stop.set()
        held.status.state = "off"
        if held.thread is not threading.current_thread():
            held.thread.join(timeout=5)

    def close(self) -> None:
        with self.lock:
            self.closed = True
            for identifier in list(self.listeners):
                self._end(identifier)

    def _listen(
        self,
        identifier: str,
        cfg: IrcSettings,
        secrets: tuple[str, str],
        stop: threading.Event,
        status: IrcStatus,
    ) -> None:
        """Connect, listen, and when the connection goes, wait (doubling, up to the longest wait)
        and connect again. Every loss is reported in the status; none stops the listener."""
        wait = self.backoff[0]
        while not stop.is_set():
            status.state, status.since, status.retry_in = "connecting", time.time(), 0.0
            started = time.monotonic()
            session = IrcSession(
                cfg,
                secrets[0],
                secrets[1],
                lambda nick, text: self._line(identifier, cfg, nick, text, status),
                stop,
                lambda state: setattr(
                    status, "state", "connected" if state == "registered" else state
                ),
                silence=self.silence,
            )
            try:
                session.run()
                error = "The IRC connection ended."
            except Exception as failure:  # noqa: BLE001 - reported, then tried again
                error = type(failure).__name__ if not str(failure) else str(failure)
            if stop.is_set():
                return
            if time.monotonic() - started >= self.stable:
                wait = self.backoff[0]
            status.state = "disconnected"
            status.error = self.setup.secrets.redact(error)[:300]
            status.reconnects += 1
            status.retry_in = wait
            status.since = time.time()
            if stop.wait(wait):
                return
            wait = min(wait * 2, self.backoff[1])

    def _line(
        self, identifier: str, cfg: IrcSettings, nick: str, text: str, status: IrcStatus
    ) -> None:
        announce = parse_announce(text, cfg.pattern)
        if announce is None:
            return
        # The setting is read again: an Indexer whose IRC was just turned off grabs nothing.
        try:
            if not self.settings_of(identifier).enabled:
                return
        except ValueError:
            return
        status.announces += 1
        status.last_announce = {"title": announce.title, "at": time.time(), "from": nick}
        try:
            with self.control.work:
                if announce.title in status.pending:
                    return
                looked, listed = self.control.announced(identifier, announce)
                status.matched += looked
                if looked and not listed:
                    if len(status.pending) >= MAX_PENDING_PER_INDEXER:
                        status.pending.pop(next(iter(status.pending)))
                    due = self.control.follows.clock() + RETRY_LISTING_AFTER[0]
                    status.pending[announce.title] = (due, 0)
        except Exception:  # noqa: BLE001 - one bad announce never ends the listener
            pass

    def retry_pending(self) -> None:
        """Retry one due release per active listener, through its usual rules."""
        with self.control.work:
            now = self.control.follows.clock()
            for identifier, listener in list(self.listeners.items()):
                if listener.stop.is_set():
                    continue
                pending = listener.status.pending
                due = min(((at, name, n) for name, (at, n) in pending.items()), default=None)
                if due is None or due[0] > now:
                    continue
                _, name, attempt = due
                del pending[name]
                if attempt + 1 < len(RETRY_LISTING_AFTER):
                    pending[name] = (now + RETRY_LISTING_AFTER[attempt + 1], attempt + 1)
                try:
                    looked, listed = self.control.announced(identifier, Announce(name))
                except Exception:  # noqa: BLE001 - keep the next retry and poll other Indexers
                    continue
                if listed or not looked:
                    pending.pop(name, None)
