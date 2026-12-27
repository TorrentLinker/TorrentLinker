"""The app's own Torrent Client among the others: its options, its start and its way out (#59).

One per app. `Host` starts the engine with the app and starts it again if it stops, tells it when
the owner changes an option, and gives it the way out chosen for torrents in "Réseau et VPN",
followed as that way changes. Nothing it is told lets a torrent go around that way.
"""

from __future__ import annotations

import contextlib
import copy
import importlib.util
import logging
import platform
import socket
import sqlite3
import sys
import threading
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator

from torrentlinker import autostart, engine_options, net
from torrentlinker.builtin_client import BuiltinApi, EngineProcess, random_port
from torrentlinker.domain import TorrentClient
from torrentlinker.downloads import DownloadFolders
from torrentlinker.torrent_engine import LIST

if TYPE_CHECKING:
    from torrentlinker.web.setup import Setup

logger = logging.getLogger(__name__)
LOOK = 30.0  # seconds between two looks at the engine: torrents seed while nobody watches
FOLDERS = ("incomplete_path", "watched", "copy_torrents")
KEPT = "kept_folders"  # the folders by category, while everything goes to a single one
MOST = 1_000_000


def available() -> bool:
    # The macOS app carries a libtorrent made for macOS 15: an older one cannot open it.
    if sys.platform == "darwin" and int(platform.mac_ver()[0].split(".")[0] or 0) < 15:
        return False
    return importlib.util.find_spec("libtorrent") is not None


class Options(BaseModel):
    """The settings card, checked. Anything else in it is refused."""

    model_config = ConfigDict(extra="forbid")

    port: int = Field(ge=1024, le=65535)
    on_close: Literal["ask", "stay", "quit"] = "ask"  # the desktop's window
    at_login: bool = False  # the desktop's; the system keeps it, not the settings
    default_folders: bool = True
    save_path: str = Field(default="", max_length=4096)
    start_stopped: bool = False
    incomplete: bool = False
    incomplete_path: str = Field(default="", max_length=4096)
    preallocate: bool = False
    recheck_done: bool = False
    merge_trackers: bool = True
    excluded_names: str = Field(default="", max_length=20_000)
    copy_torrents: str = Field(default="", max_length=4096)
    watched: str = Field(default="", max_length=4096)
    protocol: Literal["both", "tcp", "utp"] = "both"
    open_port: bool = True
    connections: int = Field(default=500, ge=0, le=MOST)
    connections_torrent: int = Field(default=100, ge=0, le=MOST)
    slots: int = Field(default=20, ge=0, le=MOST)
    slots_torrent: int = Field(default=4, ge=0, le=MOST)
    ip_filter: str = Field(default="", max_length=4096)
    banned: str = Field(default="", max_length=200_000)
    down: int = Field(default=0, ge=0, le=2_000_000)
    up: int = Field(default=0, ge=0, le=2_000_000)
    slow: bool = False
    slow_down: int = Field(default=10240, ge=0, le=2_000_000)
    slow_up: int = Field(default=2048, ge=0, le=2_000_000)
    slow_from: str = Field(default="08:00", pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    slow_to: str = Field(default="20:00", pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    slow_days: Literal["all", "week", "weekend", "0", "1", "2", "3", "4", "5", "6"] = "all"
    limit_utp: bool = True
    limit_overhead: bool = False
    limit_lan: bool = False
    queue: bool = False
    active_down: int = Field(default=3, ge=0, le=MOST)
    active_up: int = Field(default=10, ge=0, le=MOST)
    active_all: int = Field(default=15, ge=0, le=MOST)
    ignore_slow: bool = True
    checks: int = Field(default=1, ge=1, le=16)
    ratio_on: bool = False
    ratio: float = Field(default=2, gt=0, le=10_000)
    time_on: bool = False
    time: float = Field(default=14, gt=0, le=36_500)
    idle_on: bool = False
    idle: float = Field(default=7, gt=0, le=36_500)
    reached: Literal["any", "all"] = "any"
    then: Literal["stop", "remove", "trash", "super"] = "stop"
    dht: bool = False
    pex: bool = False
    lsd: bool = False
    encryption: Literal["allow", "require", "off"] = "allow"
    anonymous: bool = False
    extra_trackers: str = Field(default="", max_length=20_000)
    advanced: dict[str, Any] = Field(default_factory=dict)

    @field_validator("banned")
    @classmethod
    def readable_addresses(cls, value: str) -> str:
        for line in engine_options.lines(value):
            try:
                engine_options.address_range(line)
            except ValueError:
                raise ValueError(f"This is not an address: {line[:60]}") from None
        return value

    @field_validator("extra_trackers")
    @classmethod
    def tracker_addresses(cls, value: str) -> str:
        for line in engine_options.lines(value):
            if urlsplit(line).scheme not in ("http", "https", "udp"):
                raise ValueError(f"This is not a tracker's address: {line[:60]}")
        return value

    @field_validator("advanced")
    @classmethod
    def known_options(cls, value: dict[str, Any]) -> dict[str, Any]:
        """Only what differs from the default is kept, so that a better default still comes."""
        kept = {}
        for name, item in value.items():
            default = engine_options.ADVANCED.get(name)
            if default is None:
                raise ValueError(f"Unknown option: {name[:40]}")
            if name in engine_options.WORDS:
                right = item in engine_options.WORDS[name]
            elif isinstance(default, bool):
                right = isinstance(item, bool)
            elif isinstance(default, int):
                right = type(item) is int and 0 <= item <= 2_000_000
            else:
                right = isinstance(item, str) and len(item) <= 1000
            if not right:
                raise ValueError(f"Invalid value: {name}")
            if item != default:
                kept[name] = item
        return kept


def shown(options: dict[str, Any]) -> dict[str, Any]:
    """Every option for the settings card."""
    usual = {"default_folders": True, "save_path": "", "on_close": "ask", "at_login": False}
    found = engine_options.complete({**usual, **options})
    found.pop(KEPT, None)
    return found


def holder(settings: Any) -> Any:
    """The client profile of the built-in client, or None."""
    return next((p for p in settings.client_profiles if p.client is TorrentClient.BUILTIN), None)


def apply_to(setup: Setup, draft: Any, profile: Any, body: dict[str, Any] | None) -> None:
    """Check the card, and make it this client's options in `draft` (its selected client)."""
    if not available():
        raise ValueError("The built-in client is not included in this installation.")
    if any(p.client is TorrentClient.BUILTIN and p.id != profile.id for p in draft.client_profiles):
        raise ValueError("TorrentLinker's own client is already one of your clients.")
    old = dict(profile.builtin)
    value = Options.model_validate({"port": random_port(), **(body or {})})
    options = value.model_dump()
    at_login = options.pop("at_login")
    if value.incomplete and not value.incomplete_path.strip():
        raise ValueError("Choose the folder of unfinished downloads.")
    for name in (*FOLDERS, *(() if value.default_folders else ("save_path",))):
        if text := options[name].strip():
            setup.owner_chose(text)
            options[name] = str(setup.path_under_root(text))
        else:
            options[name] = ""
    if text := value.ip_filter.strip():
        options["ip_filter"] = str(setup.path_under_root(text, directory=False))
    draft.download_folders = copy.deepcopy(usual_folders(draft))
    if not value.default_folders:
        if not options["save_path"]:
            raise ValueError("Choose a download folder.")
        if old.get("default_folders", True):
            kept = draft.download_folders
            options[KEPT] = {
                "default": kept.default,
                "by_category": {str(k): v for k, v in kept.by_category.items()},
            }
        elif KEPT in old:
            options[KEPT] = old[KEPT]
        draft.download_folders = DownloadFolders({}, options["save_path"])
    elif not old.get("default_folders", True) and (kept_folders := old.get(KEPT)):
        by_category = {int(k): str(v) for k, v in kept_folders["by_category"].items()}
        draft.download_folders = DownloadFolders(by_category, str(kept_folders["default"]))
    host = (setup._root or setup).builtin
    if host is not None and host.tray is not None and at_login != autostart.on():
        autostart.choose(at_login)
    draft.builtin.options = options


def usual_folders(settings: Any) -> DownloadFolders:
    """This client's Download Folders, else the default client's: paths of the app itself, which
    are also this client's."""
    own = settings.download_folders
    if own.default or own.by_category or settings.client is TorrentClient.BUILTIN:
        return own
    return settings.profile(settings.default_client_id).download_folders


def folder_chosen(settings: Any, category: int | None, path: str) -> None:
    """A folder was set on the Download Folders page: the card says the same."""
    options = settings.builtin.options
    if settings.client is not TorrentClient.BUILTIN or options.get("default_folders", True):
        return
    if category is None:
        options["save_path"] = path
    else:
        options["default_folders"] = True
        options.pop(KEPT, None)


class Host:
    """The built-in client of one app. The engine starts with `start`, never before."""

    def __init__(self, setup: Setup, folder: Path, version: str) -> None:
        self.setup, self.version = setup, version
        self.engine = EngineProcess(folder, self.settings)
        self.api = BuiltinApi(self.engine, "")
        self.port = random_port()  # proposed until the card is saved
        self.on_shared: Callable[[str], None] | None = None
        self.on_damaged: Callable[[str, str], None] | None = None  # hash, name
        # The desktop's window says whether this system shows tray icons now; None on a server.
        self.tray: Callable[[], bool] | None = None
        self.engine.on_shared = self._shared
        self.engine.on_damaged = self._damaged
        self._told: dict[str, Any] | None = None
        self._wake, self._closing = threading.Event(), threading.Event()
        self._thread: threading.Thread | None = None

    def _profile(self) -> Any:
        root = self.setup._root or self.setup
        return holder(root.settings)

    def settings(self) -> dict[str, Any]:
        """What the engine is told, as things stand."""
        profile = self._profile()
        options = shown(copy.deepcopy(profile.builtin) if profile is not None else {})
        for name in ("on_close", "at_login"):  # the window's own
            options.pop(name)
        way = net.route("torrents") or ""
        if way and not way.startswith("socks5"):
            way = net.BLOCKED  # an HTTP proxy carries no UDP: part of it would go around
        if profile is not None:
            options["save_path"] = profile.download_folders.default
        return {
            **options,
            "port": int(options.get("port") or self.port),
            "version": self.version,
            "proxy": way,
        }

    # Its life ------------------------------------------------------------------------------

    def start(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self._watch, daemon=True, name="built-in client")
            self._thread.start()

    def changed(self) -> None:
        """An option, a folder, the client itself or the way out changed: look at once."""
        if self.tray is not None and self._profile() is None and autostart.on():
            with contextlib.suppress(ValueError):
                autostart.choose(False)  # it was for this client's torrents
        self._wake.set()

    def _watch(self) -> None:
        while not self._closing.is_set():
            self._wake.clear()
            try:
                self._look()
            except (ConnectionError, RuntimeError) as error:
                logger.warning("The built-in client: %s", error)
            except Exception:  # noqa: BLE001 - this thread keeps the torrents seeding
                logger.warning("The built-in client could not be looked after.", exc_info=True)
            self._wake.wait(LOOK)

    def _look(self) -> None:
        profile = self._profile()
        if profile is None or not profile.enabled or not available():
            self.engine.rest()
            self._told = None
            return
        wanted = self.settings()
        self.api.prefer(wanted["save_path"], bool(wanted["start_stopped"]))
        old, generation = self._told, self.engine.generation
        if old is not None and old["anonymous"] != wanted["anonymous"]:
            self.engine.rest()  # a torrent keeps for its life the name it was started with
        self.engine.ask("status")
        if old is not None and old != wanted and self.engine.generation == generation:
            self.engine.apply()
        self._told = wanted

    def close(self) -> None:
        self._closing.set()
        self._wake.set()
        self.engine.close()
        if self._thread is not None:
            self._thread.join(timeout=5)

    # What the settings page asks -----------------------------------------------------------

    def snapshot(self, settings: Any) -> dict[str, Any]:
        """For the card, also before this client exists: what it would start with."""
        mine = settings.client is TorrentClient.BUILTIN
        held = holder(settings)
        folders = usual_folders(settings)
        raw = settings.builtin.options if mine else {}
        options = shown(raw)
        if not options["default_folders"] and KEPT in raw:
            folders = DownloadFolders(raw[KEPT]["by_category"], raw[KEPT]["default"])
        options.setdefault("port", self.port)
        options["at_login"] = self.tray is not None and autostart.on()
        return {
            "desktop": {"tray": self.tray()} if self.tray is not None else None,
            "available": available(),
            "taken": held is not None and held.id != settings.active_client_id,
            "options": options,
            "advanced": engine_options.ADVANCED,
            "folders": {"default": folders.default, "by_category": folders.by_category},
            "way": self.way(),
        }

    def way(self) -> dict[str, str]:
        """The connection torrents take: its name, and whether it can carry them."""
        root = self.setup._root or self.setup
        if root.network is None:
            return {"name": "", "state": "on"}
        seen = root.network.snapshot()
        identifier = seen["by"]["torrents"]
        if not identifier:
            return {"name": "", "state": "on"}
        row = next((c for c in seen["connections"] if c["id"] == identifier), None)
        if row is None or row["kind"] in ("http", "https", "tor"):
            return {"name": row["name"] if row else "", "state": "unfit"}
        return {"name": row["name"], "state": row["state"]}

    # What the desktop's window and tray ask --------------------------------------------------

    def used(self) -> bool:
        """Whether it is one of the clients, and switched on."""
        profile = self._profile()
        return profile is not None and profile.enabled and available()

    def summary(self) -> dict[str, Any] | None:
        """The torrents in a few numbers, and their connection; None when it is not used."""
        return {**self.engine.ask("summary"), "way": self.way()} if self.used() else None

    def suspend(self, on: bool) -> None:
        self.engine.ask("suspend", on=on)

    def slow_down(self, on: bool) -> None:
        self.engine.ask("slow", on=on)

    def on_close(self) -> str:
        """What closing the window does: ask, stay or quit."""
        profile = self._profile()
        return str(profile.builtin.get("on_close", "ask")) if profile is not None else "quit"

    def keep_on_close(self, choice: str) -> None:
        root = self.setup._root or self.setup
        with root.lock:
            if (profile := self._profile()) is None:
                return
            profile.builtin["on_close"] = choice
            if root.settings.active_client_id == profile.id:
                root.settings.builtin.options["on_close"] = choice
            root.save()

    def held(self) -> int:
        """How many torrents it holds. Asks only when it is one of the clients."""
        if self._profile() is None:
            return 0
        try:
            return int(self.engine.ask("status")["torrents"])
        except (ConnectionError, RuntimeError):  # it cannot start: its list still counts
            path = self.engine.folder / LIST
            if not path.is_file():
                return 0
            try:
                with contextlib.closing(sqlite3.connect(path, timeout=5)) as db:
                    return int(db.execute("SELECT COUNT(*) FROM torrent").fetchone()[0])
            except sqlite3.Error:
                text = "The built-in client's list of torrents cannot be opened."
                raise ValueError(text) from None

    def test(self, options: dict[str, Any] | None) -> dict[str, str]:
        """Whether other members can come in. Only their own visits prove it: the app asks no
        outside service to knock at this port."""
        if not available():
            raise ValueError("The built-in client is not included in this installation.")
        port = int((options or {}).get("port") or self.port)
        if net.route("torrents"):
            return {"port": "behind"}
        if self._profile() is not None:
            now = self.engine.ask("status")
            if now["port"] == port and now["listening"]:
                return {"port": "reached" if now["reached"] else "open"}
        for kind in (socket.SOCK_STREAM, socket.SOCK_DGRAM):
            with socket.socket(socket.AF_INET, kind) as probe:
                try:
                    probe.bind(("0.0.0.0", port))
                except OSError:
                    return {"port": "busy"}
        return {"port": "free"}

    def _damaged(self, hash: str, name: str) -> None:
        if self.on_damaged is not None:
            self.on_damaged(hash, name)

    def _shared(self, hash: str) -> None:
        if self.on_shared is not None:
            try:
                self.on_shared(hash)
            except Exception as error:  # noqa: BLE001 - it stays stopped, asked again later
                logger.warning("A shared torrent was not sent to the Trash yet: %s", error)


def to_trash(host: Host, storage: Any, client_id: str, hash: str) -> None:
    """A torrent that has shared enough leaves, and its files go to the Trash. Refused, with the
    torrent left stopped, while another torrent uses one of them."""
    found = host.api.torrent(hash)
    if found is None:
        return
    files = [found.save_path / name for name in found.files]
    there = [path for path in files if path.exists()]
    root = found.content_path
    whole = root is not None and root != found.save_path and root.is_dir()
    if whole and root is not None and {p for p in root.rglob("*") if not p.is_dir()} == set(there):
        there = [root]  # nothing else in its folder: it goes as one
    retired = [(client_id, hash)]
    with storage.mutations:
        storage.refuse_used(*there, ignoring=retired)
        host.api.remove(hash)
        for path in there:
            storage.trash(path, "TorrentLinker", "Limite de partage atteinte", retired=retired)


_current: Host | None = None


def serve(host: Host | None) -> None:
    global _current
    _current = host


def current() -> Host:
    if _current is None:
        raise ConnectionError("The built-in client is not running.")
    return _current
