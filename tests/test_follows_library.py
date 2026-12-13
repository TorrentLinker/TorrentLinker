"""Each followed title keeps its library (#247)."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest

from tests.test_follows import DUNE, follow, world  # noqa: F401
from tests.test_ranger import World
from torrentlinker.auto_tidy import AutoTidy
from torrentlinker.domain import ContentKind, LibraryFolder, Torrent

RELEASE = "Gourou.2026.FRENCH.720p.WEB.H265-TyHD"
SERIES = "Bluey.S01E01.FRENCH.1080p.WEB.H264-GRP"


def shared_downloads(tmp_path: Path, name: str, size: int = 10):
    """A Download Folder holding one finished release, with Ranger's libraries around it."""
    w = World(tmp_path)
    downloads = w.root / "Downloads"
    release = downloads / name
    release.mkdir(parents=True)
    (release / f"{name}.mkv").write_bytes(b"g" * size)
    w.board.download_folders = lambda: [downloads]
    w.organise()
    w.board.set_role(str(downloads), "prov")
    return w, downloads, release


def finish(w, tidy, downloads, release, infohash):
    torrent = Torrent(
        infohash, release.name, downloads, state="uploading", progress=0.4,
        files={f"{release.name}/{release.name}.mkv": 10},
    )  # fmt: skip
    roots = w.board.auto_roots()
    assert tidy.tick("c", [torrent], roots) == []
    assert tidy.tick("c", [replace(torrent, progress=1.0)], roots) == ["queued"]


def tv_libraries(w: World) -> dict[str, Path]:
    found = {}
    for name in ("kids", "anime", "adult"):
        folder = w.root / "TV" / name
        folder.mkdir(parents=True)
        w.libraries.append(LibraryFolder(folder, kind=ContentKind.SERIES))
        w.board.set_role(str(folder), "lib", name)
        found[name] = folder
    w.board.scan()
    return found


def tidy_with(w, kept=None):
    queued: list = []
    tidy = AutoTidy(
        w.data,
        lambda label, actor, rows: queued.append(rows),
        release_media=lambda client, key: {"tmdbId": "1", "tmdbType": "tv"},
        kept_library=kept,
    )
    return tidy, queued


def test_a_follow_remembers_its_library_and_auto_forgets_it(world):  # noqa: F811
    library = str(world.films)
    world.follows.libraries = lambda: [{"path": library}]
    assert world.follows.settings()["keep_library"] is False
    world.follows.set_settings({"keep_library": True})
    made = follow(world, library=library)
    assert made["keep_library"] is True  # a new follow starts from the setting
    assert world.follows.kept_library(world.hash, {}) == ""  # no release sent yet
    row = {"id": made["id"]}
    sent = json.dumps({"hash": world.hash})
    world.follows._write(row["id"], {"sent": sent})
    assert world.follows.kept_library(world.hash.upper(), {}) == library
    assert world.follows.kept_library("f" * 40, {}) == ""  # never guessed
    assert world.follows.kept_library("f" * 40, {"tmdbId": DUNE, "tmdbType": "movie"}) == library
    world.browser.patch(f"/api/follows/{row['id']}", json={"library": "auto"})
    assert world.follows.kept_library(world.hash, {}) == ""
    world.follows.remember_library("film", DUNE, library)
    world.browser.patch(f"/api/follows/{row['id']}", json={"keep_library": False})
    assert world.follows.kept_library(world.hash, {}) == ""  # the follow's switch is off


def test_a_follows_own_switch_overrides_the_setting(world):  # noqa: F811
    library = str(world.films)
    world.follows.libraries = lambda: [{"path": library}]
    made = follow(world, library=library)
    assert made["keep_library"] is False
    world.follows._write(made["id"], {"sent": json.dumps({"hash": world.hash})})
    assert world.follows.kept_library(world.hash, {}) == ""
    world.browser.patch(f"/api/follows/{made['id']}", json={"keep_library": True})
    assert world.follows.kept_library(world.hash, {}) == library  # on for this follow only
    world.follows.set_settings({"keep_library": True})
    world.browser.patch(f"/api/follows/{made['id']}", json={"keep_library": False})
    assert world.follows.kept_library(world.hash, {}) == ""  # off for this follow only
    # A title found by TMDb id has no follow: the setting stays its default.
    assert world.follows.kept_library("f" * 40, {"tmdbId": DUNE, "tmdbType": "movie"}) == library
    world.follows.set_settings({"keep_library": False})
    assert world.follows.kept_library("f" * 40, {"tmdbId": DUNE, "tmdbType": "movie"}) == ""


def test_switch_off_routes_by_kind_and_placement_rule(tmp_path):
    w, downloads, release = shared_downloads(tmp_path, SERIES)
    libraries = tv_libraries(w)
    tidy, queued = tidy_with(w, kept=lambda infohash, media: "")
    finish(w, tidy, downloads, release, "a" * 40)
    assert "keep" not in queued[0][0]
    w.queue.enqueue("Ranger", "Rangement automatique", queued[0])
    landed = [p for p in [w.series, *libraries.values()] if (p / "Bluey").exists()]
    assert len(landed) == 1


@pytest.mark.parametrize("name", ["kids", "anime", "adult"])
def test_a_series_title_keeps_its_library_in_a_shared_category_folder(tmp_path, name):
    w, downloads, release = shared_downloads(tmp_path, SERIES)
    libraries = tv_libraries(w)
    memory = {("series", "1"): str(libraries[name])}

    def kept(infohash, media):
        kind = {"tv": "series", "movie": "film"}[media["tmdbType"]]
        return memory.get((kind, str(media["tmdbId"])), "")

    tidy, queued = tidy_with(w, kept=kept)
    finish(w, tidy, downloads, release, "a" * 40)
    assert queued[0][0]["keep"] == str(libraries[name])
    w.queue.enqueue("Ranger", "Rangement automatique", queued[0])
    assert (libraries[name] / "Bluey").exists()
    assert not any((p / "Bluey").exists() for k, p in libraries.items() if k != name)


def test_a_title_with_no_remembered_library_falls_back_to_routing(tmp_path):
    w, downloads, release = shared_downloads(tmp_path, RELEASE)
    tidy, queued = tidy_with(w, kept=lambda infohash, media: "")
    finish(w, tidy, downloads, release, "b" * 40)
    w.queue.enqueue("Ranger", "Rangement automatique", queued[0])
    assert (w.films / "Gourou (2026)" / "Gourou (2026).mkv").exists()


def test_a_kept_library_that_is_no_longer_organised_falls_back(tmp_path):
    w, downloads, release = shared_downloads(tmp_path, RELEASE)
    tidy, queued = tidy_with(w, kept=lambda infohash, media: str(w.root / "Gone"))
    finish(w, tidy, downloads, release, "b" * 40)
    w.queue.enqueue("Ranger", "Rangement automatique", queued[0])
    assert (w.films / "Gourou (2026)" / "Gourou (2026).mkv").exists()


def test_a_kept_library_still_needs_room_and_is_never_swapped_for_another(tmp_path):
    w, downloads, release = shared_downloads(tmp_path, SERIES)
    libraries = tv_libraries(w)
    item = next(i for i in w.board.items(str(downloads)) if i.path == str(release))

    def cards(kids_room: int):
        rooms = {"kids": kids_room, "anime": 10**9, "adult": 10**9}
        return [
            {"id": n, "name": n, "roots": [str(p)], "usable": rooms[n], "writable": True}
            for n, p in libraries.items()
        ]

    kids = str(libraries["kids"])
    full = w.board.route(str(downloads), item, cards(0), keep=kids)
    assert full["lib"] is None and full["why"] == "no-room"  # waits, never lands elsewhere
    roomy = w.board.route(str(downloads), item, cards(10**6), keep=kids)
    assert roomy["lib"]["path"] == kids
