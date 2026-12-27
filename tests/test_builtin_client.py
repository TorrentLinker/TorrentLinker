"""The built-in Torrent Client, with real transfers that never leave this computer.

It passes the same scenarios as the other clients' integration tests. Skipped when libtorrent is
not installed.
"""

import os
import shutil
import signal
import socket
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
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
from torrentlinker.domain import ItemState, LibraryFolder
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
            "private_only": True,
            "open_port": False,
            **settings,
        }
        engine = EngineProcess(tmp_path / name, lambda: values)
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
def tracker() -> Iterator[tuple[str, list[dict[str, str]]]]:
    """A tracker on this computer: it says who else announced the same torrent."""
    asked: list[dict[str, str]] = []

    class Answer(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            query = {
                k: v[0] for k, v in parse_qs(urlsplit(self.path).query, encoding="latin-1").items()
            }
            asked.append({**query, "agent": self.headers["User-Agent"]})
            ports = {q["port"] for q in asked if q["info_hash"] == query["info_hash"]}
            peers = b"".join(
                b"\x7f\x00\x00\x01" + int(p).to_bytes(2, "big") for p in ports - {query["port"]}
            )
            body = b"d8:intervali2e12:min intervali1e5:peers%d:%se" % (len(peers), peers)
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
        assert until(lambda: other.torrent(h).downloaded) >= 3_500_000  # type: ignore[union-attr]
        assert done.tags == {"films"}
        assert done.completed_at and done.size == 3_500_000
        assert set(other.piece_states(h)) == {2}
        for name in ("0.bin", "1.bin"):
            assert digest(tmp_path / "got" / source.name / name) == digest(source / name)
        assert until(lambda: seeder.torrent(h).uploaded) >= 3_500_000  # type: ignore[union-attr]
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
