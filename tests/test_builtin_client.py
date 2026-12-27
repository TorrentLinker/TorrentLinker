"""The built-in Torrent Client, with real transfers that never leave this computer.

It passes the same scenarios as the other clients' integration tests. Skipped when libtorrent is
not installed.
"""

import os
import shutil
import signal
import socket
import sqlite3
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest

pytest.importorskip("libtorrent")

from tests.test_qbit_integration import (
    check_uploads_seed_from_the_local_files,
    digest,
    library_with_ebook,
    scene_torrent,
    settle,
)
from tests.torrents import make_torrent
from torrentlinker.builtin_client import PORTS, BuiltinApi, BuiltinClientError, EngineProcess
from torrentlinker.builtin_client import random_port as new_port
from torrentlinker.domain import ItemState, LibraryFolder, Torrent, TorrentFile
from torrentlinker.matching import match
from torrentlinker.qbit import AlreadyInClient
from torrentlinker.reconcile import classify
from torrentlinker.reseed import PARTIAL, TAG, VERIFYING, start_reseed
from torrentlinker.scan import scan
from torrentlinker.store import Store
from torrentlinker.torrent_meta import read_torrent

Make = Callable[..., BuiltinApi]


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


@pytest.fixture
def make(tmp_path: Path) -> Iterator[Make]:
    """A client on this computer's own address only, with nothing that looks for other people."""
    engines: list[EngineProcess] = []

    def build(name: str = "client", **settings: Any) -> BuiltinApi:
        values = {
            "address": "127.0.0.1",
            "port": free_port(),
            "version": "0.6.0",
            "dht": False,
            "pex": False,
            "lsd": False,
            "open_port": False,
            **settings,
        }
        engine = EngineProcess(tmp_path / name, lambda: values)

        def change(**more: Any) -> None:
            values.update(more)
            engine.apply()

        engine.change = change  # type: ignore[attr-defined]
        engines.append(engine)
        return BuiltinApi(engine, str(tmp_path / "downloads"))

    yield build
    for engine in engines:
        engine.close()


def until(condition: Callable[[], Any], seconds: float = 20) -> Any:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if found := condition():
            return found
        time.sleep(0.05)
    pytest.fail("It did not happen in time")


def state(client: BuiltinApi, hash: str) -> str:
    found = client.torrent(hash, with_files=False)
    assert found is not None
    return found.state


def release(root: Path, sizes: tuple[int, ...] = (70000, 50000)) -> Path:
    folder = root / "Some.Release"
    folder.mkdir(parents=True)
    for number, size in enumerate(sizes):
        (folder / f"{number}.bin").write_bytes(os.urandom(size))
    return folder


@contextmanager
def tracker(every: int = 2, least: int = 1) -> Iterator[tuple[str, list[dict[str, str]]]]:
    """A tracker on this computer: it says who else announced the same torrent, and how many
    seconds to wait before asking again."""
    asked: list[dict[str, str]] = []

    class Answer(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            query = {
                k: v[0] for k, v in parse_qs(urlsplit(self.path).query, encoding="latin-1").items()
            }
            asked.append({**query, "agent": self.headers["User-Agent"]})
            # A client that closed is forgotten: only one address is kept per person, so its
            # port could be tried in place of the one that replaced it.
            same = [q for q in asked if q["info_hash"] == query["info_hash"]]
            last = {q["port"]: q.get("event") for q in same}
            ports = {port for port, event in last.items() if event != "stopped"}
            peers = b"".join(
                b"\x7f\x00\x00\x01" + int(p).to_bytes(2, "big") for p in ports - {query["port"]}
            )
            waits = b"8:intervali%de12:min intervali%de" % (every, least)
            body = b"d%s5:peers%d:%se" % (waits, len(peers), peers)
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_: Any) -> None:
            pass

    server = HTTPServer(("127.0.0.1", 0), Answer)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/announce", asked
    finally:
        server.shutdown()
        server.server_close()


def announced(folder: Path, url: str) -> bytes:
    import torf

    made = torf.Torrent(path=folder, private=True, trackers=[url])
    made.generate()
    return bytes(made.dump())


# What every client does ---------------------------------------------------------------------


def test_full_match_under_another_name_is_renamed_verified_and_started(
    tmp_path: Path, make: Make
) -> None:
    client = make()
    lib = library_with_ebook(tmp_path)
    [item] = scan(LibraryFolder(lib))
    before = digest(item.path)
    meta = read_torrent(scene_torrent(tmp_path, item.path.read_bytes()))
    m = match(item, meta.files)
    assert m is not None and m.is_full and m.renames
    store = Store(tmp_path / "s.db")

    h = start_reseed(client, store, item, meta, m, meta.infohash)
    [outcome] = settle(client, store)  # type: ignore[arg-type]

    assert outcome.verified and outcome.started
    t = client.torrent(h)
    assert t is not None and t.is_seeding
    assert t.files == {item.path.name: item.size}
    assert t.tags == {TAG}
    assert classify([item], client.torrents()) == {item.path: ItemState.SEEDED}
    assert digest(item.path) == before


def test_partial_match_seeds_with_every_file_skipped(tmp_path: Path, make: Make) -> None:
    client = make()
    pack = tmp_path / "scene" / "Zweig.Pack"
    pack.mkdir(parents=True)
    (pack / "a.epub").write_bytes(os.urandom(40000))
    (pack / "b.epub").write_bytes(os.urandom(40000))
    meta = read_torrent(make_torrent(pack))
    lib = tmp_path / "lib"
    (lib / "Zweig").mkdir(parents=True)
    shutil.copy2(pack / "a.epub", lib / "Zweig" / "a.epub")
    [item] = scan(LibraryFolder(lib))
    before = digest(lib / "Zweig" / "a.epub")
    m = match(item, meta.files)
    assert m is not None and not m.is_full
    store = Store(tmp_path / "s.db")

    h = start_reseed(client, store, item, meta, m, meta.infohash)
    [outcome] = settle(client, store)  # type: ignore[arg-type]

    assert outcome.verified and outcome.started
    assert not any(f.wanted for f in client.file_listing(h))
    t = client.torrent(h)
    assert t is not None and PARTIAL in t.tags and VERIFYING not in t.tags
    assert client.torrents(tag=VERIFYING) == []
    assert not t.state.startswith("stopped")
    assert not (lib / "Zweig" / "b.epub").exists()
    assert digest(lib / "Zweig" / "a.epub") == before


def test_same_size_but_different_data_fails_and_keeps_the_file(tmp_path: Path, make: Make) -> None:
    client = make()
    lib = library_with_ebook(tmp_path)
    [item] = scan(LibraryFolder(lib))
    before = digest(item.path)
    meta = read_torrent(scene_torrent(tmp_path, os.urandom(item.size)))
    store = Store(tmp_path / "s.db")

    h = start_reseed(client, store, item, meta, match(item, meta.files), meta.infohash)  # type: ignore[arg-type]
    [outcome] = settle(client, store)  # type: ignore[arg-type]

    assert not outcome.verified
    assert client.torrent(h) is None
    assert digest(item.path) == before


def test_uploads_seed_from_the_local_files_under_their_own_names(
    tmp_path: Path, make: Make
) -> None:
    check_uploads_seed_from_the_local_files(make(), tmp_path)


def test_tracker_updates_keep_tiers_and_private_keys(tmp_path: Path, make: Make) -> None:
    from tests.tracker_support import check_tracker_updates

    # The addresses in this one are real names: nothing listens on this proxy.
    check_tracker_updates(make(proxy="socks5://127.0.0.1:1"), tmp_path)


# Transfers ----------------------------------------------------------------------------------


def test_one_client_downloads_from_the_other_under_its_own_name(tmp_path: Path, make: Make) -> None:
    source = release(tmp_path / "seed", (3_000_000, 500_000))
    with tracker() as (url, asked):
        data = announced(source, url)
        seeder, other = make("a"), make("b")
        h = seeder.add(data, str(source.parent), [])
        seeder.recheck(h)
        until(lambda: state(seeder, h) == "stoppedUP")
        seeder.start(h)
        until(lambda: seeder.torrent(h).answered)  # type: ignore[union-attr]
        other.download(data, str(tmp_path / "got"), ["films"], sequential=True)
        assert other.media_preview_state(h)["sequential"]
        done = until(lambda: (t := other.torrent(h)) and t.is_seeding and t, 40)
        until(lambda: other.torrent(h).downloaded >= 3_500_000)  # type: ignore[union-attr]
        assert done.tags == {"films"}
        assert done.completed_at and done.size == 3_500_000
        assert set(other.piece_states(h)) == {2}
        for name in ("0.bin", "1.bin"):
            assert digest(tmp_path / "got" / source.name / name) == digest(source / name)
        until(lambda: seeder.torrent(h).uploaded >= 3_500_000)  # type: ignore[union-attr]
        # Never another client's name (decision of 14 December 2026).
        assert {q["agent"].split("/")[0] for q in asked} == {"TorrentLinker"}
        assert {q["peer_id"][:8] for q in asked} == {"-TK0600-"}


def test_a_proxy_that_does_not_answer_lets_nothing_out(tmp_path: Path, make: Make) -> None:
    with tracker() as (url, asked):
        client = make(proxy="socks5://127.0.0.1:1")
        h = client.download(announced(release(tmp_path), url), str(tmp_path / "got"), [])
        assert until(lambda: client.tracker_messages().get(h))
        assert asked == []


# Keeping --------------------------------------------------------------------------------------


def seeding(client: BuiltinApi, root: Path) -> tuple[str, Path]:
    source = release(root / "seed")
    h = client.add(make_torrent(source), str(source.parent), ["kept"])
    client.recheck(h)
    until(lambda: state(client, h) == "stoppedUP")
    client.start(h)
    until(lambda: state(client, h) == "stalledUP")
    return h, source


def kill(client: BuiltinApi) -> None:
    process = client._engine._process
    os.kill(process.pid, getattr(signal, "SIGKILL", signal.SIGTERM))
    process.join(10)


def test_everything_is_back_after_a_restart_without_a_new_check(tmp_path: Path, make: Make) -> None:
    first = make()
    h, source = seeding(first, tmp_path)
    first.rename_file(h, "Some.Release/0.bin", "Some.Release/new name.bin")
    first.manage_control(h, "category", {"category": "films", "tags": ["mine"]})
    first.set_file_priority(h, [1], 0)
    until(lambda: first.torrent(h).seeding_time >= 1)  # type: ignore[union-attr]
    time.sleep(1)
    first._engine.close()
    assert (source / "new name.bin").exists()

    again = make()
    t = until(lambda: (t := again.torrent(h)) and t.is_seeding and t)
    assert set(t.files) == {"Some.Release/new name.bin", "Some.Release/1.bin"}
    assert 2 <= t.seeding_time < 30
    assert t.tags == {"kept", "mine"} and t.category == "films" and t.progress == 1
    assert [f.wanted for f in again.file_listing(h)] == [True, False]
    assert read_torrent(again.export_torrent(h)).infohash == h


def test_a_killed_engine_starts_again_with_its_torrents(tmp_path: Path, make: Make) -> None:
    client = make()
    h, _ = seeding(client, tmp_path)
    assert [t.hash for t in client.torrents()] == [h]
    kill(client)
    until(lambda: [t.hash for t in client.torrents() if t.is_seeding] == [h])


@pytest.mark.skipif(os.name == "nt", reason="Windows sends no such signal")
def test_a_stop_sent_to_every_process_leaves_it_time_to_save(tmp_path: Path, make: Make) -> None:
    """The container tells all its processes to stop: the engine waits for the app's word."""
    client = make()
    h, _ = seeding(client, tmp_path)
    process = client._engine._process
    os.kill(process.pid, signal.SIGTERM)
    time.sleep(0.5)
    assert process.is_alive() and state(client, h) == "stalledUP"
    client._engine.close()
    assert process.exitcode == 0


def test_a_disk_that_is_not_there_downloads_nothing(tmp_path: Path, make: Make) -> None:
    first = make()
    h, source = seeding(first, tmp_path)
    first._engine.close()
    away = tmp_path / "unplugged"
    source.rename(away)

    client = make()
    until(lambda: state(client, h) == "missingFiles")
    client.start(h)  # the owner insists: it looks, and still finds nothing
    until(lambda: not client._engine.ask("torrent", hash=h)["state"].startswith("checking"))
    assert state(client, h) == "missingFiles" and not source.exists()

    away.rename(source)
    client.start(h)
    until(lambda: client.torrent(h).is_seeding)  # type: ignore[union-attr]


def test_a_check_that_finds_nothing_left_does_not_start_a_download(
    tmp_path: Path, make: Make
) -> None:
    client = make()
    h, source = seeding(client, tmp_path)
    source.rename(tmp_path / "unplugged")
    client.recheck(h)
    until(lambda: state(client, h) == "missingFiles")
    client.recheck(h)  # asked again: it is accepted as empty, and stopped
    until(lambda: state(client, h) == "stoppedDL")
    assert not source.exists()


@pytest.mark.parametrize("found", [0, 1, 2])
def test_checking_a_stopped_torrent_never_starts_it(tmp_path: Path, make: Make, found: int) -> None:
    client = make()
    with tracker() as (url, asked):
        source = release(tmp_path / "seed")
        data = announced(source, url)
        for name in ["0.bin", "1.bin"][found:]:
            (source / name).unlink()
        h = client.add(data, str(source.parent), [])
        for _ in range(3):
            client.recheck(h)
            until(lambda: state(client, h) == ("stoppedUP" if found == 2 else "stoppedDL"))
        time.sleep(1.5)
        assert state(client, h).startswith("stopped")
        assert asked == []
        assert len(list(source.iterdir())) == found  # and it created nothing


def test_two_apps_never_run_the_same_torrents(tmp_path: Path, make: Make) -> None:
    make().check()
    with pytest.raises(BuiltinClientError, match="another TorrentLinker"):
        make().check()


def test_the_list_holding_private_addresses_is_the_users_only(tmp_path: Path, make: Make) -> None:
    client = make()
    seeding(client, tmp_path)
    if os.name == "posix":
        assert {p.stat().st_mode & 0o077 for p in (tmp_path / "client").iterdir()} == {0}


# Acting ---------------------------------------------------------------------------------------


def test_adding_twice_is_refused(tmp_path: Path, make: Make) -> None:
    client = make()
    data = make_torrent(release(tmp_path))
    client.add(data, str(tmp_path), [])
    with pytest.raises(AlreadyInClient):
        client.download(data, str(tmp_path / "else"), [])
    with pytest.raises(BuiltinClientError):
        client.add(b"not a torrent", str(tmp_path), [])


def test_a_rename_never_covers_a_file_nor_leaves_the_folder(tmp_path: Path, make: Make) -> None:
    client = make()
    h, source = seeding(client, tmp_path)
    (source / "mine.txt").write_text("mine")
    for name in ("Some.Release/mine.txt", "Some.Release/1.bin", "../out.bin", "/etc/out.bin"):
        with pytest.raises(BuiltinClientError):
            client.rename_file(h, "Some.Release/0.bin", name)
    assert (source / "mine.txt").read_text() == "mine" and (source / "0.bin").exists()


def test_the_list_follows_what_changes(tmp_path: Path, make: Make) -> None:
    client = make()
    h, source = seeding(client, tmp_path)
    [seen] = client.torrents()
    assert set(seen.files) == {"Some.Release/0.bin", "Some.Release/1.bin"}
    client.rename_file(h, "Some.Release/0.bin", "Some.Release/x.bin")
    client.add_tags(h, ["new"])
    [seen] = client.torrents(tag="new")
    assert "Some.Release/x.bin" in seen.files
    client.remove_tags(h, ["new"])
    assert client.torrents(tag="new") == []
    client.set_location(h, str(tmp_path / "moved"))
    until(lambda: client.torrents()[0].save_path == tmp_path / "moved")
    assert (tmp_path / "moved" / "Some.Release" / "x.bin").exists()
    client.act_many([h], "remove")
    assert client.torrents() == [] and client.torrent(h) is None
    assert (tmp_path / "moved" / "Some.Release" / "x.bin").exists()  # the files stay


def test_deleting_with_the_files(tmp_path: Path, make: Make) -> None:
    client = make()
    h, source = seeding(client, tmp_path)
    (source / "mine.txt").write_text("mine")
    client.remove(h, delete_files=True)
    assert [p.name for p in source.iterdir()] == ["mine.txt"]


def test_the_port_is_picked_out_of_the_usual_ones() -> None:
    assert {new_port() in PORTS for _ in range(50)} == {True} and PORTS[0] >= 54000


# The options of its settings card -------------------------------------------------------------


def swap(tmp_path: Path, make: Make, folder: Path, data: bytes, **options: Any):
    """One client that has the files, and one with `options` that downloads them from it."""
    has = make("has")
    has.start(has.add(data, str(folder.parent), []))
    wants = make("wants", **options)
    (tmp_path / "final").mkdir(exist_ok=True)
    return has, wants


def whole(client: BuiltinApi, hash: str) -> bool:
    found = client.torrent(hash, with_files=False)
    return found is not None and found.progress == 1 and "UP" in found.state


def public(folder: Path, url: str) -> bytes:
    import torf

    made = torf.Torrent(path=folder, trackers=[url])
    made.generate()
    return bytes(made.dump())


def test_a_download_in_a_folder_apart_moves_once_complete_and_checked(
    tmp_path: Path, make: Make
) -> None:
    folder, final, apart = release(tmp_path / "has-files"), tmp_path / "final", tmp_path / "apart"
    apart.mkdir()
    with tracker() as (url, _):
        data = announced(folder, url)
        _, wants = swap(
            tmp_path,
            make,
            folder,
            data,
            incomplete=True,
            incomplete_path=str(apart),
            recheck_done=True,
            preallocate=True,
        )
        hash = wants.download(data, str(final), [], stopped=True)
        found = wants.torrent(hash)
        assert found is not None and found.save_path == apart
        wants.start(hash)
        until(lambda: (final / folder.name / "0.bin").exists() and whole(wants, hash))
        found = wants.torrent(hash)
        assert found is not None and found.save_path == final
        assert digest(final / folder.name / "1.bin") == digest(folder / "1.bin")
        until(lambda: not list(apart.rglob("*.bin")))


def test_a_download_whose_files_are_there_does_not_use_the_folder_apart(
    tmp_path: Path, make: Make
) -> None:
    folder = release(tmp_path / "final")
    data = make_torrent(folder)
    client = make(incomplete=True, incomplete_path=str(tmp_path / "apart"))
    hash = client.download(data, str(folder.parent), [])
    until(lambda: whole(client, hash))
    found = client.torrent(hash)
    assert found is not None and found.save_path == folder.parent


def test_file_names_to_skip_are_not_downloaded(tmp_path: Path, make: Make) -> None:
    folder = release(tmp_path / "has-files")
    (folder / "Run Me.LNK").write_bytes(b"x" * 5000)
    data = make_torrent(folder)
    client = make(excluded_names="*.lnk\n*.scr")
    hash = client.download(data, str(tmp_path / "final"), [], stopped=True)
    assert {f.name.rsplit("/", 1)[-1]: f.wanted for f in client.file_listing(hash)} == {
        "0.bin": True, "1.bin": True, "Run Me.LNK": False,
    }  # fmt: skip
    # Files already seeded are never touched by it.
    other = release(tmp_path / "seeded")
    (other / "kept.lnk").write_bytes(b"y" * 5000)
    hash = client.add(make_torrent(other), str(other.parent), [])
    assert all(f.wanted for f in client.file_listing(hash))


def test_trackers_are_added_to_public_downloads_only(tmp_path: Path, make: Make) -> None:
    client = make(extra_trackers="http://127.0.0.1:9/more", copy_torrents=str(tmp_path))
    first, second = release(tmp_path / "a"), release(tmp_path / "b")
    data = public(first, "http://127.0.0.1:9/own")
    hash = client.download(data, str(tmp_path / "x"), [], stopped=True)
    urls = [a.url for a in client.announce_entries(hash)]
    assert urls == ["http://127.0.0.1:9/own", "http://127.0.0.1:9/more"]
    assert [p.read_bytes() for p in tmp_path.glob("*.torrent")] == [data]
    # The same torrent from another tracker brings that tracker, and is still refused.
    with pytest.raises(AlreadyInClient):
        client.download(public(first, "http://127.0.0.1:9/other"), "/x", [])
    assert [a.url for a in client.announce_entries(hash)][-1] == "http://127.0.0.1:9/other"

    private = announced(second, "http://127.0.0.1:9/private")
    hash = client.download(private, str(tmp_path / "x"), [], stopped=True)
    with pytest.raises(AlreadyInClient):
        client.download(private.replace(b"9/private", b"9/another"), "/x", [])
    assert [a.url for a in client.announce_entries(hash)] == ["http://127.0.0.1:9/private"]


def test_the_watched_folder(tmp_path: Path, make: Make) -> None:
    watched, folder = tmp_path / "watched", release(tmp_path / "final")
    watched.mkdir()
    client = make(watched=str(watched), save_path=str(folder.parent))
    (watched / "good.torrent").write_bytes(make_torrent(folder))
    (watched / "bad.torrent").write_bytes(b"not one")
    (watched / "notes.txt").write_bytes(b"left alone")
    client.check()
    until(lambda: len(client.torrents()) == 1)
    names = {"good.torrent.added", "bad.torrent.refused", "notes.txt"}
    until(lambda: {p.name for p in watched.iterdir()} == names)
    until(lambda: whole(client, client.torrents()[0].hash))


@pytest.mark.parametrize("then", ["stop", "remove", "trash", "super"])
def test_seeding_limits(tmp_path: Path, make: Make, then: str) -> None:
    folder = release(tmp_path / "files")
    client = make(time_on=True, time=0, ratio_on=True, ratio=5, reached="any", then=then)
    shared: list[str] = []
    client._engine.on_shared = shared.append
    hash = client.add(make_torrent(folder), str(folder.parent), [])
    client.start(hash)
    if then == "remove":
        until(lambda: not client.torrents())
    elif then == "super":
        time.sleep(6)
        assert whole(client, hash)
    else:
        until(lambda: state(client, hash) == "stoppedUP")
        until(lambda: shared == ([hash] if then == "trash" else []))
        if then == "trash":  # still there: the app could not trash it, and is asked again
            client._engine.rest()
            until(lambda: client.torrents() and shared == [hash, hash])
        client.start(hash)  # the owner wants it: it is left alone from now on
        time.sleep(6)
        assert whole(client, hash) and state(client, hash) != "stoppedUP"
    assert (folder / "0.bin").exists()


def test_all_the_seeding_limits_together(tmp_path: Path, make: Make) -> None:
    folder = release(tmp_path / "files")
    client = make(time_on=True, time=0, ratio_on=True, ratio=5, reached="all")
    hash = client.add(make_torrent(folder), str(folder.parent), [])
    client.start(hash)
    time.sleep(7)
    assert state(client, hash) == "stalledUP"


def test_the_queue_gives_each_its_turn_and_can_be_switched_off(tmp_path: Path, make: Make) -> None:
    values: dict[str, Any] = {"queue": True, "active_up": 1, "active_all": 1, "ignore_slow": False}
    client = make(**values)
    hashes = []
    for number in range(3):
        folder = release(tmp_path / str(number), (30000 + number,))
        hashes.append(client.add(make_torrent(folder), str(folder.parent), []))
    client.act_many(hashes, "resume")
    states = lambda: sorted(state(client, h) for h in hashes)  # noqa: E731
    until(lambda: states() == ["queuedUP", "queuedUP", "stalledUP"], 40)
    client.pause(hashes[0])
    until(lambda: state(client, hashes[0]) == "stoppedUP")
    client._engine.change(queue=False)
    until(lambda: states() == ["stalledUP", "stalledUP", "stoppedUP"])


def test_blocked_addresses_stop_a_transfer(tmp_path: Path, make: Make) -> None:
    folder = release(tmp_path / "has-files")
    listed = tmp_path / "list.p2p"
    listed.write_text("# comment\nHome: of this:127.0.0.0-127.0.0.255\nbroken\n")
    with tracker() as (url, asked):
        data = announced(folder, url)
        _, wants = swap(tmp_path, make, folder, data, ip_filter=str(listed))
        hash = wants.download(data, str(tmp_path / "final"), [])
        until(lambda: len({q["port"] for q in asked}) == 2)
        time.sleep(4)
        found = wants.torrent(hash)
        assert found is not None and found.progress == 0
        wants._engine.change(ip_filter="")
        wants.reannounce(hash)  # else at the tracker's next answer
        until(lambda: whole(wants, hash), 40)


def test_reannounce_asks_the_tracker_at_once(tmp_path: Path, make: Make) -> None:
    """Asked by the owner, it does not wait for the tracker's shortest delay."""
    folder = release(tmp_path / "has-files")
    with tracker(every=3600, least=1800) as (url, asked):
        client = make()
        hash = client.add(announced(folder, url), str(folder.parent), [])
        client.start(hash)
        until(lambda: len(asked) == 1)
        time.sleep(2)
        assert len(asked) == 1
        client.reannounce(hash)
        until(lambda: len(asked) == 2, 10)
        assert "event" not in asked[1]


def test_a_c411_torrent_is_known_to_its_tracker_only(tmp_path: Path) -> None:
    """Whatever the settings, and even when its file does not say it is private."""
    import torf

    from torrentlinker import engine_options
    from torrentlinker.torrent_engine import Engine

    assert not any(engine_options.DEFAULTS[name] for name in ("dht", "pex", "lsd"))
    # DHT itself stays off here: it would look for its starting points on the internet.
    every = {"dht": False, "pex": True, "lsd": True, "open_port": False}
    settings = {"address": "127.0.0.1", "port": free_port(), "version": "1", **every}
    folder = release(tmp_path / "has-files")
    made = torf.Torrent(path=folder, private=False, trackers=["http://127.0.0.1:9/announce"])
    made.generate()
    engine = Engine(tmp_path / "engine", engine_options.complete(settings), lambda *_: None)
    try:
        params = engine.lt.load_torrent_buffer(bytes(made.dump()))
        params.save_path = str(folder.parent)
        held = engine._hold(params, tags=set(), category="")
        flags = engine.lt.torrent_flags
        ways = (flags.disable_dht, flags.disable_pex, flags.disable_lsd)
        off = lambda: [bool(held.handle.flags() & way) for way in ways]  # noqa: E731
        until(lambda: off() == [False] * 3)
        engine.do_trackers(held.hash, [["https://tk.c411.tw/announce/key", 0]])
        until(lambda: off() == [True] * 3)
        engine.do_settings({**settings, "pex": False})
        engine.do_settings(settings)
        assert off() == [True] * 3
        engine.do_trackers(held.hash, [["http://127.0.0.1:9/announce", 0]])
        until(lambda: off() == [False] * 3)
    finally:
        engine.close()


def test_speed_limits_and_the_reduced_hours(tmp_path: Path, make: Make) -> None:
    folder = release(tmp_path / "has-files", (600_000,))
    with tracker() as (url, _):
        data = announced(folder, url)
        # On this computer the limit only counts when the home network is limited too.
        slow = {"slow": True, "slow_from": "00:00", "slow_to": "00:00", "slow_down": 20}
        _, wants = swap(tmp_path, make, folder, data, limit_lan=True, **slow)
        hash = wants.download(data, str(tmp_path / "final"), [])
        until(lambda: wants.torrent(hash).progress > 0)  # type: ignore[union-attr]
        time.sleep(3)
        found = wants.torrent(hash)
        assert found is not None and 0 < found.progress < 0.9
        wants._engine.change(slow=False)
        until(lambda: whole(wants, hash), 40)


def test_all_is_suspended_then_only_what_ran_starts_again(tmp_path: Path, make: Make) -> None:
    client = make()
    ran, stopped, chosen = (seeding(client, tmp_path / name)[0] for name in ("a", "b", "c"))
    client.pause(stopped)
    ask = client._engine.ask
    until(lambda: (s := ask("summary"))["active"] == 2 and s["seeds"] == 2)
    ask("suspend", on=True)
    until(lambda: {state(client, h) for h in (ran, stopped, chosen)} == {"stoppedUP"})
    said = ask("summary")
    assert (said["active"], said["suspended"], said["seeds"], said["downloads"]) == (0, 2, 2, 0)
    client.pause(chosen)  # by hand since: it stays stopped
    kill(client)
    assert ask("summary")["suspended"] == 1  # kept, and not started by a restart
    ask("suspend", on=False)
    until(lambda: state(client, ran) == "stalledUP")
    assert {state(client, stopped), state(client, chosen)} == {"stoppedUP"}
    assert ask("summary")["active"] == 1


def test_the_reduced_speed_by_hand(tmp_path: Path, make: Make) -> None:
    client = make(slow_down=20, slow_up=10)
    ask = client._engine.ask
    assert ask("summary")["slow"] is False
    ask("slow", on=True)
    assert ask("summary")["slow"] is True
    kill(client)
    assert ask("summary")["slow"] is True  # the owner's choice is kept
    # The hours of the card say the same, then no longer: they decide again.
    client._engine.change(slow=True, slow_from="00:00", slow_to="00:00")
    assert ask("summary")["slow"] is True
    client._engine.change(slow=False)
    assert ask("summary")["slow"] is False


def test_anonymous_mode_hides_its_name_except_from_private_trackers(
    tmp_path: Path, make: Make
) -> None:
    one, two = release(tmp_path / "one"), release(tmp_path / "two")
    with tracker() as (url, asked):
        client = make(anonymous=True)
        client.start(client.add(public(one, url), str(one.parent), []))
        until(lambda: asked)
        assert "TorrentLinker" not in asked[0]["agent"]
        assert not asked[0]["peer_id"].startswith("-TK")
        client.start(client.add(announced(two, url), str(two.parent), []))
        until(lambda: asked[-1]["info_hash"] != asked[0]["info_hash"])
        # libtorrent always tells them which client this is.
        assert asked[-1]["agent"].startswith("TorrentLinker/")


def test_every_option_reaches_libtorrent() -> None:
    """A name libtorrent does not know would be ignored without a word."""
    import libtorrent as lt

    from torrentlinker import engine_options

    changed = {
        name: (sorted(engine_options.WORDS[name])[0] if name in engine_options.WORDS else value)
        for name, value in engine_options.ADVANCED.items()
    }
    asked = engine_options.libtorrent_settings(engine_options.complete({"advanced": changed}))
    session = lt.session({"listen_interfaces": "127.0.0.1:0", "alert_mask": 0, **asked})
    applied = session.get_settings()
    assert {k: applied.get(k) for k in asked} == {
        k: int(v) if isinstance(applied.get(k), int) else v for k, v in asked.items()
    }


# Moved in from another client ------------------------------------------------------------------


def taken(client: BuiltinApi, folder: Path, data: bytes, *, quick: bool = True, **more: Any) -> str:
    meta = read_torrent(data)
    names = more.pop("names", list(meta.files))
    wanted = more.pop("wanted", [True] * len(names))
    files = [
        TorrentFile(i, name, size, on)
        for i, (name, size, on) in enumerate(zip(names, meta.files.values(), wanted, strict=True))
    ]
    old = Torrent(meta.infohash, meta.name, folder, **more)
    client.take(data, str(folder), files, more.pop("trackers", []), old, quick=quick)
    until(lambda: not state(client, meta.infohash).startswith("checking"))
    return meta.infohash


@pytest.mark.parametrize("quick", [True, False])
def test_a_torrent_taken_over_keeps_what_was_counted(
    tmp_path: Path, make: Make, quick: bool
) -> None:
    folder = release(tmp_path)
    data = make_torrent(folder)
    (folder / "0.bin").rename(folder / "My name.bin")
    client = make()
    hash = taken(
        client,
        tmp_path,
        data,
        quick=quick,
        names=["Some.Release/My name.bin", "Some.Release/1.bin"],
        tags=frozenset({"mine"}),
        category="films",
        uploaded=360000,
        downloaded=120000,
        seeding_time=86400 * 30,
        added_at=1_700_000_000,
        completed_at=1_700_000_500,
    )
    assert state(client, hash) == "stoppedUP"
    client.start(hash)
    until(lambda: state(client, hash) == "stalledUP")
    for again in (False, True):
        if again:
            client._engine.rest()  # as when the app stops
            until(lambda: state(client, hash) == "stalledUP")
        found = client.torrent(hash)
        assert found is not None and found.is_seeding and found.progress == 1
        assert found.uploaded == 360000 and found.ratio == 3
        assert found.added_at == 1_700_000_000 and found.completed_at == 1_700_000_500
        assert found.seeding_time >= 86400 * 30
        assert found.tags == {"mine"} and found.category == "films"
        assert set(found.files) == {"Some.Release/My name.bin", "Some.Release/1.bin"}


def test_a_torrent_taken_over_is_written_down_at_once(tmp_path: Path, make: Make) -> None:
    """Cut off before libtorrent has said anything, it still knows its files' names and counts."""
    folder = release(tmp_path)
    data = make_torrent(folder)
    (folder / "0.bin").rename(folder / "My name.bin")
    client = make()
    hash = read_torrent(data).infohash
    old = Torrent(hash, "Some.Release", tmp_path, uploaded=360000, downloaded=120000, added_at=17)
    files = [
        TorrentFile(0, "Some.Release/My name.bin", 70000),
        TorrentFile(1, "Some.Release/1.bin", 50000),
    ]
    client.take(data, str(tmp_path), files, [], old, quick=True)
    kill(client)
    until(lambda: state(client, hash) == "stoppedUP")
    found = client.torrent(hash)
    assert found is not None and found.uploaded == 360000 and found.added_at == 17
    assert set(found.files) == {"Some.Release/My name.bin", "Some.Release/1.bin"}


def test_what_is_saved_while_it_looks_for_its_files_is_not_lost(tmp_path: Path) -> None:
    """libtorrent's answer may come before the files were looked for: it is asked again."""
    from types import SimpleNamespace

    from torrentlinker.torrent_engine import Engine

    asked: list[int] = []
    handle = SimpleNamespace(
        save_resume_data=asked.append, status=lambda: SimpleNamespace(is_finished=False)
    )
    held: Any = SimpleNamespace(
        handle=handle, loading=True, missing=False, unsaved=False, running=False, final="", dirty=1
    )
    engine: Any = object.__new__(Engine)
    engine.saving, engine._of, engine._refresh = 1, lambda _: held, lambda _: None
    engine._on_save_resume_data(SimpleNamespace())
    engine._on_torrent_checked(SimpleNamespace())
    assert asked == [0] and not held.unsaved and not held.loading


@pytest.mark.parametrize("restarted", [False, True])
def test_a_damaged_piece_is_never_sent_nor_written_over(
    tmp_path: Path, make: Make, restarted: bool
) -> None:
    folder = release(tmp_path / "mine", (3_000_000,))
    file = folder / "0.bin"
    good = file.read_bytes()
    with tracker() as (url, asked):
        data = announced(folder, url)
        bad = bytearray(good)
        bad[1_500_000] ^= 255
        file.write_bytes(bad)
        told: list[str] = []
        first, second = make("a"), make("b")
        first._engine.on_damaged = lambda hash, name: told.append(name)
        hash = taken(first, tmp_path / "mine", data)
        if restarted:
            first._engine.rest()
        first.start(hash)
        until(lambda: state(first, hash) in ("stalledUP", "uploading"))
        second.download(data, str(tmp_path / "got"), [])
        until(lambda: state(first, hash) == "error")
        time.sleep(3)
        length = read_torrent(data).piece_length
        start = 1_500_000 // length * length
        copy = tmp_path / "got/Some.Release/0.bin"
        got = copy.read_bytes()[start : start + length] if copy.exists() else b""
        assert not got.strip(b"\0")  # the damaged piece did not leave
        assert not whole(second, hash)
        second._engine.rest()  # one connection per address: this one would take its place
        assert file.read_bytes() == bad
        assert state(first, hash) == "error" and told == ["Some.Release"]
        assert "completed" not in {q.get("event") for q in asked if q["port"] == asked[0]["port"]}
        # The owner starts it again: it takes the damaged piece from somebody who has it.
        third = make("c")
        whole_copy = tmp_path / "other/Some.Release"
        whole_copy.mkdir(parents=True)
        (whole_copy / "0.bin").write_bytes(good)
        third.start(taken(third, tmp_path / "other", data, quick=False))
        first.start(hash)
        until(lambda: whole(first, hash), 40)
        assert file.read_bytes() == good


def test_a_torrent_sent_whole_becomes_an_ordinary_one(tmp_path: Path, make: Make) -> None:
    folder = release(tmp_path / "mine", (900_000,))
    with tracker() as (url, _):
        data = announced(folder, url)
        first, second = make("a"), make("b")
        hash = taken(first, tmp_path / "mine", data)
        first.start(hash)
        second.download(data, str(tmp_path / "got"), [])
        until(lambda: whole(second, hash), 40)
        kept = tmp_path / "a/torrents.sqlite"
        time.sleep(1.5)
        first._engine.rest()
        with closing(sqlite3.connect(kept)) as db:
            assert db.execute("SELECT trusted FROM torrent").fetchone() == (0,)
        until(lambda: state(first, hash) in ("stalledUP", "uploading"))


def test_a_full_check_finds_the_damage_first(tmp_path: Path, make: Make) -> None:
    folder = release(tmp_path)
    data = make_torrent(folder)
    file = folder / "0.bin"
    file.write_bytes(bytes(70000))
    client = make()
    hash = taken(client, tmp_path, data, quick=False)
    assert client.torrent(hash).progress < 1  # type: ignore[union-attr]
    assert file.read_bytes() == bytes(70000)


def test_a_check_of_a_moved_torrent_does_not_download_over_its_files(
    tmp_path: Path, make: Make
) -> None:
    folder = release(tmp_path)
    data = make_torrent(folder)
    client = make()
    hash = taken(client, tmp_path, data)
    client.start(hash)
    until(lambda: state(client, hash) == "stalledUP")
    (folder / "0.bin").write_bytes(bytes(70000))
    client.recheck(hash)
    until(lambda: state(client, hash) == "error")


def test_files_never_wanted_stay_unwanted(tmp_path: Path, make: Make) -> None:
    folder = release(tmp_path, (70000, 50000, 90000))
    data = make_torrent(folder)
    (folder / "2.bin").unlink()
    client = make()
    hash = taken(client, tmp_path, data, wanted=[True, True, False])
    found = client.torrent(hash)
    assert found is not None and state(client, hash) in ("stoppedUP", "stoppedDL")
    assert [f.wanted for f in client.file_listing(hash)] == [True, True, False]
    assert not (folder / "2.bin").exists()


def test_what_a_move_refuses(tmp_path: Path, make: Make) -> None:
    folder = release(tmp_path)
    data = make_torrent(folder)
    client = make()
    old = Torrent(read_torrent(data).infohash, "x", tmp_path)
    for files in (
        [TorrentFile(0, "a", 70000)],
        [TorrentFile(0, "a", 70000), TorrentFile(1, "b", 1)],
        [TorrentFile(0, "../a", 70000), TorrentFile(1, "b", 50000)],
    ):
        with pytest.raises(BuiltinClientError):
            client.take(data, str(tmp_path), files, [], old, quick=True)
    assert client.torrents() == []
    taken(client, tmp_path, data)
    with pytest.raises(AlreadyInClient):
        taken(client, tmp_path, data)


def test_a_seeding_limit_already_passed_does_not_end_a_moved_torrent(
    tmp_path: Path, make: Make
) -> None:
    folder = release(tmp_path)
    client = make(ratio_on=True, ratio=1.0, then="remove")
    hash = taken(client, tmp_path, make_torrent(folder), uploaded=10**9, downloaded=120000)
    client.start(hash)
    time.sleep(7)  # the limits are looked at every 5 s
    assert state(client, hash) == "stalledUP" and (folder / "0.bin").exists()


def test_an_older_list_of_torrents_is_read(tmp_path: Path, make: Make) -> None:
    client = make()
    hash, _ = seeding(client, tmp_path)
    client._engine.rest()
    with closing(sqlite3.connect(tmp_path / "client/torrents.sqlite")) as db, db:
        db.execute("ALTER TABLE torrent DROP COLUMN trusted")
    until(lambda: state(client, hash) == "stalledUP")
