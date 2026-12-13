"""Unregistered torrents (#264): the tracker's own message says the torrent is gone there."""

from __future__ import annotations

import pytest

from tests.test_deluge_unit import FakeWebUi
from tests.test_deluge_unit import api_for as deluge_for
from tests.test_transmission_unit import FakeRpc
from tests.test_transmission_unit import api_for as transmission_for
from torrentlinker.domain import Torrent
from torrentlinker.qbit import QbitApi
from torrentlinker.unregistered import is_unregistered, unregistered


@pytest.mark.parametrize(
    "message",
    [
        "Unregistered torrent",
        "torrent not registered with this tracker",
        "Torrent not found",
        "Error: infohash not found",
        "Torrent trumped by a better release",
        "Torrent non enregistré",
        "Ce torrent n'existe plus",
    ],
)
def test_the_usual_tracker_messages_are_unregistered(message):
    assert is_unregistered(message)


@pytest.mark.parametrize("message", ["Working", "Connection timed out", "Announce OK", ""])
def test_other_messages_are_not(message):
    assert not is_unregistered(message)


class Said:
    """A client that reports tracker messages."""

    def __init__(self, said, names):
        self.said, self.names = said, names

    def tracker_messages(self):
        return self.said

    def torrents(self, tag=None, with_files=True):
        return [Torrent(h, n, "/d") for h, n in self.names.items()]  # type: ignore[arg-type]


class Mute:
    """A client with no tracker messages (rTorrent, uTorrent)."""


class Broken(Said):
    def tracker_messages(self):
        raise OSError("connexion refusée")


def test_a_torrent_with_an_unregistered_message_is_listed_and_the_rest_are_not():
    client = Said({"a" * 40: ["Unregistered torrent"], "b" * 40: ["Working"]}, {"a" * 40: "Gone"})
    found = unregistered([("q", "qBittorrent", client)])
    assert found["count"] == 1 and found["torrents"][0] == {
        "client_id": "q", "client": "qBittorrent", "hash": "a" * 40,
        "name": "Gone", "message": "Unregistered torrent",
    }  # fmt: skip


def test_a_client_that_cannot_say_is_named_and_one_that_fails_does_not_hide_the_others():
    ok = Said({"a" * 40: ["torrent not found"]}, {"a" * 40: "Gone"})
    found = unregistered([("m", "rTorrent", Mute()), ("x", "Down", Broken({}, {})), ("q", "Q", ok)])
    assert found["unsupported"] == [{"client_id": "m", "name": "rTorrent"}]
    assert found["errors"][0]["client_id"] == "x" and found["count"] == 1


def test_deluge_reports_its_tracker_status():
    web = FakeWebUi()
    web.torrents["a" * 40] = {"tracker_status": "Error: unregistered torrent", "name": "A"}
    web.torrents["b" * 40] = {"tracker_status": "Announce OK", "name": "B"}
    api = deluge_for(web)
    api.check()
    assert api.tracker_messages() == {
        "a" * 40: ["Error: unregistered torrent"],
        "b" * 40: ["Announce OK"],
    }


def test_transmission_reports_its_announce_and_scrape_results():
    rpc = FakeRpc()
    rpc.torrents["a" * 40] = {
        "hashString": "a" * 40,
        "trackerStats": [{"lastAnnounceResult": "Unregistered torrent", "lastScrapeResult": ""}],
    }
    rpc.torrents["b" * 40] = {"hashString": "b" * 40, "trackerStats": [{}]}
    assert transmission_for(rpc).tracker_messages() == {"a" * 40: ["Unregistered torrent"]}


def test_qbittorrent_reads_each_active_torrents_tracker_message():
    api = QbitApi("http://127.0.0.1:1", "", "")
    asked: list[str] = []

    class Client:
        def sync_maindata(self, **kw):
            return {
                "full_update": True, "rid": 1,
                "torrents": {
                    "A" * 40: {"state": "stalledUP", "tracker": ""},
                    "B" * 40: {"state": "pausedUP", "tracker": ""},
                    "C" * 40: {"state": "stalledUP", "tracker": "https://t/announce"},
                },
            }  # fmt: skip

        def torrents_trackers(self, h):
            asked.append(h)
            return [
                {"url": "** [DHT] **", "msg": ""},
                {"url": "https://t/announce", "msg": "torrent not registered with this tracker"},
            ]

    api._client = Client()  # type: ignore[assignment]
    assert api.tracker_messages() == {"a" * 40: ["torrent not registered with this tracker"]}
    # a paused torrent and one with a working tracker are never asked
    assert asked == ["A" * 40]


def test_the_api_lists_unregistered_torrents_of_every_client(tmp_path):
    from fastapi.testclient import TestClient

    from torrentlinker.web.app import create_app

    class Fake(Said):
        def check(self):
            return "5.0"

        def default_save_path(self):
            return "/downloads"

        def folder_settings(self):
            return []

    fake = Fake({"a" * 40: ["Unregistered torrent"]}, {"a" * 40: "Gone"})
    app = create_app(
        tmp_path / "config",
        password="test-password-long",
        connector=lambda *args: fake,
        monitor_verifications=False,
    )
    with TestClient(app) as browser:
        browser.headers["X-TorrentLinker"] = "1"
        assert browser.post("/api/login", json={"password": "test-password-long"}).is_success
        body = {"client": "qbittorrent", "host": "http://192.0.2.10:8080", "name": "Q"}
        saved = browser.post("/api/setup/client", json={**body, "username": "u", "password": "p"})
        assert saved.status_code == 200, saved.text
        found = browser.get("/api/torrents/unregistered").json()
        assert found["count"] == 1 and found["torrents"][0]["name"] == "Gone"
        assert found["unsupported"] == [] and found["errors"] == []


def test_the_answer_is_kept_a_few_minutes_per_client(tmp_path):
    from fastapi.testclient import TestClient

    from torrentlinker.web.app import create_app

    calls = []

    class Fake(Said):
        def tracker_messages(self):
            calls.append(1)
            return self.said

        def check(self):
            return "5.0"

        def default_save_path(self):
            return "/downloads"

        def folder_settings(self):
            return []

    fake = Fake({"a" * 40: ["Unregistered torrent"]}, {"a" * 40: "Gone"})
    app = create_app(
        tmp_path / "config",
        password="test-password-long",
        connector=lambda *args: fake,
        monitor_verifications=False,
    )
    with TestClient(app) as browser:
        browser.headers["X-TorrentLinker"] = "1"
        assert browser.post("/api/login", json={"password": "test-password-long"}).is_success
        body = {"client": "qbittorrent", "host": "http://192.0.2.10:8080", "name": "Q"}
        assert browser.post(
            "/api/setup/client", json={**body, "username": "u", "password": "p"}
        ).is_success
        first = browser.get("/api/torrents/unregistered").json()
        again = browser.get("/api/torrents/unregistered").json()
        assert first == again and len(calls) == 1
        browser.get("/api/torrents/unregistered?refresh=true")
        assert len(calls) == 2
