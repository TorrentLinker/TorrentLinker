"""The built-in client among the app's clients: its card in the settings, its folders, and the way
out it is given. The engine is replaced by one that writes down what it is told, except in the
last tests, which run the real one and are skipped without libtorrent."""

import json
import time
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from tests.torrents import make_torrent
from torrentlinker import builtin_host, net
from torrentlinker.config import Settings
from torrentlinker.domain import TorrentClient
from torrentlinker.downloads import DownloadFolders, IndexerCategory
from torrentlinker.file_storage import StorageError
from torrentlinker.web.app import create_app

PASSWORD = "test-password-long"
ALONE = {"dht": False, "pex": False, "lsd": False, "open_port": False}


def film(folder: Path) -> bytes:
    """A torrent of one film, in a folder of its own."""
    folder.mkdir(parents=True)
    (folder / "film.mkv").write_bytes(b"x" * 40_000)
    return make_torrent(folder)


class Told:
    """Stands for the engine's process."""

    def __init__(self, folder: Path, settings: Any) -> None:
        self.folder, self.settings = folder, settings
        self.generation, self.holds, self.closed = 0, 0, False
        self.on_shared: Any = None
        self.said: list[Any] = []
        self.running = False

    def ask(self, name: str, **values: Any) -> Any:
        if not self.running:
            self.running, self.generation = True, self.generation + 1
            self.said.append(("start", dict(self.settings())))
        return {"torrents": self.holds, "port": 1, "listening": True, "reached": False}

    def apply(self) -> None:
        self.said.append(("apply", dict(self.settings())))

    def rest(self) -> None:
        if self.running:
            self.running = False
            self.said.append(("rest", None))

    def close(self) -> None:
        self.closed = True


def until(condition: Any, seconds: float = 15) -> Any:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if found := condition():
            return found
        time.sleep(0.02)
    pytest.fail("It did not happen in time")


def web(tmp_path: Path) -> SimpleNamespace:
    """An app with a qBittorrent client whose folders are set, and an empty second client."""
    disk = tmp_path / "disk"
    for name in ("films", "usual", "one"):
        (disk / name).mkdir(parents=True, exist_ok=True)
    config = tmp_path / "config"
    config.mkdir(exist_ok=True)
    path = config / "settings.json"
    if not path.exists():
        settings = Settings(indexer_categories={2000: IndexerCategory("Films")})
        settings.download_folders = DownloadFolders(
            {2000: str(disk / "films")}, str(disk / "usual")
        )
        settings.add_client("Second")
        settings.save(path)
        (config / "client.ready").touch()
    app = create_app(config, password=PASSWORD, roots=(disk,))
    http = TestClient(app, headers={"X-TorrentLinker": "1"})
    return SimpleNamespace(app=app, http=http, disk=disk, path=path)


def sign_in(made: SimpleNamespace) -> SimpleNamespace:
    assert made.http.post("/api/login", json={"password": PASSWORD}).status_code == 200
    made.first, made.second = (c["id"] for c in ask(made)["clients"])
    return made


def ask(made: SimpleNamespace, client: str = "") -> dict[str, Any]:
    return made.http.get("/api/settings", params={"client_id": client}).json()


def save(made: SimpleNamespace, client: str = "", **options: Any) -> Any:
    """Saves the Connections page as its script does."""
    client = client or made.second
    page = ask(made, client)
    value = {k: v for k, v in page["connections"].items() if not k.endswith("secrets")}
    value["client"] = {
        "client": "builtin",
        "name": "TorrentLinker",
        "options": {**page["builtin_client"]["options"], **options},
    }
    return made.http.post("/api/settings/connections", json={"client_id": client, "value": value})


@pytest.fixture
def card(tmp_path: Path, monkeypatch: Any) -> Iterator[SimpleNamespace]:
    monkeypatch.setattr(builtin_host, "EngineProcess", Told)
    monkeypatch.setattr(builtin_host, "available", lambda: True)
    made = web(tmp_path)
    made.engine = builtin_host.current().engine
    with made.http:
        yield sign_in(made)
    assert made.engine.closed


def test_it_starts_with_the_folders_of_the_client_in_use(card):
    offered = ask(card, card.second)["builtin_client"]
    assert offered["available"] and not offered["taken"]
    assert offered["folders"] == {
        "default": str(card.disk / "usual"),
        "by_category": {"2000": str(card.disk / "films")},
    }
    assert 49152 <= offered["options"]["port"] <= 65535
    assert not card.engine.said  # nothing runs before it is one of the clients

    answer = save(card)
    assert answer.status_code == 200, answer.text
    assert answer.json()["storage"]["download_folders"]["default"] == str(card.disk / "usual")
    start = until(lambda: card.engine.said)[0]
    assert start[0] == "start"
    assert start[1]["port"] == offered["options"]["port"]
    assert start[1]["save_path"] == str(card.disk / "usual")
    assert start[1]["proxy"] == ""

    saved = json.loads(card.path.read_text())
    first, second = saved["client_profiles"]
    assert "builtin" not in first  # an earlier version reads this one
    assert second["client"] == "builtin" and second["builtin"]["advanced"] == {}
    assert ask(card, card.first)["builtin_client"]["taken"]
    refused = save(card, card.first)
    assert refused.status_code == 400 and "already one of your clients" in refused.text


def test_options_are_kept_and_told(card):
    advanced = {"file_pool_size": 80, "aio_threads": 10}
    page = save(card, down=500, ratio_on=True, advanced=advanced).json()
    options = page["connections"]["client"]["options"]
    assert options["down"] == 500 and options["advanced"]["file_pool_size"] == 80
    assert set(options["advanced"]) == set(page["builtin_client"]["advanced"])
    kept = json.loads(card.path.read_text())["client_profiles"][1]["builtin"]
    assert kept["advanced"] == {"file_pool_size": 80}  # only what differs from the default
    until(lambda: card.engine.said)

    save(card, down=100)
    until(lambda: card.engine.said[-1][0] == "apply" and card.engine.said[-1][1]["down"] == 100)
    # A torrent keeps the name it was started with: this one needs a new engine.
    save(card, anonymous=True)
    until(lambda: card.engine.said[-1][0] == "start" and card.engine.said[-1][1]["anonymous"])
    assert card.engine.said[-2] == ("rest", None)
    assert Settings.load(card.path).profile(card.second).builtin["down"] == 100


def test_a_server_has_no_window_to_close_nor_session_to_start_with(card):
    from torrentlinker import autostart

    assert ask(card, card.second)["builtin_client"]["desktop"] is None
    assert save(card, at_login=True).status_code == 200
    assert not autostart.on()
    assert not ask(card, card.second)["builtin_client"]["options"]["at_login"]
    assert "at_login" not in card.engine.settings() and "on_close" not in card.engine.settings()


def test_a_single_folder_and_back(card):
    save(card)
    page = save(card, default_folders=False, save_path=str(card.disk / "one")).json()
    kept = page["storage"]["download_folders"]
    assert kept["default"] == str(card.disk / "one") and kept["by_category"] == {}
    # The card still shows what ticking the box again brings back.
    assert page["builtin_client"]["folders"]["by_category"] == {"2000": str(card.disk / "films")}
    until(lambda: card.engine.said[-1][1]["save_path"] == str(card.disk / "one"))
    save(card, down=5)  # saving something else changes nothing to the folders
    kept = save(card, default_folders=True).json()["storage"]["download_folders"]
    assert kept["default"] == str(card.disk / "usual")
    assert kept["by_category"] == {"2000": str(card.disk / "films")}


def test_what_cannot_work_is_refused(card, tmp_path):
    for wrong, said in (
        ({"port": 80}, "port"),
        ({"banned": "10.0.0.1\nnot-an-address"}, "This is not an address: not-an-address"),
        ({"extra_trackers": "ftp://site.test/x"}, "This is not a tracker's address"),
        ({"advanced": {"user_agent": "qBittorrent/5"}}, "Unknown option: user_agent"),
        ({"advanced": {"file_pool_size": "many"}}, "Invalid value: file_pool_size"),
        ({"incomplete": True}, "Choose the folder of unfinished downloads."),
        ({"default_folders": False, "save_path": ""}, "Choose a download folder."),
        ({"watched": str(tmp_path)}, "outside the configured storage roots"),
        ({"surprise": 1}, "surprise"),
    ):
        answer = save(card, **wrong)
        assert answer.status_code == 400 and said in answer.text, (wrong, answer.text)
    assert json.loads(card.path.read_text())["client_profiles"][1]["client"] == "qbittorrent"
    assert not card.engine.said


def test_it_is_not_forgotten_while_it_holds_torrents(card):
    save(card)
    card.engine.holds = 3
    body = {"client_id": card.second, "confirmed": True}
    answer = card.http.post("/api/settings/clients/remove", json=body)
    assert answer.status_code == 400 and "still holds 3 torrents" in answer.text
    value = ask(card, card.second)["connections"]
    value = {k: v for k, v in value.items() if not k.endswith("secrets")}
    value["client"] = {"client": "qbittorrent", "name": "x", "host": "http://client.test:1"}
    body = {"client_id": card.second, "value": value}
    answer = card.http.post("/api/settings/connections", json=body)
    assert answer.status_code == 400 and "still holds 3 torrents" in answer.text

    # The older setup route says the same.
    body = {**value["client"], "client_id": card.second}
    answer = card.http.post("/api/setup/client", json=body)
    assert answer.status_code == 400 and "still holds 3 torrents" in answer.text

    card.engine.holds = 0
    body = {"client_id": card.second, "confirmed": True}
    assert card.http.post("/api/settings/clients/remove", json=body).status_code == 200
    until(lambda: card.engine.said[-1] == ("rest", None))


def test_torrents_never_leave_the_way_chosen_for_them(card):
    def network(action: str, **body: Any) -> Any:
        return card.http.post(f"/api/network/{action}", json=body)

    save(card)
    until(lambda: card.engine.said)
    for name, kind in (("Socks", "socks5"), ("Web", "http")):
        answer = network("save", name=name, kind=kind, host="127.0.0.1", port=1)
        assert answer.status_code == 200, answer.text
    ids = {c["name"]: c["id"] for c in answer.json()["connections"]}

    def told() -> str:
        time.sleep(0.05)
        return card.engine.said[-1][1]["proxy"]

    assert network("choose", all=ids["Socks"], block=True, dns=True).status_code == 200
    until(lambda: told().startswith("socks5"))
    assert ask(card)["builtin_client"]["way"]["name"] == "Socks"

    # An HTTP proxy carries no UDP: the torrents stop rather than go around it.
    assert network("choose", all=ids["Web"], block=True, dns=True).status_code == 200
    until(lambda: told() == net.BLOCKED)
    assert ask(card)["builtin_client"]["way"] == {"name": "Web", "state": "unfit"}
    by = {name: "" for name in net.SERVICES}
    refused = network("choose", all="by", by={**by, "torrents": ids["Web"]}, block=True, dns=True)
    assert refused.status_code == 400 and "VPN or a SOCKS proxy" in refused.text

    # A choice made before torrents had their own line: the same as the trackers.
    del by["torrents"]
    by["trackers"] = ids["Socks"]
    assert network("choose", all="by", by=by, block=True, dns=True).status_code == 200
    until(lambda: told().startswith("socks5"))
    test = {"group": "client", "client_id": card.second}
    test["value"] = {"client": "builtin", "options": {"port": 50000}}
    answer = card.http.post("/api/settings/test/client", json=test).json()
    assert answer["port"] == "behind"

    assert network("choose", all="", block=True, dns=True).status_code == 200
    until(lambda: told() == "")


def test_it_is_not_offered_without_libtorrent(tmp_path, monkeypatch):
    monkeypatch.setattr(builtin_host, "EngineProcess", Told)
    monkeypatch.setattr(builtin_host, "available", lambda: False)
    made = web(tmp_path)
    with made.http:
        sign_in(made)
        assert not ask(made, made.second)["builtin_client"]["available"]
        answer = save(made)
        assert answer.status_code == 400 and "not included in this installation" in answer.text


@pytest.fixture
def real(tmp_path: Path) -> Iterator[SimpleNamespace]:
    pytest.importorskip("libtorrent")
    made = web(tmp_path)
    with made.http:
        sign_in(made)
        assert save(made, **ALONE).status_code == 200
        made.host = builtin_host.current()
        yield made


def test_the_app_adds_a_torrent_and_finds_it_after_a_restart(real, tmp_path):
    path = "/api/settings/test/client"
    body = {"client_id": real.second, "value": {"client": "builtin", "options": ALONE}}
    assert real.http.post(path, json=body).json()["port"] in {"free", "open"}

    setup = builtin_host.current().setup.for_client(real.second)
    client = setup.client()
    assert setup.settings.client is TorrentClient.BUILTIN
    data = film(tmp_path / "source" / "Film")
    client.download(data, str(real.disk / "usual"), [], stopped=True)
    (torrent,) = client.torrents(with_files=True)
    assert torrent.save_path == real.disk / "usual"
    real.http.close()
    real.host.close()

    again = web(tmp_path)
    with again.http:
        sign_in(again)
        found = until(lambda: builtin_host.current().api.torrents(with_files=False))
        assert [t.hash for t in found] == [torrent.hash]


def test_a_torrent_that_shared_enough_leaves_its_files_in_the_trash(real, tmp_path):
    folder = real.disk / "usual" / "Film"
    folder.mkdir()
    (folder / "film.mkv").write_bytes(b"x" * 40_000)
    (folder / "notes.txt").write_bytes(b"mine")
    data = film(tmp_path / "source" / "Film")
    client = builtin_host.current().setup.for_client(real.second).client()
    client.add(data, str(real.disk / "usual"), [])
    (torrent,) = until(lambda: client.torrents(with_files=True))
    # The other client does not answer: it may use these files, so nothing moves.
    with pytest.raises(StorageError):
        real.host.on_shared(torrent.hash)
    assert client.torrent(torrent.hash, with_files=False) and (folder / "film.mkv").exists()
    body = {"client_id": real.first, "confirmed": True}
    real.http.post("/api/settings/clients/default", json={"client_id": real.second})
    answer = real.http.post("/api/settings/clients/remove", json=body)
    assert answer.status_code == 200, answer.text
    real.host.on_shared(torrent.hash)
    assert client.torrents(with_files=False) == []
    storage = real.app.state.file_storage
    assert not (folder / "film.mkv").exists()
    assert (folder / "notes.txt").exists()  # not the torrent's
    assert [item["name"] for d in storage.listing()["disks"] for item in d["items"]] == ["film.mkv"]
