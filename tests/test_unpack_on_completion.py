"""Unpack on completion (#261): an archive release is unpacked next to itself, the archive
keeps seeding and the unpacked copy is ranged by Auto. Fake clients only."""

from __future__ import annotations

import zipfile
from dataclasses import replace
from pathlib import Path

import pytest

from tests.test_ranger import World
from torrentlinker.auto_tidy import AutoTidy
from torrentlinker.domain import Torrent


@pytest.fixture
def world(tmp_path: Path) -> World:
    return World(tmp_path)


RELEASE = "Gourou.2026.FRENCH.1080p.WEB.H265-TyHD"


def _downloads(world: World, *, archive: bytes | None = None) -> tuple[Path, Torrent]:
    downloads = world.root / "Downloads"
    release = downloads / RELEASE
    release.mkdir(parents=True)
    path = release / f"{RELEASE}.zip"
    if archive is None:
        with zipfile.ZipFile(path, "w") as z:
            z.writestr(f"{RELEASE}.mkv", b"g" * 40)
    else:
        path.write_bytes(archive)
    (release / f"{RELEASE}.nfo").write_bytes(b"n")
    world.board.download_folders = lambda: [downloads]
    world.organise()
    world.board.set_role(str(downloads), "prov")
    files = {f"{RELEASE}/{p.name}": p.stat().st_size for p in release.iterdir()}
    torrent = Torrent("e" * 40, RELEASE, downloads, files, progress=0.3, state="downloading")
    return downloads, torrent


def _complete(
    world: World, on: bool, torrent: Torrent, background: bool = False
) -> tuple[list, list[str]]:
    queued: list = []
    tidy = AutoTidy(
        world.data,
        lambda label, actor, rows: queued.append(rows),
        unpack_on_completion=lambda: on,
        background=background,
    )
    roots = world.board.auto_roots()
    tidy.tick("c", [torrent], roots)
    states = tidy.tick("c", [replace(torrent, progress=1.0, state="uploading")], roots)
    return queued, states


def test_the_switch_is_off_by_default_and_archives_are_left_alone(world):
    assert world.storage.unpack_on_completion() is False
    downloads, torrent = _downloads(world)
    queued, states = _complete(world, False, torrent)
    assert states == ["skipped"] and queued == []
    assert sorted(p.name for p in (downloads / RELEASE).iterdir()) == [
        f"{RELEASE}.nfo",
        f"{RELEASE}.zip",
    ]


def test_a_zip_release_is_unpacked_next_to_the_archive_and_the_copy_is_ranged(world):
    downloads, torrent = _downloads(world)
    world.storage.set_unpack_on_completion(True)
    assert world.storage.unpack_on_completion() is True

    queued, states = _complete(world, world.storage.unpack_on_completion(), torrent)

    unpacked = downloads / RELEASE / RELEASE  # a new folder beside the archive
    assert states == ["queued"] and (unpacked / f"{RELEASE}.mkv").read_bytes() == b"g" * 40
    assert (downloads / RELEASE / f"{RELEASE}.zip").exists()  # the torrent keeps seeding it
    (rows,) = queued
    assert rows[0]["top"] == str(unpacked) and rows[0]["kind"] == "film"
    assert "pack_members" not in rows[0]  # the copy is no torrent's content
    world.queue.enqueue("Ranger", "Rangement automatique", rows)
    assert (world.films / "Gourou (2026)" / "Gourou (2026).mkv").exists()
    assert (downloads / RELEASE / f"{RELEASE}.zip").exists()


def test_nothing_is_overwritten_and_a_failed_unpack_leaves_the_archive_untouched(world):
    downloads, torrent = _downloads(world)
    existing = downloads / RELEASE / RELEASE
    existing.mkdir()
    (existing / "keep.txt").write_bytes(b"mine")

    queued, states = _complete(world, True, torrent)

    assert states == ["failed"] and queued == []
    assert (existing / "keep.txt").read_bytes() == b"mine" and len(list(existing.iterdir())) == 1
    detail = _results(world)[0]["detail"]
    assert "existe déjà" in detail and "l'archive est intacte" in detail
    assert _results(world)[0]["name"] == torrent.name  # each row names its release (#262)


def test_a_corrupt_archive_says_why_and_nothing_is_left_behind(world):
    downloads, torrent = _downloads(world, archive=b"not a zip")

    queued, states = _complete(world, True, torrent)

    assert states == ["failed"] and queued == []
    assert sorted(p.name for p in (downloads / RELEASE).iterdir()) == [
        f"{RELEASE}.nfo",
        f"{RELEASE}.zip",
    ]
    assert "Non dépaqueté" in _results(world)[0]["detail"]


def test_a_rar_without_its_tools_says_why(world, monkeypatch):
    downloads, torrent = _downloads(world)
    torrent = replace(
        torrent, files={f"{RELEASE}/{RELEASE}.part01.rar": 10, f"{RELEASE}/{RELEASE}.part02.rar": 9}
    )
    (downloads / RELEASE / f"{RELEASE}.part01.rar").write_bytes(b"Rar!" + b"0" * 6)
    monkeypatch.setattr("torrentlinker.archives._tool", lambda name: None)

    queued, states = _complete(world, True, torrent)

    assert states == ["failed"] and queued == []
    assert "7-Zip est nécessaire" in _results(world)[0]["detail"]


def test_only_the_first_rar_volume_is_the_archive():
    t = Torrent("a" * 40, "x", Path("/d"), {"x/a.part02.rar": 1, "x/a.part01.rar": 1, "x/a.nfo": 1})
    assert AutoTidy._archive(t) == Path("x/a.part01.rar")
    two = Torrent("b" * 40, "x", Path("/d"), {"x/a.zip": 1, "x/b.zip": 1})
    assert AutoTidy._archive(two) is None  # which one is not for the app to guess


def _results(world: World, tidy: AutoTidy | None = None) -> list[dict]:
    tidy = tidy or AutoTidy(world.data, lambda *a: None)
    return tidy.results()


def test_the_loop_returns_at_once_while_an_unpack_runs_then_the_copy_is_ranged(world, monkeypatch):
    import threading

    gate, started = threading.Event(), threading.Event()
    from torrentlinker import auto_tidy

    real = auto_tidy.unpack

    def slow(target):
        started.set()
        gate.wait(10)
        return real(target)

    monkeypatch.setattr(auto_tidy, "unpack", slow)
    downloads, torrent = _downloads(world)
    queued: list = []
    tidy = AutoTidy(
        world.data,
        lambda label, actor, rows: queued.append(rows),
        unpack_on_completion=lambda: True,
    )
    roots = world.board.auto_roots()
    tidy.tick("c", [torrent], roots)
    done = replace(torrent, progress=1.0, state="uploading")
    assert tidy.tick("c", [done], roots) == ["unpacking"]  # the loop is not held
    assert started.wait(5) and queued == []
    assert tidy.tick("c", [done], roots) == ["unpacking"]  # not queued a second time
    gate.set()
    tidy.wait()
    assert len(queued) == 1 and queued[0][0]["top"].endswith(RELEASE + "/" + RELEASE)
    assert _results(world, tidy)[0]["state"] == "queued"
    tidy.close()


def test_a_finished_download_is_announced_for_the_webhooks(world):
    _, torrent = _downloads(world)
    told: list[tuple] = []
    tidy = AutoTidy(
        world.data,
        lambda *a: None,
        unpack_on_completion=lambda: True,
        background=False,
        completed=lambda name, state, detail: told.append((name, state)),
    )
    roots = world.board.auto_roots()
    tidy.tick("c", [torrent], roots)
    tidy.tick("c", [replace(torrent, progress=1.0, state="uploading")], roots)
    assert told == [(RELEASE, "queued")]


def test_a_fast_archive_finishing_between_polls_is_unpacked_once(world):
    downloads, torrent = _downloads(world)
    done = replace(torrent, progress=1.0, state="uploading", downloaded=torrent.total_size)
    old = replace(done, hash="a" * 40)
    roots = [downloads]
    queued: list = []
    tidy = AutoTidy(
        world.data,
        lambda *args: queued.append(args),
        unpack_on_completion=lambda: True,
        background=False,
    )
    try:
        # The existing completed archive is already seeding when Auto starts.
        assert tidy.tick("default", [old], roots) == []
        assert tidy.tick("default", [old, done], roots) == ["queued"]
        assert tidy.tick("default", [old, done], roots) == []
        assert [row["hash"] for row in tidy.results()] == [done.hash]
        assert len(queued) == 1
        assert (downloads / RELEASE / RELEASE / f"{RELEASE}.mkv").read_bytes() == b"g" * 40
    finally:
        tidy.close()


def test_fast_archive_retries_file_lookup_after_a_temporary_failure(world):
    downloads, torrent = _downloads(world)
    done = replace(
        torrent, progress=1.0, state="uploading", downloaded=torrent.total_size, files={}
    )
    roots = [downloads]

    def unavailable(_hash):
        raise ConnectionError("client restarting")

    tidy = AutoTidy(
        world.data, lambda *args: None, unpack_on_completion=lambda: True, background=False
    )
    try:
        assert tidy.tick("default", [], roots) == []
        assert tidy.tick("default", [done], roots, unavailable) == []
        assert tidy.tick("default", [done], roots, lambda _: torrent.files) == ["queued"]
    finally:
        tidy.close()


@pytest.mark.parametrize(
    "reason", ["outside", "new-root", "disabled", "mixed", "existing-data", "unknown-bytes", "twin"]
)
def test_a_fast_completion_only_unpacks_a_new_archive_in_a_watched_folder(world, reason):
    downloads, torrent = _downloads(world)
    done = replace(torrent, progress=1.0, state="uploading", downloaded=torrent.total_size)
    roots = [downloads]
    tidy = AutoTidy(
        world.data, lambda *args: None, unpack_on_completion=lambda: True, background=False
    )
    try:
        if reason == "outside":
            tidy.tick("default", [replace(done, save_path=downloads.parent)], roots)
        else:
            tidy.tick(
                "default", [], [downloads.parent / "other"] if reason == "new-root" else roots
            )
        if reason == "disabled":
            tidy.retain_archive_polls(set())
        elif reason == "mixed":
            done = replace(done, files={**done.files, "trailer.mkv": 42})
        elif reason == "existing-data":
            done = replace(done, downloaded=0)
        elif reason == "unknown-bytes":
            done = replace(done, downloaded=None)
        elif reason == "twin":
            done = replace(done, tags=frozenset({"cross-seed"}))
        assert tidy.tick("default", [done], roots) == []
        assert tidy.results() == []
        assert not (downloads / RELEASE / RELEASE).exists()
    finally:
        tidy.close()


def test_rechecking_existing_archive_pieces_is_not_a_download(world):
    downloads, torrent = _downloads(world)
    tidy = AutoTidy(
        world.data, lambda *args: None, unpack_on_completion=lambda: True, background=False
    )
    try:
        # The client hashes existing data before it starts a cross-seed twin.
        checking = replace(torrent, state="checkingDL", progress=0.0, downloaded=0)
        done = replace(
            torrent, state="uploading", progress=1.0, downloaded=0, tags=frozenset({"cross-seed"})
        )
        assert tidy.tick("default", [checking], [downloads]) == []
        assert tidy.tick("default", [done], [downloads]) == []
        assert tidy.results() == []
    finally:
        tidy.close()


@pytest.mark.parametrize("initial", ["stoppedDL", "queuedDL"])
def test_a_queued_archive_becoming_complete_without_a_transfer_is_left_seeding(world, initial):
    downloads, torrent = _downloads(world)
    roots = [downloads]
    tidy = AutoTidy(
        world.data, lambda *args: None, unpack_on_completion=lambda: True, background=False
    )
    calls = []

    def files(infohash):
        calls.append(infohash)
        return torrent.files

    try:
        # The client API used by poll omits file lists until a completed hash needs them.
        for state in (initial, "checkingDL", "uploading", "uploading"):
            snapshot = replace(
                torrent,
                files={},
                progress=1.0 if state == "uploading" else 0,
                state=state,
                downloaded=0,
            )
            assert tidy.tick("default", [snapshot], roots, files) == []
        assert len(calls) <= 1  # stop requesting this unchanged seed's file list
        assert tidy.results() == []
        assert (downloads / RELEASE / f"{RELEASE}.zip").is_file()
        assert not (downloads / RELEASE / RELEASE).exists()
    finally:
        tidy.close()


def test_unpack_guard_preserves_normal_ranging_for_an_observed_film(world):
    downloads, torrent = _downloads(world)
    movie = downloads / RELEASE / (RELEASE + ".mkv")
    movie.write_bytes(b"movie")
    observed = replace(
        torrent,
        files={str(movie.relative_to(downloads)): movie.stat().st_size},
        progress=0,
        state="queuedDL",
        downloaded=0,
    )
    queued = []
    tidy = AutoTidy(
        world.data,
        lambda *args: queued.append(args),
        unpack_on_completion=lambda: True,
        background=False,
    )
    try:
        assert tidy.tick("default", [observed], [downloads]) == []
        done = replace(observed, progress=1.0, state="uploading")
        assert tidy.tick("default", [done], [downloads]) == ["queued"]
        assert len(queued) == 1
    finally:
        tidy.close()
