"""Moving torrents to the built-in client: the files stay, and so does whatever fails."""

import os
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from tests.fake_qbit import FakeQbit
from tests.torrents import make_torrent
from torrentlinker import torrent_move
from torrentlinker.domain import Torrent
from torrentlinker.torrent_meta import read_torrent
from torrentlinker.torrent_move import Moves, Side


def until(condition: Callable[[], Any], seconds: float = 20) -> Any:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if found := condition():
            return found
        time.sleep(0.02)
    pytest.fail("It did not happen in time")


class Client(FakeQbit):
    """A client that can fail when told to, and says what it was asked, in order."""

    name = ""
    diary: list[str]
    fails: dict[str, Any]
    out = False

    def __init__(self) -> None:
        super().__init__()
        self.fails, self.diary = {}, []

    def said(self, action: str, hash: str) -> None:
        if self.out:
            raise RuntimeError("no answer")
        self.diary.append(f"{self.name} {action}")
        if action in self.fails:
            raise self.fails.pop(action)

    def check(self) -> str:
        if self.out:
            raise RuntimeError("no answer")
        return "fake"

    def torrent(self, hash: str, with_files: bool = True) -> Torrent | None:
        if self.out:
            raise RuntimeError("no answer")
        return super().torrent(hash)

    def pause(self, hash: str) -> None:
        self.said("pause", hash)
        super().pause(hash)

    def start(self, hash: str) -> None:
        self.said("start", hash)
        super().start(hash)

    def remove(self, hash: str, *, delete_files: bool = False) -> None:
        self.said("remove", hash)
        assert delete_files is False
        super().remove(hash)

    def take(self, data, save_path, files, trackers, torrent, *, quick) -> None:
        self.said("take" if quick else "take whole", torrent.hash)
        state = "stoppedUP" if quick else "checkingUP"
        self.by_hash[torrent.hash] = replace(torrent, save_path=Path(save_path), state=state)
        self.trackers = trackers


class Fixture:
    def __init__(self, root: Path, count: int = 1) -> None:
        self.root = root
        self.old, self.own = Client(), Client()
        self.old.name, self.own.name = "old", "own"
        self.own.diary = self.old.diary  # one story
        self.data: dict[str, bytes] = {}
        self.hashes = [self.add(f"Film {n}") for n in range(count)]
        self.changed: list[str] = []
        self.moves = self.open()

    def add(self, name: str) -> str:
        folder = self.root / "films" / name
        folder.mkdir(parents=True)
        for part, size in (("a.mkv", 90_000), ("b.srt", 700)):
            (folder / part).write_bytes(os.urandom(size))
        data = make_torrent(folder)
        meta = read_torrent(data)
        self.data[meta.infohash] = data
        self.old.by_hash[meta.infohash] = Torrent(
            meta.infohash, name, folder.parent, dict(meta.files), state="stalledUP"
        )
        return meta.infohash

    def open(self) -> Moves:
        def side(client: Client, title: str) -> Side:
            return Side(client, title, str, str, lambda hash: self.data[hash])

        self.moves = Moves(
            self.root / "moves.sqlite",
            lambda _: side(self.old, "qBittorrent"),
            lambda: side(self.own, "TorrentLinker"),
            self.changed.append,
        )
        return self.moves

    @property
    def items(self) -> list[tuple[str, str]]:
        return [("old", hash) for hash in self.old.by_hash]

    def over(self) -> dict[str, Any]:
        until(lambda: self.moves.state()["state"] != "running")
        return self.moves.state()

    def whole(self) -> bool:
        names = sorted(p.name for p in (self.root / "films").rglob("*.*"))
        return names == sorted(["a.mkv", "b.srt"] * len(self.hashes))


@pytest.fixture(autouse=True)
def quickly(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(torrent_move, "WAIT", 1.0)


def test_each_one_is_checked_shared_here_then_forgotten_there(tmp_path: Path) -> None:
    f = Fixture(tmp_path, 2)
    review = f.moves.review(f.items)
    assert review["ready"] == 2 and not review["stay"] and review["from"] == ["qBittorrent"]
    f.moves.start(f.items, quick=True)
    end = f.over()
    assert end["state"] == "done" and end["moved"] == 2 and not end["stayed"]
    assert f.old.diary == ["own take", "old pause", "own start", "old remove"] * 2
    assert not f.old.by_hash and all(t.is_seeding for t in f.own.by_hash.values())
    assert f.whole() and set(f.changed) == {"old"}
    assert f.moves.brief() == {"state": "done", "done": 2, "total": 2}
    f.moves.seen()
    assert f.moves.brief() is None and f.open().brief() is None


def test_a_stopped_one_moves_without_starting(tmp_path: Path) -> None:
    f = Fixture(tmp_path)
    f.old.by_hash[f.hashes[0]] = replace(f.old.by_hash[f.hashes[0]], state="pausedUP")
    f.moves.start(f.items, quick=True)
    assert f.over()["moved"] == 1
    assert f.old.diary == ["own take", "old remove"]


def spoil(f: Fixture, how: str) -> None:
    file = f.root / "films/Film 0/a.mkv"
    if how == "piece":
        file.write_bytes(bytes(90_000))
    elif how == "size":
        file.write_bytes(b"short")
    elif how == "missing":
        file.unlink()


@pytest.mark.parametrize("why", ["piece", "size", "missing"])
def test_wrong_files_leave_it_where_it_was(tmp_path: Path, why: str) -> None:
    f = Fixture(tmp_path, 2)
    spoil(f, why)
    f.moves.start(f.items, quick=True)
    end = f.over()
    assert end["moved"] == 1
    assert end["stayed"] == [{"why": why, "count": 1, "names": ["Film 0"]}]
    kept = f.old.by_hash[f.hashes[0]]
    assert kept.state == "stalledUP" and f.hashes[0] not in f.own.by_hash


@pytest.mark.parametrize(
    ("side", "action"), [("own", "take"), ("old", "pause"), ("own", "start"), ("old", "remove")]
)
def test_a_client_that_refuses_a_step_changes_nothing(
    tmp_path: Path, side: str, action: str
) -> None:
    f = Fixture(tmp_path)
    getattr(f, side).fails[action] = RuntimeError("refused")
    f.moves.start(f.items, quick=True)
    end = f.over()
    assert end["moved"] == 0 and end["stayed"][0]["why"] == "client"
    assert f.old.by_hash[f.hashes[0]].is_seeding and not f.own.by_hash
    f.moves.again()  # the refusal was for once
    assert f.over()["moved"] == 1 and not f.old.by_hash


class Cut(BaseException):
    """The power goes off."""


@pytest.mark.filterwarnings("ignore::pytest.PytestUnhandledThreadExceptionWarning")
@pytest.mark.parametrize("before", [True, False])
@pytest.mark.parametrize(
    ("side", "action"), [("own", "take"), ("old", "pause"), ("own", "start"), ("old", "remove")]
)
def test_cut_short_anywhere_it_goes_on(
    tmp_path: Path, side: str, action: str, before: bool
) -> None:
    f = Fixture(tmp_path, 2)
    client = getattr(f, side)
    if before:
        client.fails[action] = Cut()
    else:
        real = getattr(client, action)

        def then_cut(*args: Any, **more: Any) -> None:
            setattr(client, action, real)
            real(*args, **more)
            raise Cut

        setattr(client, action, then_cut)
    f.moves.start(f.items, quick=True)
    assert f.moves._thread is not None
    f.moves._thread.join(10)
    f.open().resume()
    end = f.over()
    assert end["state"] == "done" and end["moved"] == 2, f.old.diary
    assert not f.old.by_hash and len(f.own.by_hash) == 2 and f.whole()


def test_a_client_that_does_not_answer_pauses_the_move(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(torrent_move, "OUTAGE", 0.2)
    f = Fixture(tmp_path)
    real = f.own.take

    def lost(*args: Any, **more: Any) -> None:
        real(*args, **more)
        f.old.out = True

    f.own.take = lost  # type: ignore[method-assign]
    f.moves.start(f.items, quick=True)
    end = f.over()
    assert end["state"] == "paused" and end["error"] == "qBittorrent" and not end["stayed"]
    f.old.out = False
    f.moves.go_on()
    assert f.over()["moved"] == 1 and not f.old.by_hash


def test_a_full_check_is_waited_for_and_can_be_paused(tmp_path: Path) -> None:
    f = Fixture(tmp_path)
    hash = f.hashes[0]
    f.moves.start(f.items, quick=False)
    until(lambda: hash in f.own.by_hash)
    time.sleep(0.2)
    assert f.old.by_hash[hash].state == "stalledUP"  # shared there all the while
    assert f.moves.pause()["state"] == "paused"
    until(lambda: not f.moves._thread.is_alive())  # type: ignore[union-attr]
    f.moves.go_on()
    until(lambda: f.old.diary.count("own take whole") == 2)
    f.own.finish_check(hash, 0.9)
    assert f.over()["stayed"][0]["why"] == "piece"
    assert f.old.by_hash[hash].state == "stalledUP" and not f.own.by_hash
    f.moves.again()
    until(lambda: hash in f.own.by_hash)
    f.own.finish_check(hash, 1)
    assert f.over()["moved"] == 1


def test_one_that_must_be_read_whole_lets_the_others_go_first(tmp_path: Path) -> None:
    """With files its owner did not want, a few pieces prove too little."""
    f = Fixture(tmp_path, 4)
    slow = f.hashes[0]
    f.old.priorities[slow] = {1: 0}
    f.moves.start(f.items, quick=True)
    until(lambda: slow in f.own.by_hash)
    assert f.old.diary.count("own take") == 3 and f.old.diary[-1] == "own take whole"
    said = f.moves.state()
    assert said["done"] == 3 and said["stayed"] == [] and said["now"] == "Film 0"
    assert f.old.by_hash[slow].state == "stalledUP"
    # Closed and opened again in the middle of it: it is read again, not put off for ever.
    f.moves.close()
    f.own.by_hash.pop(slow)
    f.open().resume()
    until(lambda: slow in f.own.by_hash)
    f.own.finish_check(slow, 1)
    end = f.over()
    assert end["state"] == "done" and end["moved"] == 4 and f.whole()


def test_the_time_left_counts_what_must_be_read_whole(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(torrent_move, "READ_RATE", 1000)
    f = Fixture(tmp_path, 2)
    slow = f.hashes[0]
    f.old.priorities[slow] = {1: 0}
    f.old.by_hash[slow] = replace(f.old.by_hash[slow], size=90_000)
    f.moves.start(f.items, quick=True)
    until(lambda: slow in f.own.by_hash)
    assert f.moves.state()["left"] == 90
    f.own.finish_check(f.hashes[0], 1)
    assert f.over()["moved"] == 2


def test_stopping_there_keeps_the_rest_in_the_old_client(tmp_path: Path) -> None:
    f = Fixture(tmp_path, 3)
    gate = threading.Event()
    real = f.old.remove

    def slow(hash: str, **more: Any) -> None:
        real(hash, **more)
        gate.wait(5)

    f.old.remove = slow  # type: ignore[method-assign]
    f.moves.start(f.items, quick=True)
    until(lambda: len(f.old.by_hash) == 2)
    with pytest.raises(ValueError, match="already"):
        f.moves.start(f.items, quick=True)
    f.moves.pause()
    gate.set()
    until(lambda: not f.moves.active())
    end = f.moves.drop()
    assert end["state"] == "done" and end["moved"] == end["total"] == 1
    assert len(f.old.by_hash) == 2 and all(t.is_seeding for t in f.old.by_hash.values())


def test_what_stays_and_why(tmp_path: Path) -> None:
    f = Fixture(tmp_path, 6)
    changes: list[dict[str, Any]] = [
        {},
        {"progress": 0.4, "state": "downloading"},
        {"state": "checkingUP"},
        {"state": "missingFiles"},
        {"content_path": tmp_path / "elsewhere"},
        {},
    ]
    for hash, change in zip(f.hashes, changes, strict=True):
        f.old.by_hash[hash] = replace(f.old.by_hash[hash], **change)
    f.own.by_hash[f.hashes[5]] = f.old.by_hash[f.hashes[5]]
    review = f.moves.review(f.items)
    assert review["ready"] == 1
    assert {g["why"]: g["count"] for g in review["stay"]} == {
        "incomplete": 1,
        "busy": 1,
        "missing": 2,
        "there": 1,
    }
    assert f.old.diary == [] and not (tmp_path / "moves.sqlite").exists()


def test_one_already_here_is_never_taken_away(tmp_path: Path) -> None:
    """It came between the review and its turn: what is here is not the move's to remove."""
    f = Fixture(tmp_path)
    hash = f.hashes[0]
    items = f.items
    real = f.old.torrent

    def late(*args: Any, **more: Any) -> Any:
        f.own.by_hash[hash] = f.old.by_hash[hash]
        f.old.torrent = real  # type: ignore[method-assign]
        raise RuntimeError("odd answer")

    f.old.torrent = late  # type: ignore[method-assign]
    f.moves.start(items, quick=True)
    assert f.over()["stayed"][0]["why"] == "client"
    assert hash in f.own.by_hash and hash in f.old.by_hash and f.old.diary == []


def test_between_two_real_clients(tmp_path: Path) -> None:
    pytest.importorskip("libtorrent")
    from tests.test_builtin_client import announced, free_port, tracker
    from torrentlinker.builtin_client import BuiltinApi, EngineProcess

    quiet = {"address": "127.0.0.1", "version": "1", "dht": False, "pex": False, "lsd": False}
    settings = [{**quiet, "port": free_port(), "open_port": False} for _ in range(2)]
    engines = [
        EngineProcess(tmp_path / name, lambda s=s: s)  # type: ignore[misc]
        for name, s in zip(("old", "own"), settings, strict=True)
    ]
    old, own = (BuiltinApi(e, str(tmp_path / "downloads")) for e in engines)
    before, hashes = {}, []
    try:
        with tracker() as (url, asked):
            for n in range(4):
                folder = tmp_path / f"films/Film {n}"
                folder.mkdir(parents=True)
                (folder / "film.mkv").write_bytes(os.urandom(400_000))
                hash = old.download(announced(folder, url), str(folder.parent), [f"tag{n}"])
                old.manage_control(hash, "category", {"category": "films", "tags": []})
                hashes.append(hash)
                before[folder / "film.mkv"] = (folder / "film.mkv").stat().st_mtime_ns
            until(lambda: all(t.is_seeding for t in old.torrents()) and len(asked) >= 4)
            moves = Moves(
                tmp_path / "moves.sqlite",
                lambda _: Side(old, "old", str, str, old.export_torrent),
                lambda: Side(own, "own", str, str),
            )
            moves.start([("old", h) for h in hashes], quick=True)
            until(lambda: moves.state()["state"] == "done", 60)
            assert moves.state()["moved"] == 4, moves.state()
            assert not old.torrents()
            found = {t.hash: t for t in own.torrents()}
            assert set(found) == set(hashes) and all(t.is_seeding for t in found.values())
            assert {t.category for t in found.values()} == {"films"}
            assert set().union(*(t.tags for t in found.values())) == {f"tag{n}" for n in range(4)}
            until(
                lambda: (
                    len({q["info_hash"] for q in asked if q["port"] == str(settings[1]["port"])})
                    == 4
                )
            )
            for key in {q["info_hash"] for q in asked}:
                story = [(q["port"], q.get("event")) for q in asked if q["info_hash"] == key]
                first = next(i for i, s in enumerate(story) if s[0] == str(settings[1]["port"]))
                assert (str(settings[0]["port"]), "stopped") in story[:first]  # never both
                assert not any(s[0] == str(settings[0]["port"]) for s in story[first:])
            moves.close()
        assert {p: p.stat().st_mtime_ns for p in before} == before
    finally:
        for engine in engines:
            engine.close()


@pytest.fixture
def engines(tmp_path: Path) -> Iterator[Callable[[str], Any]]:
    """Real built-in clients that reach nobody."""
    pytest.importorskip("libtorrent")
    from tests.test_builtin_client import free_port
    from torrentlinker.builtin_client import BuiltinApi, EngineProcess

    made: list[Any] = []

    def build(name: str) -> Any:
        quiet = {"address": "127.0.0.1", "version": "1", "dht": False, "pex": False, "lsd": False}
        settings = {**quiet, "port": free_port(), "open_port": False}
        made.append(EngineProcess(tmp_path / name, lambda: settings))
        return BuiltinApi(made[-1], str(tmp_path / "downloads"))

    yield build
    for engine in made:
        engine.close()


def test_one_shared_without_all_its_files_moves_with_what_it_has(
    tmp_path: Path, engines: Callable[[str], Any]
) -> None:
    """A partial match (ADR-0018): no file is wanted, and what is there is shared."""
    old, own = engines("old"), engines("own")
    folder = tmp_path / "films" / "Pack"
    folder.mkdir(parents=True)
    for name, size in (("a.mkv", 200_000), ("b.mkv", 150_000), ("Thumbs.db", 30_000)):
        (folder / name).write_bytes(os.urandom(size))
    data = make_torrent(folder)
    (folder / "Thumbs.db").unlink()
    before = {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in folder.iterdir()}
    hash = old.add(data, str(folder.parent), ["torrentlinker", "torrentlinker:partial"])
    old.set_file_priority(hash, [0, 1, 2], 0)
    old.recheck(hash)
    until(lambda: old.torrent(hash).state.startswith("stopped"))
    held = old.piece_states(hash)
    old.start(hash)
    until(lambda: old.torrent(hash).state == "stalledUP")
    listed = old.torrent

    def as_qbittorrent(*args: Any, **more: Any) -> Any:  # nothing wanted: 0 %, and downloading
        found = listed(*args, **more)
        return found and replace(found, progress=0.0, state=found.state.replace("UP", "DL"))

    def every(**more: Any) -> list[Torrent]:
        return [as_qbittorrent(t.hash) for t in type(old).torrents(old, **more)]

    old.torrent, old.torrents = as_qbittorrent, every
    moves = Moves(
        tmp_path / "moves.sqlite",
        lambda _: Side(old, "old", str, str, lambda _: data),
        lambda: Side(own, "own", str, str),
    )
    try:
        assert moves.review([("old", hash)])["ready"] == 1
        away = folder / "b.mkv"
        kept = away.rename(tmp_path / "b.mkv")
        moves.start([("old", hash)], quick=True)
        until(lambda: moves.state()["state"] == "done")
        assert [g["why"] for g in moves.state()["stayed"]] == ["missing"]
        assert own.torrent(hash) is None and as_qbittorrent(hash) is not None

        kept.rename(away)
        moves.again()
        until(lambda: moves.state()["state"] == "done")
        assert moves.state()["moved"] == 1, moves.state()
        assert as_qbittorrent(hash) is None
        found = own.torrent(hash)
        assert found.state == "stalledUP" and "torrentlinker:partial" in found.tags
        assert not any(f.wanted for f in own.file_listing(hash))
        assert own.piece_states(hash) == held and held.count(2) < len(held)
        assert {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in folder.iterdir()} == before
    finally:
        moves.close()


def test_a_download_with_files_not_wanted_yet_stays(tmp_path: Path) -> None:
    f = Fixture(tmp_path)
    hash = f.hashes[0]
    tags = frozenset({"torrentlinker:partial"})
    f.old.by_hash[hash] = replace(f.old.by_hash[hash], progress=0.4, state="stalledDL", tags=tags)
    f.moves.start(f.items, quick=True)
    assert f.over()["stayed"][0]["why"] == "incomplete"
    assert f.old.diary == [] and not f.own.by_hash


def test_a_name_with_a_colon_moves(tmp_path: Path, engines: Callable[[str], Any]) -> None:
    if os.name == "nt":
        pytest.skip("Windows has no such names")
    own = engines("own")
    f = Fixture(tmp_path)
    f.old.by_hash.clear()
    hash = f.add("Yellow: Special Edition")
    f.moves = Moves(
        tmp_path / "moves.sqlite",
        lambda _: Side(f.old, "old", str, str, lambda hash: f.data[hash]),
        lambda: Side(own, "own", str, str),
    )
    f.moves.start(f.items, quick=True)
    assert f.over()["moved"] == 1, f.moves.state()
    assert own.torrent(hash).is_seeding
    f.moves.close()


@pytest.fixture
def quiet_engine(monkeypatch: pytest.MonkeyPatch) -> None:
    from tests.test_builtin_host import Told
    from torrentlinker import builtin_host

    monkeypatch.setattr(builtin_host, "EngineProcess", Told)
    monkeypatch.setattr(builtin_host, "available", lambda: True)


class Exporting(Client):
    data: dict[str, bytes]
    gate: threading.Event

    def export_torrent(self, hash: str) -> bytes:
        self.gate.wait(10)
        return self.data[hash]

    def folder_settings(self) -> list[Any]:
        return []


def app_with(config: Path, old: Any, own: Any, *, builtin: bool = True) -> Any:
    from torrentlinker.config import Settings
    from torrentlinker.domain import TorrentClient
    from torrentlinker.web.app import create_app

    if not config.exists():
        config.mkdir()
        settings = Settings(language="fr")
        settings.capture_client()
        settings.client_profiles[0].name = "qBittorrent"
        if builtin:
            settings.add_client("TorrentLinker")
            settings.client_profiles[1].client = TorrentClient.BUILTIN
            settings.client_profiles[1].builtin = {"port": 54873}
        settings.save(config / "settings.json")
        (config / "client.ready").touch()
    return create_app(
        config,
        password="test-password-long",
        connector=lambda kind, *_: own if kind is TorrentClient.BUILTIN else old,
    )


def test_through_the_app_and_across_its_restart(tmp_path: Path, quiet_engine: None) -> None:
    from fastapi.testclient import TestClient

    f = Fixture(tmp_path, 3)
    f.moves.close()
    old, own = Exporting(), Exporting()
    old.by_hash, old.data, old.gate = f.old.by_hash, f.data, threading.Event()

    def ask(browser: Any, action: str, body: dict[str, Any] | None = None) -> Any:
        sent = {"action": action, "body": body or {}}
        reply = browser.post("/api/torrents/workspace", json=sent, headers={"X-TorrentLinker": "1"})
        assert reply.is_success, reply.text
        return reply.json()

    def sign_in(browser: Any) -> None:
        body = {"password": "test-password-long"}
        assert browser.post("/api/login", json=body, headers={"X-TorrentLinker": "1"}).is_success

    config = tmp_path / "config"
    with TestClient(app_with(config, old, own)) as browser:
        sign_in(browser)
        listed = ask(browser, "list")
        assert listed["own_client"] and listed["moving"] is None and listed["total"] == 3
        items = [{"client_id": r["client_id"], "hash": r["hash"]} for r in listed["rows"]]
        review = ask(browser, "move-review", {"items": items})
        assert review["ready"] == 3 and review["default"] == "qBittorrent"
        assert review["reach"] == {"port": 54873, "state": review["reach"]["state"]}
        started = ask(browser, "move-start", {"items": items})
        assert started["state"] == "running" and started["from"] == ["qBittorrent"]
        assert ask(browser, "list")["moving"] == {"state": "running", "done": 0, "total": 3}
    assert len(old.by_hash) == 3  # closed on the first one
    old.gate.set()
    with TestClient(app_with(config, old, own)) as browser:
        sign_in(browser)
        until(lambda: ask(browser, "move-state")["state"] == "done")
        assert ask(browser, "move-state")["moved"] == 3
        assert ask(browser, "list", {"fresh": True})["total"] == 0
        ask(browser, "move-seen")
        assert ask(browser, "list")["moving"] is None
    assert not old.by_hash and len(own.by_hash) == 3


def test_without_the_built_in_client_nothing_is_offered(tmp_path: Path, quiet_engine: None) -> None:
    app = app_with(tmp_path / "config", Exporting(), Exporting(), builtin=False)
    workspace = app.state.agent_service.torrents_workspace
    listed = workspace.request("list")
    assert listed["own_client"] == "" and listed["moving"] is None
    assert not (tmp_path / "config/client-moves.sqlite").exists()
    workspace.close()


def test_what_the_app_still_needs_in_the_old_client(tmp_path: Path, quiet_engine: None) -> None:
    f = Fixture(tmp_path, 3)
    f.moves.close()
    f.old.folder_settings = lambda: []  # type: ignore[attr-defined]
    app = app_with(tmp_path / "config", f.old, f.own)  # this client gives no .torrent file
    workspace = app.state.agent_service.torrents_workspace
    client_id = workspace.setup.settings.client_profiles[0].id
    replaced, cached, _ = f.hashes
    for hash in (replaced, cached):
        workspace.target(client_id).setup.store.cache_torrent(hash, f.data[hash])

    class Swaps:
        def runs(self, client: str) -> list[dict[str, str]]:
            return [{"old_hash": replaced, "new_hash": "f" * 40, "state": "seeding-out"}]

    workspace.swaps = Swaps()
    items = [{"client_id": client_id, "hash": hash} for hash in f.hashes]
    review = workspace.request("move-review", {"items": items})
    assert review["ready"] == 1
    assert {g["why"]: g["names"] for g in review["stay"]} == {
        "replacing": ["Film 0"],
        "torrent": ["Film 2"],
    }
    workspace.close()


def test_a_damaged_moved_torrent_is_told_to_the_owner(tmp_path: Path, quiet_engine: None) -> None:
    from torrentlinker.member_notifications import EVENTS, OWNER_EVENTS
    from torrentlinker.webhooks import category_of

    app = app_with(tmp_path / "config", Exporting(), Exporting())
    told: list[tuple[Any, ...]] = []

    class Notices:
        def emit(self, *args: Any, **more: Any) -> None:
            told.append(args)

    app.state.notifications = Notices()
    host = app.state.agent_service.torrents_workspace.setup.builtin
    host.engine.on_damaged("a" * 40, "Film")
    assert told[0][1:3] == ("torrent-damaged", "Film")
    assert "torrent-damaged" in EVENTS and "torrent-damaged" in OWNER_EVENTS
    assert category_of("torrent-damaged") == "failures"
