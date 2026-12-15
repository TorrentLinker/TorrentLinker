"""A download follows each client's own "add stopped" preference, on real clients (#328).
Opt-in, run locally before a release, never in CI: the release sandbox's qBittorrent 5.3.0 and
4.6, Transmission and Deluge (`scripts/release_sandbox.py`), reached by their addresses on the
internal network. Nothing here touches any other client.

    export TMPDIR=build/release-beta52/tmp
    python scripts/release_sandbox.py up qbittorrent qbittorrent46 deluge transmission
    export $(python scripts/release_sandbox.py env)
    TL_TEST_TREE=beta52 "$TL_RUN_SELECTED_DOCKER" \\
        add-stopped-live tests/test_add_stopped_live.py

With the TL_REL_* variables unset every test here is skipped. Every torrent added is removed
at the end (data kept) and each client's preference is put back.
"""

from __future__ import annotations

import os
import time
import uuid
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from tests.torrents import make_torrent
from torrentlinker.deluge import DelugeApi
from torrentlinker.plan import PlanCandidate
from torrentlinker.qbit import QbitApi
from torrentlinker.send import send_one
from torrentlinker.torrent_meta import read_torrent
from torrentlinker.transmission import TransmissionApi

HOSTS = {
    name: os.environ.get(f"TL_REL_{name.upper()}", "")
    for name in ("qbittorrent", "transmission", "deluge")
}
pytestmark = pytest.mark.skipif(
    not all(HOSTS.values()), reason="needs the release sandbox clients (TL_REL_*)"
)
QBIT_46 = os.environ.get("TL_REL_QBITTORRENT46", "")
DELUGE_PASSWORD = "deluge"  # the image's default, as scripts/deluge_sandbox.py logs in


class Live:
    """One client: its adapter and how to set its own preference."""

    def __init__(self, api: Any, set_preference: Callable[[bool], None]) -> None:
        self.api, self.set_preference = api, set_preference


def qbittorrent() -> Live:
    api = QbitApi(HOSTS["qbittorrent"], "", "")
    key = "add_stopped_enabled"  # qBittorrent 5.x
    return Live(api, lambda stopped: api._client.app_set_preferences({key: stopped}))


def qbittorrent46() -> Live:
    """qBittorrent 4.6, where the preference is still `start_paused_enabled` (#43)."""
    if not QBIT_46:
        pytest.skip("needs the release sandbox's qBittorrent 4.6 (TL_REL_QBITTORRENT46)")
    api = QbitApi(QBIT_46, "", "")
    assert api._client.app_version().startswith("v4.6")
    key = "start_paused_enabled"
    return Live(api, lambda stopped: api._client.app_set_preferences({key: stopped}))


def transmission() -> Live:
    api = TransmissionApi(HOSTS["transmission"].removeprefix("http://"))
    return Live(
        api, lambda stopped: api._call("session-set", **{"start-added-torrents": not stopped})
    )


def deluge() -> Live:
    api = DelugeApi(HOSTS["deluge"], DELUGE_PASSWORD)
    return Live(api, lambda stopped: api._call("core.set_config", {"add_paused": stopped}))


@pytest.fixture(params=[qbittorrent, qbittorrent46, transmission, deluge], ids=lambda f: f.__name__)
def client(request: pytest.FixtureRequest) -> Iterator[Live]:
    live: Live = request.param()
    before = {t.hash for t in live.api.torrents(with_files=False)}
    original = live.api.add_stopped_default()
    yield live
    live.set_preference(bool(original))
    for t in live.api.torrents(with_files=False):
        if t.hash not in before:
            live.api.remove(t.hash)


def is_stopped(state: str) -> bool:
    return state.startswith(("stopped", "paused"))


def send(live: Live, tmp_path: Path, name: str, stopped: bool | None = None) -> str:
    """Send one download the way the queue and the Plan do; return the client's state of it."""
    content = tmp_path / f"{name}-{uuid.uuid4().hex[:8]}.bin"
    content.write_bytes(os.urandom(4096))
    data = make_torrent(content)
    folder = Path("/downloads") / f"add-stopped-{uuid.uuid4().hex[:8]}"
    candidate = PlanCandidate(read_torrent(data).infohash, name, 4096, 1, 2000, folder)
    h = send_one(live.api, candidate, data, stopped=stopped)
    deadline = time.monotonic() + 15  # the client loads a new torrent before it has a state
    while True:
        torrent = live.api.torrent(h, with_files=False)
        assert torrent is not None
        if torrent.state != "checkingResumeData" or time.monotonic() > deadline:
            return str(torrent.state)
        time.sleep(0.2)


def test_a_download_arrives_stopped_when_the_client_adds_stopped(client, tmp_path):
    client.set_preference(True)
    assert client.api.add_stopped_default() is True
    assert is_stopped(send(client, tmp_path, "follows-stopped"))


def test_a_download_starts_when_the_client_does_not_add_stopped(client, tmp_path):
    client.set_preference(False)
    assert client.api.add_stopped_default() is False
    assert not is_stopped(send(client, tmp_path, "follows-start"))


def test_one_batch_can_differ_from_the_clients_preference(client, tmp_path):
    client.set_preference(True)
    assert not is_stopped(send(client, tmp_path, "start-anyway", stopped=False))
    client.set_preference(False)
    assert is_stopped(send(client, tmp_path, "stop-anyway", stopped=True))
