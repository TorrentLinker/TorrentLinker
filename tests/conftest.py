"""Tests never touch the user's real keyring, except the opt-in live tests."""

import errno
import gc
import ipaddress
import os
import socket
from pathlib import Path

# Test windows and their dialogs never show on the user's screen, as in CI.
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
# The app follows the system language ("auto"): tests read English, as in CI, whatever the
# developer's own locale. A test of another language sets it explicitly, LC_ALL included for a
# child process, which this then leaves alone.
if not os.environ.get("LC_ALL"):
    os.environ["LC_ALL"] = "C.UTF-8"

import keyring
import pytest
from keyring.backend import KeyringBackend

from tests import docker_networks


class MemoryKeyring(KeyringBackend):
    priority = 1  # type: ignore[assignment]

    def __init__(self) -> None:
        super().__init__()
        self.secrets: dict[tuple[str, str], str] = {}

    def get_password(self, service: str, username: str) -> str | None:
        return self.secrets.get((service, username))

    def set_password(self, service: str, username: str, password: str) -> None:
        self.secrets[(service, username)] = password

    def delete_password(self, service: str, username: str) -> None:
        self.secrets.pop((service, username), None)


@pytest.fixture
def roomy_test_disk(tmp_path, monkeypatch):
    """Give planning and placement fixtures a known capacity above the default reserve."""
    total, free = 128 * 1024**3, 96 * 1024**3

    def in_fixture(path):
        return isinstance(path, (str, os.PathLike)) and Path(path).is_relative_to(tmp_path)

    if os.name == "nt":
        import nt

        actual_usage = nt._getdiskusage

        def disk_usage(path):
            return (total, free) if in_fixture(path) else actual_usage(path)

        monkeypatch.setattr(nt, "_getdiskusage", disk_usage)
    else:
        actual_stat = os.statvfs

        def statvfs(path):
            stat = actual_stat(path)
            if not in_fixture(path):
                return stat
            values = list(stat)
            # f_blocks, f_bfree and f_bavail use units of f_frsize.
            values[2:5] = [total // stat.f_frsize, free // stat.f_frsize, free // stat.f_frsize]
            return os.statvfs_result(values)

        monkeypatch.setattr(os, "statvfs", statvfs)


@pytest.fixture(autouse=True)
def memory_keyring():  # type: ignore[no-untyped-def]
    if os.environ.get("TL_LIVE"):
        yield None
        return
    previous = keyring.get_keyring()
    keyring.set_keyring(MemoryKeyring())
    yield
    keyring.set_keyring(previous)


@pytest.fixture(autouse=True)
def collect_garbage_on_the_gui_thread(request):  # type: ignore[no-untyped-def]
    """Free each test's leftover windows here, on the GUI thread.

    A window caught in a reference cycle is otherwise freed whenever the garbage
    collector next runs, possibly on a later test's worker thread, and destroying Qt
    widgets off the GUI thread crashes Python.
    """
    yield
    if "qtbot" in request.fixturenames:
        gc.collect()


# The app's default client addresses are the user's own clients on this machine: a test
# must never log in to them (a wrong password gets localhost banned by qBittorrent).
USER_CLIENTS = {
    f"{scheme}://{host}:{port}"
    for scheme in ("http", "https")
    for host in ("localhost", "127.0.0.1")
    for port in (8080, 8081, 8112, 9091)
} | {
    f"{scheme}://{host}{port}"
    for scheme, port in (("http", "/RPC2"), ("https", "/RPC2"), ("scgi", ":5000"))
    for host in ("localhost", "127.0.0.1")
}
NOWHERE = "http://127.0.0.1:9"  # discard port: refused at once


@pytest.fixture(autouse=True)
def snapshots_are_taken_before_the_ask_returns(monkeypatch):  # type: ignore[no-untyped-def]
    """A Request's snapshot is taken on a thread in the app; tests read it at once."""
    from torrentlinker.request_snapshots import RequestSnapshots

    monkeypatch.setattr(RequestSnapshots, "background", False)


@pytest.fixture(autouse=True)
def never_start_with_the_users_computer(monkeypatch, tmp_path_factory):  # type: ignore[no-untyped-def]
    """A test that saves the built-in client's card would change what the user's session starts."""
    from torrentlinker import autostart

    folder: list[Path] = []

    def file() -> Path:
        if not folder:
            folder.append(tmp_path_factory.mktemp("autostart"))
        return folder[0] / "torrentlinker.desktop"

    monkeypatch.setattr(autostart, "_file", file)


@pytest.fixture(autouse=True)
def never_take_the_running_apps_assistant_port(monkeypatch):  # type: ignore[no-untyped-def]
    """The desktop Assistant listens on 8790. A test server there kept the user's own
    running TorrentLinker from opening its Assistant and Media center, so a test gets a
    free port unless it names one."""
    from torrentlinker.agent.desktop import DesktopServer

    original = DesktopServer.__init__

    def guarded(self, *args, port: int = 0, **kwargs):  # type: ignore[no-untyped-def]
        original(self, *args, port=port, **kwargs)

    monkeypatch.setattr(DesktopServer, "__init__", guarded)


@pytest.fixture(autouse=True)
def never_reach_the_users_own_clients(monkeypatch):  # type: ignore[no-untyped-def]
    from torrentlinker.deluge import DelugeApi
    from torrentlinker.qbit import QbitApi
    from torrentlinker.rtorrent import RtorrentApi
    from torrentlinker.transmission import TransmissionApi
    from torrentlinker.usenet import NzbgetApi, SabnzbdApi
    from torrentlinker.utorrent import UtorrentApi

    for cls in (
        QbitApi,
        DelugeApi,
        TransmissionApi,
        UtorrentApi,
        RtorrentApi,
        SabnzbdApi,
        NzbgetApi,
    ):
        original = cls.__init__

        def guarded(self, host, *args, __original=original, **kwargs):  # type: ignore[no-untyped-def]
            address = host.strip().rstrip("/").removesuffix("/gui")
            if address in USER_CLIENTS:
                host = NOWHERE
            __original(self, host, *args, **kwargs)

        monkeypatch.setattr(cls, "__init__", guarded)


@pytest.fixture(autouse=True)
def only_this_machine_is_reached(monkeypatch):  # type: ignore[no-untyped-def]
    """No test reaches a tracker, TMDb or any other site: an app started whole in a browser test
    otherwise asks c411 on its own, with a made-up key. Refused at once, as when offline."""
    if os.environ.get("TL_LIVE"):
        return
    connect, connect_ex, lookup = (
        socket.socket.connect,
        socket.socket.connect_ex,
        socket.getaddrinfo,
    )

    def local(host) -> bool:  # type: ignore[no-untyped-def]
        name = host.decode() if isinstance(host, bytes) else host
        if name in (None, "", "localhost") or name.endswith(".localhost"):
            return True
        try:
            address = ipaddress.ip_address(name.partition("%")[0])
        except ValueError:
            return False
        return address.is_loopback or address.is_unspecified or docker_networks.holds(address)

    def allowed(sock, address) -> bool:  # type: ignore[no-untyped-def]
        return sock.family not in (socket.AF_INET, socket.AF_INET6) or local(address[0])

    def guarded_connect(self, address):  # type: ignore[no-untyped-def]
        if not allowed(self, address):
            raise ConnectionRefusedError(errno.ECONNREFUSED, "Tests reach this machine only")
        return connect(self, address)

    def guarded_connect_ex(self, address):  # type: ignore[no-untyped-def]
        return connect_ex(self, address) if allowed(self, address) else errno.ECONNREFUSED

    def guarded_lookup(host, *args, **kwargs):  # type: ignore[no-untyped-def]
        try:
            numeric = host is not None and bool(ipaddress.ip_address(host))
        except ValueError:
            numeric = False
        if not numeric and not local(host):
            raise socket.gaierror(socket.EAI_NONAME, "Tests reach this machine only")
        return lookup(host, *args, **kwargs)

    monkeypatch.setattr(socket.socket, "connect", guarded_connect)
    monkeypatch.setattr(socket.socket, "connect_ex", guarded_connect_ex)
    monkeypatch.setattr(socket, "getaddrinfo", guarded_lookup)


@pytest.fixture(autouse=True)
def forget_refused_logins():  # type: ignore[no-untyped-def]
    """A refused login is remembered for the process; no test inherits another's."""
    from torrentlinker import login_guard

    login_guard._REFUSED.clear()
    yield


@pytest.fixture(autouse=True)
def no_bundled_catalogue(monkeypatch, tmp_path_factory):  # type: ignore[no-untyped-def]
    """A Catalogue bundled into a local checkout would be imported by every sync."""
    from torrentlinker import bundled_catalogue

    monkeypatch.setattr(bundled_catalogue, "BUNDLE", tmp_path_factory.getbasetemp() / "none")


@pytest.fixture(autouse=True)
def dialogs_answer_at_once(monkeypatch):  # type: ignore[no-untyped-def]
    """A message box a test did not expect returns at once, as if dismissed, rather than
    waiting offscreen for a click that never comes. Tests that answer one patch it."""
    from PySide6.QtWidgets import QMessageBox

    def dismissed(*args, **kwargs):  # type: ignore[no-untyped-def]
        return QMessageBox.StandardButton.NoButton

    for name in ("information", "warning", "critical", "question"):
        monkeypatch.setattr(QMessageBox, name, dismissed)


@pytest.fixture(autouse=True)
def no_proxy_left_over():  # type: ignore[no-untyped-def]
    """The proxy is app-wide: one test's never leaks into the next."""
    from torrentlinker import net

    yield
    net.configure(None)


@pytest.fixture(autouse=True)
def _checks_start_at_once(monkeypatch):
    """Fake clients check a torrent before anyone looks: no 20 s wait for a start."""
    from torrentlinker import storage_moves

    monkeypatch.setattr(storage_moves, "CHECK_STARTS_WITHIN", 0.3)
    from torrentlinker import file_tasks

    monkeypatch.setattr(file_tasks, "RENAME_WITHIN", 3.0)
