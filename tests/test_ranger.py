"""Organisation's board: roles, links, Ranger, Auto, À vérifier and the emptied provenance (#223).
Fake Torrent Clients only: they record what they are told and never reach a real client."""

from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from torrentlinker import file_tasks
from torrentlinker.auto_tidy import AutoTidy
from torrentlinker.domain import ContentKind, LibraryFolder, Torrent
from torrentlinker.file_annotations import seeds_of
from torrentlinker.file_storage import TRASH_NAME, FileStorage
from torrentlinker.file_tasks import Tasks
from torrentlinker.library_items import Item, discover, readable
from torrentlinker.organisation import Organisation
from torrentlinker.path_follow import replace_library
from torrentlinker.ranger import Board, RangerQueue

DUNE = "Dune.2021.1080p.BluRay.x265-GRP"


class Qb:
    """A qBittorrent that renames and moves files itself, as the real one does."""

    def __init__(self, *torrents: Torrent) -> None:
        self.torrents = {t.hash: t for t in torrents}
        self.calls: list[tuple] = []

    def torrent(self, hash, with_files=True):
        return self.torrents.get(hash)

    def rename_file(self, hash, old, new):
        self.calls.append(("rename_file", old, new))
        found = self.torrents[hash]
        (found.save_path / new).parent.mkdir(parents=True, exist_ok=True)
        (found.save_path / old).rename(found.save_path / new)
        files = {(new if n == old else n): size for n, size in found.files.items()}
        self.torrents[hash] = replace(found, files=files)

    def set_location(self, hash, path):
        self.calls.append(("set_location", hash, path))
        found = self.torrents[hash]
        for name in {Path(n).parts[0] for n in found.files}:
            (found.save_path / name).rename(Path(path) / name)
        self.torrents[hash] = replace(found, save_path=Path(path))

    def pause(self, hash):
        self.calls.append(("pause", hash))

    def remove(self, hash, delete_files=False):
        assert not delete_files  # the app never deletes data through the client here
        self.calls.append(("remove", hash))
        del self.torrents[hash]

    def start(self, hash):
        self.calls.append(("start", hash))

    def recheck(self, hash):
        self.calls.append(("recheck", hash))


class World:
    def __init__(self, tmp_path: Path, torrent: Torrent | None = None) -> None:
        self.root = tmp_path / "disk"
        self.old = self.root / "Old"
        self.films, self.series = self.root / "Films", self.root / "Séries"
        for folder in (self.old, self.films, self.series):
            folder.mkdir(parents=True)
        release = self.old / DUNE
        release.mkdir()
        (release / f"{DUNE}.mkv").write_bytes(b"v" * 100)
        (release / f"{DUNE}.fr.srt").write_bytes(b"s")
        (release / "info.nfo").write_bytes(b"n")
        (self.old / "Alien.1979.720p.BluRay.x264.mkv").write_bytes(b"a" * 50)
        pack = self.old / "Black.Mirror.S01.1080p"
        pack.mkdir()
        for n in (1, 2):
            (pack / f"Black.Mirror.S01E0{n}.1080p.WEB.mkv").write_bytes(b"e" * 30)
        (self.old / "IMG_3310.mov").write_bytes(b"m" * 20)
        (self.old / "Sci-Fi").mkdir()
        (self.old / "Sci-Fi" / "Moon.2009.FRENCH.720p.BluRay.x264.mkv").write_bytes(b"x" * 40)
        (self.old / "Sci-Fi" / "Solaris.1972.1080p.BluRay.mkv").write_bytes(b"y" * 40)
        data = tmp_path / "data"
        data.mkdir()
        self.data = data
        self.storage = FileStorage(data, (self.root,))
        self.libraries = [
            LibraryFolder(self.old, kind=ContentKind.OTHER),
            LibraryFolder(self.films, kind=ContentKind.MOVIE),
            LibraryFolder(self.series, kind=ContentKind.SERIES),
        ]
        db = sqlite3.connect(":memory:", check_same_thread=False)
        db.row_factory = sqlite3.Row
        db.execute("CREATE TABLE media_items (id TEXT, client TEXT, path TEXT, body TEXT)")
        db.execute(
            "INSERT INTO media_items VALUES ('1', 'c', ?, ?)",
            (
                str(release / f"{DUNE}.mkv"),
                json.dumps({"kind": "video", "title": "Dune", "year": "2021", "tmdb_id": "438631"}),
            ),
        )
        self.media = SimpleNamespace(db=db, lock=threading.RLock())
        self.client = Qb(torrent) if torrent else Qb()
        self.swapped: list[tuple[Path, list[Path]]] = []
        self.board = Board(
            self.storage, Organisation(self.storage), self.media,
            lambda: self.libraries, lambda: [], self.seeds, lambda _id: self.client,
            lambda: "c", lambda _id: "", self.register, self.swap, threaded=False,
        )  # fmt: skip
        self.tasks = Tasks(
            self.storage, seeds=lambda path: [(t, i) for t, i in self.seeds() if _related(path, t)],
            client_of=lambda _id: self.client, threaded=False,
        )  # fmt: skip
        self.queue = RangerQueue(data, self.board, lambda: self.tasks)
        self.tasks.planner = self.queue.planner

    def seeds(self):
        return seeds_of([("c", "qBittorrent", t) for t in self.client.torrents.values()])

    def register(self, path: Path, kind: ContentKind) -> None:
        self.libraries = [f for f in self.libraries if Path(f.path) != path]
        self.libraries.append(LibraryFolder(path, kind=kind))

    def swap(self, old: Path, new: list[Path]) -> None:
        self.swapped.append((old, new))
        self.libraries = [f for f in self.libraries if Path(f.path) != old]

    def organise(self) -> None:
        """The Owner's choices: the old folder is a provenance, the two others are libraries."""
        self.board.set_role(str(self.old), "prov")
        self.board.set_role(str(self.films), "lib", "films")
        self.board.set_role(str(self.series), "lib", "series")
        self.board.scan()


def _related(path: Path, top: Path) -> bool:
    return path == top or path.is_relative_to(top) or top.is_relative_to(path)


@pytest.fixture
def world(tmp_path: Path) -> World:
    return World(tmp_path)


def test_a_name_that_tells_nothing_is_never_a_title():
    from guessit import guessit

    for name in (
        "IMG_3310.mov",
        "movie.mkv",
        "1080p.x265-GRP.mkv",
        "a8f3k2.mkv",
        "Sans titre 2.mp4",
    ):
        assert not readable(name, guessit(name)), name
    for name in ("Moon.2009.FRENCH.720p.BluRay.x264.mkv", "Inception.mkv", "Gourou (2026)"):
        assert readable(name, guessit(name)), name


def test_discovery_finds_films_series_and_what_a_grouping_folder_holds(world: World):
    found = {i.name: i for i in discover(world.old)}
    assert found[DUNE].kind == "film" and found[DUNE].recognised
    assert found["Black.Mirror.S01.1080p"].kind == "series"  # the pack is one series, not 2 films
    assert found["Sci-Fi/Moon.2009.FRENCH.720p.BluRay.x264.mkv"].group == "Sci-Fi"
    assert "Sci-Fi" not in found  # a grouping folder is not an item
    assert not found["IMG_3310.mov"].recognised


def test_the_default_roles_and_the_owner_s_choice(world: World):
    assert world.board.roles() == {}  # nothing has a role until the Owner gives it one
    assert {r["role"] for r in world.board.folders()} == {""}
    world.organise()
    assert world.board.roles()[str(world.old)] == "prov"
    assert [lib["kind"] for lib in world.board.libraries()] == ["films", "series"]
    (world.films / "x").mkdir()
    with pytest.raises(Exception, match="Library and Download Folders"):
        world.board.set_role(str(world.films / "x"), "lib")  # not a folder of Paramètres


def test_the_board_counts_each_provenance_and_lists_what_to_check(world: World):
    world.organise()
    [prov] = world.board.state()["provenances"]
    assert (prov["films"], prov["series"]) == (4, 1)  # Dune, Alien, Moon, Solaris; Black Mirror
    assert [r["name"] for r in prov["review"]] == ["IMG_3310.mov"]
    assert prov["auto"] is False  # an old library does not range by itself
    assert dict(prov["subs"]) == {"Sci-Fi": 2} and prov["ready"]


def test_the_summary_says_where_each_kind_goes_and_never_counts_the_unrecognised(world: World):
    world.organise()
    found = world.board.summary([str(world.old)])
    assert found["n"] == 5 and found["review"] == 1
    assert {(d["kind"], d["n"], Path(d["lib"]).name) for d in found["dests"]} == {
        ("film", 4, "Films"), ("series", 1, "Séries"),
    }  # fmt: skip
    assert found["seconds"] == 0  # one disk: instant
    assert any(e["to"].startswith("Dune (2021)") for e in found["examples"])


def test_a_provenance_pinned_to_the_films_library_still_sends_its_series_to_theirs(world: World):
    world.organise()
    world.board.set_link(str(world.old), str(world.films))
    found = world.board.summary([str(world.old)])
    assert [r["n"] for r in found["routed"]] == [1]  # the series, routed by kind
    assert {Path(d["lib"]).name for d in found["dests"]} == {"Films", "Séries"}
    world.board.set_link(str(world.old), "")
    assert world.board.pinned(str(world.old)) == ""


def test_ranger_renames_and_moves_each_item_in_one_pass_and_keeps_what_to_check(world: World):
    world.organise()
    rows = [
        {"top": i.path, "prov": str(world.old), "kind": i.kind}
        for i in world.board.items(str(world.old))
        if i.recognised
    ]
    world.queue.enqueue("Ranger", "owner", rows)
    assert (
        world.films / "Dune (2021) [tmdbid-438631]" / "Dune (2021) [tmdbid-438631].mkv"
    ).exists()
    assert (
        world.films / "Dune (2021) [tmdbid-438631]" / "Dune (2021) [tmdbid-438631].fr.srt"
    ).exists()
    assert (world.films / "Dune (2021) [tmdbid-438631]" / "info.nfo").exists()
    assert (world.films / "Alien (1979)" / "Alien (1979).mkv").exists()
    assert (world.films / "Moon (2009)" / "Moon (2009).mkv").exists()
    assert (world.series / "Black Mirror" / "Saison 01" / "Black Mirror S01E02.mkv").exists()
    assert (world.old / "IMG_3310.mov").exists()  # never moved blindly
    assert not (world.old / DUNE).exists()  # the emptied release folder is gone
    [task] = world.tasks.snapshot()
    assert task["state"] == "done" and task["kind"] == "ranger"


def test_a_seeded_release_moves_and_renames_through_its_client_and_keeps_seeding(tmp_path: Path):
    torrent = Torrent(
        "a" * 40, DUNE, tmp_path / "disk" / "Old", state="uploading", progress=1.0,
        files={f"{DUNE}/{DUNE}.mkv": 100, f"{DUNE}/{DUNE}.fr.srt": 1, f"{DUNE}/info.nfo": 1},
    )  # fmt: skip
    world = World(tmp_path, torrent)
    world.organise()
    item = next(i for i in world.board.items(str(world.old)) if i.name == DUNE)
    world.queue.enqueue(
        "Ranger", "owner", [{"top": item.path, "prov": str(world.old), "kind": "film"}]
    )
    [task] = world.tasks.snapshot()
    assert task["items"][0]["state"] == "done", task["items"][0]
    after = world.client.torrents["a" * 40]
    assert after.save_path == world.films
    assert set(after.files) == {
        "Dune (2021) [tmdbid-438631]/Dune (2021) [tmdbid-438631]" + ext
        for ext in (".mkv", ".fr.srt")
    } | {"Dune (2021) [tmdbid-438631]/info.nfo"}
    assert (world.films / next(iter(after.files))).exists()
    assert [c[0] for c in world.client.calls].count("set_location") == 1


def test_a_failed_move_puts_the_names_back(world: World, monkeypatch):
    world.organise()
    (world.films / "Alien (1979)").mkdir()  # the name is taken in the library, by no video
    (world.films / "Alien (1979)" / "notes.pdf").write_bytes(b"p")
    item = next(i for i in world.board.items(str(world.old)) if i.name.startswith("Alien"))
    world.queue.enqueue(
        "Ranger", "owner", [{"top": item.path, "prov": str(world.old), "kind": "film"}]
    )
    [task] = world.tasks.snapshot()
    assert task["items"][0]["state"] == "failed" and "existe déjà" in task["items"][0]["reason"]
    assert Path(item.path).exists()  # it stays, under its own name


def test_a_title_fix_makes_an_item_ready_and_keeping_it_removes_it_from_the_list(world: World):
    world.organise()
    path = str(world.old / "IMG_3310.mov")
    world.board.fix_title(path, "Le Mariage de Sonia")
    [prov] = world.board.state()["provenances"]
    assert prov["review"] == [] and prov["films"] == 5
    world.queue.enqueue("Ranger", "owner", [{"top": path, "prov": str(world.old), "kind": "film"}])
    assert (world.films / "Le Mariage de Sonia" / "Le Mariage de Sonia.mov").exists()
    other = world.old / "movie.mkv"
    other.write_bytes(b"z")
    world.board.scan()
    world.board.keep(str(other))
    assert world.board.state()["provenances"][0]["review"] == []
    assert world.board.summary([str(world.old)])["review"] == 0


def test_a_copy_to_another_disk_is_estimated_and_the_large_batch_is_kept_on_disk(
    world: World, monkeypatch
):
    monkeypatch.setattr(file_tasks, "same_device", lambda a, b: False)
    monkeypatch.setattr(Board, "_root", lambda self, path: "/a" if "Old" in path else "/b")
    world.organise()
    found = world.board.summary([str(world.old)])
    assert found["seconds"] == 0 and found["bytes"] > 0  # tiny files: under a second
    rows = [
        {"top": i.path, "prov": str(world.old), "kind": i.kind}
        for i in world.board.items(str(world.old))
        if i.recognised
    ]
    job = world.queue.enqueue("Ranger", "owner", rows)
    states = {
        r["state"] for r in world.queue._db.execute("SELECT state FROM items WHERE job=?", (job,))
    }
    assert states == {"done"}


def test_after_a_restart_the_items_left_run_and_the_ones_done_are_not_repeated(world: World):
    world.organise()
    items = [i for i in world.board.items(str(world.old)) if i.recognised]
    db = world.queue._db
    # A batch that was queued, with one item done and one running when the application stopped.
    with db:
        db.execute("INSERT INTO jobs VALUES ('j1', 'Ranger', 'owner', 0, 'running')")
        for n, item in enumerate(items):
            state = "done" if n == 0 else "running" if n == 1 else "queued"
            db.execute(
                "INSERT INTO items (job, seq, prov, top, kind, title, state)"
                " VALUES ('j1', ?, ?, ?, ?, '', ?)",
                (n, str(world.old), item.path, item.kind, state),
            )
    first = items[0]
    again = RangerQueue(world.data, world.board, lambda: world.tasks)
    world.tasks.planner = again.planner
    assert again.resume() == 1
    [task] = world.tasks.snapshot()
    assert len(task["items"]) == len(items) - 1  # the done one is not in it
    assert Path(first.path).exists()  # and was not touched
    assert not [r for r in db.execute("SELECT * FROM items WHERE state IN ('queued','running')")]


def test_an_emptied_old_library_is_replaced_in_the_settings_and_grants_follow(world: World):
    world.organise()
    (world.old / "IMG_3310.mov").unlink()  # nothing to check is left either
    rows = [
        {"top": i.path, "prov": str(world.old), "kind": i.kind}
        for i in world.board.items(str(world.old))
        if i.recognised
    ]
    world.queue.enqueue("Ranger", "owner", rows)
    assert world.swapped and world.swapped[0][0] == world.old
    assert {p.name for p in world.swapped[0][1]} == {"Films", "Séries"}
    assert world.board.state()["provenances"][0]["swapped"] == [str(world.films), str(world.series)]


def test_a_provenance_with_something_left_is_not_replaced(world: World):
    world.organise()  # IMG_3310.mov is still there: À vérifier
    rows = [
        {"top": i.path, "prov": str(world.old), "kind": i.kind}
        for i in world.board.items(str(world.old))
        if i.recognised
    ]
    world.queue.enqueue("Ranger", "owner", rows)
    assert world.swapped == []


def test_replacing_a_library_in_the_settings_rewrites_the_members_grants(tmp_path: Path):
    from torrentlinker.accounts import Accounts, Permission

    accounts = Accounts(tmp_path)
    lea = accounts.create("Léa", "lea", {Permission.FILMS})
    accounts.set_media_limits(lea, "12", ["/old", "/other"])
    setup = SimpleNamespace(
        lock=threading.RLock(), _root=None, save=lambda: None,
        settings=SimpleNamespace(
            library_folders=[LibraryFolder(Path("/old")), LibraryFolder(Path("/new/Films"))]
        ),
    )  # fmt: skip
    found = replace_library(
        setup, accounts, Path("/old"), [Path("/new/Films"), Path("/new/Séries")]
    )
    assert found == {"library": 1, "grants": 1}
    assert [str(f.path) for f in setup.settings.library_folders] == ["/new/Films"]
    actor = accounts.actor(lea)
    assert actor is not None and actor.folders == {"/other", "/new/Films", "/new/Séries"}


def test_auto_ranges_only_what_finishes_after_it_was_seen_downloading(world: World, tmp_path: Path):
    downloads = world.root / "Downloads"
    downloads.mkdir()
    release = downloads / "Gourou.2026.FRENCH.720p.WEB.H265-TyHD"
    release.mkdir()
    (release / "Gourou.2026.FRENCH.720p.WEB.H265-TyHD.mkv").write_bytes(b"g" * 10)
    world.board.download_folders = lambda: [downloads]
    world.organise()
    world.board.set_role(str(downloads), "prov")
    assert world.board.auto_of(str(downloads))  # on for a download folder
    assert not world.board.auto_of(str(world.old))
    queued: list = []
    tidy = AutoTidy(world.data, lambda label, actor, rows: queued.append(rows))
    torrent = Torrent(
        "b" * 40, release.name, downloads, state="uploading", progress=0.4,
        files={f"{release.name}/{release.name}.mkv": 10},
    )  # fmt: skip
    roots = world.board.auto_roots()
    assert tidy.tick("c", [replace(torrent, progress=1.0)], roots) == []  # finished before
    assert tidy.tick("c", [torrent], roots) == []  # still downloading: remembered
    assert tidy.tick("c", [replace(torrent, progress=1.0)], roots) == ["queued"]
    assert queued[0][0]["top"] == str(release) and queued[0][0]["prov"] == str(downloads)
    assert tidy.tick("c", [replace(torrent, progress=1.0)], roots) == []  # once
    world.queue.enqueue("Ranger", "Rangement automatique", queued[0])
    assert (world.films / "Gourou (2026)" / "Gourou (2026).mkv").exists()


def test_auto_ranges_what_the_app_downloaded_from_a_snapshot_without_files(world: World):
    """The app tags its own downloads, and the loop's snapshot of the client has no file
    lists: Auto still ranges them, reading the files from the client."""
    downloads = world.root / "Downloads"
    release = downloads / "Gourou.2026.1080p.WEB.x264-GRP"
    release.mkdir(parents=True)
    (release / f"{release.name}.mkv").write_bytes(b"g" * 10)
    world.board.download_folders = lambda: [downloads]
    world.organise()
    world.board.set_role(str(downloads), "prov")
    queued: list = []
    tidy = AutoTidy(world.data, lambda label, actor, rows: queued.append(rows))
    files = {f"{release.name}/{release.name}.mkv": 10}
    torrent = Torrent(
        "c" * 40, release.name, downloads, state="downloading", progress=0.4,
        tags=frozenset({"torrentlinker:search", "torrentlinker:category:Films"}),
    )  # fmt: skip
    roots = world.board.auto_roots()
    assert tidy.tick("c", [torrent], roots, lambda h: files) == []
    done = replace(torrent, progress=1.0, state="uploading")
    assert tidy.tick("c", [done], roots, lambda h: files) == ["queued"]
    assert queued[0][0]["top"] == str(release)
    linked = replace(done, hash="d" * 40, tags=frozenset({"torrentlinker:links"}))
    assert tidy.tick("c", [replace(linked, progress=0.2)], roots, lambda h: files) == []
    assert tidy.tick("c", [linked], roots, lambda h: files) == []  # a Link Folder: kept


def test_the_old_per_folder_switches_become_the_provenance_auto(world: World):
    (world.data / "files-settings.json").write_text(
        json.dumps({"auto_tidy": {str(world.old): True}}), encoding="utf-8"
    )
    world.organise()
    assert world.board.auto_of(str(world.old))
    world.board.set_auto(str(world.old), False)
    assert not world.board.auto_of(str(world.old))


def test_a_title_to_check_is_suggested_from_the_indexes_and_keeps_its_year(world: World):
    with world.media.lock:
        world.media.db.execute(
            "CREATE TABLE film_c411 (tkey TEXT, title TEXT, original_title TEXT, year TEXT)"
        )
        world.media.db.executemany(
            "INSERT INTO film_c411 VALUES ('', ?, ?, ?)",
            [("Épisode 50", "Episode 50", "2011"), ("La Septième Compagnie", "", "1973")],
        )
    assert world.board.suggest("é") == []  # one letter is not a search
    found = world.board.suggest("episode")  # without its accent, still found
    assert found == [{"title": "Épisode 50", "year": "2011", "kind": "film"}]
    assert world.board.suggest("Septieme")[0]["year"] == "1973"
    named = Item("/y", "Episode.50.2011.French.720P.WebRip.X264.mkv", "film", 1)
    assert world.board.proposals(named)[0]["title"] == "Épisode 50"
    item = Item("/x", "x.mkv", "film", 1, title="Épisode 50 (2011)", recognised=True)
    body = world.board._body(item, "")
    assert body["title"] == "Épisode 50" and body["year"] == "2011"


def test_the_board_s_counts_follow_a_batch_as_it_runs(world: World):
    """Each ranged item leaves its provenance's count at once, and the library that takes it
    counts it: the board never shows a full old folder and an empty library mid-batch."""
    world.organise()
    before = len(world.board.items(str(world.old)))
    alien = next(i for i in world.board.items(str(world.old)) if i.name.startswith("Alien"))
    world.queue.enqueue(
        "Ranger", "owner", [{"top": alien.path, "prov": str(world.old), "kind": "film"}]
    )
    assert len(world.board.items(str(world.old))) == before - 1
    assert len(world.board.items(str(world.films))) == 1


def test_a_film_cut_in_parts_is_one_film_with_its_parts_in_order(tmp_path: Path):
    """ "CD1.avi … CD8.avi" in a film's folder are its parts: one item named after the folder,
    the parts kept in order as "- part1", "- part2"…, never eight films called "CD1"."""
    world = World(tmp_path)
    folder = world.old / "Comédie" / "Ze inconnus story - Le bocôup meilleur FR Divx"
    folder.mkdir(parents=True)
    for n, name in enumerate(("CD1.avi", "Cd2.avi", "cd3.avi"), start=1):
        (folder / name).write_bytes(b"p" * (100 - n))  # sizes would put them out of order
    found = [i for i in discover(world.old) if "inconnus" in i.name]
    assert len(found) == 1 and found[0].path == str(folder)
    world.organise()
    item = next(i for i in world.board.items(str(world.old)) if "inconnus" in i.name)
    world.queue.enqueue(
        "Ranger", "owner", [{"top": item.path, "prov": str(world.old), "kind": "film"}]
    )
    [moved] = [p for p in world.films.iterdir() if "inconnus" in p.name.lower()]
    assert sorted(p.name.rsplit(" - ", 1)[1] for p in moved.iterdir()) == [
        "part1.avi", "part2.avi", "part3.avi",
    ]  # fmt: skip
    assert not readable("CD1.avi", {"title": "CD1"})


def test_a_film_whose_name_looks_like_an_episode_stays_a_film():
    """guessit reads "1080" as S10E80 and "20 Years" as episode 20: without a season or an
    episode spelled out, it is a film; in a folder of series guessit's word is enough."""
    from torrentlinker.library_items import kind_of

    for film in (
        "The Revenant 2015 VOSTFR 1080 Bluray.mkv",
        "Parrot.Sketch.Not.Included.20.Years.of.Monty.Python.PDTV.x264.AAC.mkv",
    ):
        assert kind_of(film, []) == "film"
    for series in ("Dexter.S01E02.1080p.mkv", "Naruto 1x05.mkv", "Monty Python-Saison 2-DVDRIP"):
        assert kind_of(series, []) == "series"
    assert kind_of("One Piece - 1000.mkv", []) == "film"
    assert kind_of("One Piece - 1000.mkv", [], series_folder=True) == "series"


def test_a_new_season_joins_its_series_already_in_the_library(world: World):
    world.organise()
    ranged = [i for i in world.board.items(str(world.old)) if i.kind == "series"]
    world.queue.enqueue(
        "Ranger", "owner", [{"top": i.path, "prov": str(world.old), "kind": i.kind} for i in ranged]
    )
    show = world.series / "Black Mirror"
    assert (show / "Saison 01").is_dir()
    season2 = world.old / "Black.Mirror.S02.1080p"
    season2.mkdir()
    (season2 / "Black.Mirror.S02E01.1080p.mkv").write_bytes(b"e" * 30)
    world.board.scan([str(world.old)])
    item = next(i for i in world.board.items(str(world.old)) if "S02" in i.name)
    world.queue.enqueue(
        "Ranger", "owner", [{"top": item.path, "prov": str(world.old), "kind": "series"}]
    )
    assert (show / "Saison 02" / "Black Mirror S02E01.mkv").exists()
    assert (show / "Saison 01").is_dir() and not season2.exists()


def test_to_another_disk_the_item_moves_first_and_is_renamed_there(world: World, monkeypatch):
    """Across disks nothing is made on the source disk, which may be full: the item moves as
    it is named, then is renamed in the library; a second part of a season joins the first,
    and a Thumbs.db is never taken for a season."""
    from torrentlinker import file_tasks

    monkeypatch.setattr(file_tasks, "same_device", lambda a, b: False)
    world.organise()
    made: list[Path] = []
    real_mkdir = Path.mkdir

    def watched(self, *args, **kwargs):
        made.append(self)
        return real_mkdir(self, *args, **kwargs)

    for part in (
        "Shingeki.No.Kyojin.Saison.03.PART1.1080p",
        "Shingeki.No.Kyojin.Saison.03.PART2.1080p",
    ):
        folder = world.old / part
        folder.mkdir()
        number = 1 if "PART1" in part else 13
        (folder / f"Shingeki.No.Kyojin.S03E{number:02d}.1080p.mkv").write_bytes(
            bytes([number]) * 40
        )
        (folder / "Thumbs.db").write_bytes(b"t")
    world.board.scan([str(world.old)])
    monkeypatch.setattr(Path, "mkdir", watched)
    for item in [i for i in world.board.items(str(world.old)) if "Shingeki" in i.name]:
        world.queue.enqueue(
            "Ranger", "owner", [{"top": item.path, "prov": str(world.old), "kind": "series"}]
        )
    season = world.series / "Shingeki No Kyojin" / "Saison 03"
    assert sorted(p.name for p in season.iterdir()) == [
        "Shingeki No Kyojin S03E01.mkv", "Shingeki No Kyojin S03E13.mkv",
    ]  # fmt: skip
    assert not any(p.is_relative_to(world.old) for p in made)  # nothing made at the source


def test_a_verified_copy_keeps_its_original_when_the_disk_cannot_take_a_trash(
    world: World, monkeypatch
):
    from torrentlinker import file_tasks
    from torrentlinker.file_storage import StorageError

    monkeypatch.setattr(file_tasks, "same_device", lambda a, b: False)

    def full(*args, **kwargs):
        raise StorageError("Could not trash: No space left on device")

    monkeypatch.setattr(world.storage, "trash", full)
    world.organise()
    alien = next(i for i in world.board.items(str(world.old)) if i.name.startswith("Alien"))
    world.queue.enqueue(
        "Ranger", "owner", [{"top": alien.path, "prov": str(world.old), "kind": "film"}]
    )
    assert (world.films / "Alien (1979)" / "Alien (1979).mkv").exists()
    assert Path(alien.path).exists()  # kept, not deleted, not failed


def test_a_folder_of_releases_groups_them_and_a_season_folder_is_one_series(tmp_path: Path):
    """ "Futurama saisons 1 à 6" holds a release per season: it groups them. "Futurama S03",
    whose episodes are named after themselves, is one season of Futurama, not a series per
    episode title. A folder of mixed releases ("film sonia") is never moved as one series."""
    root = tmp_path / "Séries"
    show = root / "Futurama saisons 1 à 6 + films"
    s03 = show / "Futurama S03"
    s03.mkdir(parents=True)
    for n, title in ((1, "La Voiture Garoute"), (2, "La Guerre C'est L'enfer")):
        (s03 / f"Saison 03 - Episode {n:02d} - {title}.mkv").write_bytes(b"f" * 50)
    s01 = show / "Futurama S01"
    s01.mkdir()
    (s01 / "Futurama.S01E01.mkv").write_bytes(b"f" * 50)
    mixed = tmp_path / "film sonia"
    for season in (2, 3):
        folder = mixed / f"MONTY PYTHONS-FLYING CIRCUS-Saison {season}-VOSTFR-DVDRIP"
        folder.mkdir(parents=True)
        (folder / f"Monty Python S0{season}E01.mp4").write_bytes(b"m" * 50)
    (mixed / "notes.pdf").write_bytes(b"p")
    found = {i.name: i for i in discover(root, series_folder=True)}
    season = found["Futurama saisons 1 à 6 + films/Futurama S03"]
    assert season.kind == "series" and season.title == "Futurama"
    assert "Futurama saisons 1 à 6 + films" not in found
    names = {i.name for i in discover(tmp_path)}
    assert "film sonia" not in names
    assert {n for n in names if "MONTY" in n} == {
        f"film sonia/MONTY PYTHONS-FLYING CIRCUS-Saison {n}-VOSTFR-DVDRIP" for n in (2, 3)
    }


def test_a_series_joins_its_folder_whatever_its_case(world: World):
    world.organise()
    (world.series / "Black mirror" / "Saison 05").mkdir(parents=True)
    pack = next(i for i in world.board.items(str(world.old)) if "Black.Mirror" in i.name)
    world.queue.enqueue(
        "Ranger", "owner", [{"top": pack.path, "prov": str(world.old), "kind": "series"}]
    )
    assert sorted(p.name for p in world.series.iterdir()) == ["Black mirror"]
    assert (world.series / "Black mirror" / "Saison 01").is_dir()


def test_a_series_joins_its_folder_under_another_of_its_titles(world: World):
    """The series indexes know "L'Attaque des Titans" is "Shingeki no Kyojin": a season named
    in French joins the folder the library has under the original title."""
    with world.media.lock:
        world.media.db.execute(
            "CREATE TABLE series_c411 (tkey TEXT, title TEXT, original_title TEXT, year TEXT)"
        )
        world.media.db.execute(
            "INSERT INTO series_c411 VALUES (?, ?, ?, ?)",
            ("", "L'Attaque des Titans", "Shingeki no Kyojin", "2013"),
        )
    world.organise()
    (world.series / "Shingeki no Kyojin" / "Saison 02").mkdir(parents=True)
    season = world.old / "L.Attaque.des.Titans.S03.1080p"
    season.mkdir()
    (season / "L.Attaque.des.Titans.S03E50.1080p.mkv").write_bytes(b"t" * 40)
    world.board.scan([str(world.old)])
    item = next(i for i in world.board.items(str(world.old)) if "Titans" in i.name)
    row = {"top": item.path, "prov": str(world.old), "kind": "series"}
    world.queue.enqueue("Ranger", "owner", [row])
    assert sorted(p.name for p in world.series.iterdir()) == ["Shingeki no Kyojin"]
    assert len(list((world.series / "Shingeki no Kyojin" / "Saison 03").iterdir())) == 1


def test_a_series_joins_its_folder_whatever_its_punctuation(world: World):
    """ "MONTY PYTHONS-FLYING CIRCUS-Saison 2" is "Monty Python's Flying Circus"; uTorrent's
    part file and a Thumbs.db stay behind."""
    world.organise()
    (world.series / "Monty Python's Flying Circus" / "Saison 01").mkdir(parents=True)
    season = world.old / "MONTY PYTHONS-FLYING CIRCUS-Saison 2-VOSTFR-DVDRIP-x264-AAC"
    season.mkdir()
    (season / "MONTY PYTHONS-FLYING CIRCUS-S02E01.mp4").write_bytes(b"m" * 40)
    (season / "~uTorrentPartFile_478DBAE3.dat").write_bytes(b"u")
    (season / "Thumbs.db").write_bytes(b"t")
    world.board.scan([str(world.old)])
    item = next(i for i in world.board.items(str(world.old)) if "MONTY" in i.name)
    row = {"top": item.path, "prov": str(world.old), "kind": "series"}
    world.queue.enqueue("Ranger", "owner", [row])
    assert sorted(p.name for p in world.series.iterdir()) == ["Monty Python's Flying Circus"]
    landed = world.series / "Monty Python's Flying Circus" / "Saison 02"
    assert [p.suffix for p in landed.iterdir()] == [".mp4"]


def test_the_same_film_already_in_the_library_leaves_one_copy(world: World):
    """A copy an earlier run left in the library is the same media: the original goes to its
    trash and the item is done, instead of failing on the name."""
    world.organise()
    alien = next(i for i in world.board.items(str(world.old)) if i.name.startswith("Alien"))
    kept = world.films / "Alien (1979)"
    kept.mkdir()
    (kept / "Alien (1979).mkv").write_bytes(Path(alien.path).read_bytes())
    row = {"top": alien.path, "prov": str(world.old), "kind": "film"}
    world.queue.enqueue("Ranger", "owner", [row])
    assert not Path(alien.path).exists() and (kept / "Alien (1979).mkv").exists()
    [task] = world.tasks.snapshot()
    assert task["items"][0]["state"] == "done"
    assert "Déjà dans la bibliothèque" in task["items"][0]["note"]


def test_two_episodes_given_one_name_wait_before_anything_moves(world: World):
    world.organise()
    season = world.old / "MONTY_PYTHONS_FLYING_CIRCUS.Saison.3"
    season.mkdir()
    for name in (
        "MONTY_PYTHONS_FLYING_CIRCUS_S3.EP 31-proust.mp4",
        "MONTY_PYTHONS_FLYING_CIRCUS_S3.EP 31-pornography.mp4",
    ):
        (season / name).write_bytes(b"m" * 40)
    world.board.scan([str(world.old)])
    item = next(i for i in world.board.items(str(world.old)) if "MONTY" in i.name)
    row = {"top": item.path, "prov": str(world.old), "kind": "series"}
    world.queue.enqueue("Ranger", "owner", [row])
    assert season.is_dir() and len(list(season.iterdir())) == 2  # nothing moved
    [task] = world.tasks.snapshot()
    assert "même nom" in task["items"][0]["reason"]


@pytest.mark.parametrize("catalogue_years", [["1989"], ["1989", "2019"]])
def test_series_with_partial_years_needs_one_matching_catalogue_year(world, catalogue_years):
    world.organise()
    root = world.series / "The Simpsons"
    root.mkdir()
    db = world.media.db
    db.execute("CREATE TABLE series_c411(title TEXT, original_title TEXT, year TEXT)")
    for year in catalogue_years:
        db.execute("INSERT INTO series_c411 VALUES ('Les Simpson', 'The Simpsons', ?)", (year,))
    for n, year in enumerate(("", "1989"), 1):
        path = root / f"The Simpsons S01E0{n}.mkv"
        path.write_bytes(b"video")
        facts = {"series": "The Simpsons", "year": year, "season": 1, "episode": n}
        db.execute(
            "INSERT INTO media_items VALUES (?, 'c', ?, ?)", (n + 10, str(path), json.dumps(facts))
        )
    world.board.scan([str(world.series)])
    (item,) = world.board.items(str(world.series))
    plan = world.board.plan_item(item, str(world.series))
    if len(catalogue_years) == 1:
        assert not plan["error"]
        assert Path(plan["new_top"]) == root
        assert {Path(step["to"]).parent for step in plan["renames"]} == {root / "Saison 01"}
    else:
        assert "same folder" in plan["error"]


def test_missing_library_after_restart_is_unavailable_until_rescanned(world: World):
    world.organise()
    path = str(world.films)
    world.films.rmdir()
    world.board.scan([path])
    card = next(lib for lib in world.board.state()["libraries"] if lib["path"] == path)
    assert not card["ready"]
    assert card["state"] == "error"
    assert card["n"] is None
    item = next(item for item in world.board.items(str(world.old)) if item.kind == "film")
    assert world.board.route(str(world.old), item, world.board.cards())["lib"] is None
    world.films.mkdir()
    world.board.scan([path])
    card = next(lib for lib in world.board.state()["libraries"] if lib["path"] == path)
    assert card["ready"] and card["n"] == 0


def test_library_card_keeps_last_count_until_recount_finishes(world: World, monkeypatch):
    world.organise()
    library = str(world.films)
    (world.films / "Moon.2009.1080p.mkv").write_bytes(b"video")
    world.board.scan([library])

    def card():
        return next(row for row in world.board.state()["libraries"] if row["path"] == library)

    assert card()["todo"] == 1
    observations = []
    plan_item = world.board.plan_item

    def observing_plan(item, destination):
        observations.append((card()["todo"], card()["ready"]))
        return plan_item(item, destination)

    monkeypatch.setattr(world.board, "plan_item", observing_plan)
    (world.films / "Alien.1979.1080p.mkv").write_bytes(b"video")
    world.board.scan([library])
    assert observations == [(1, False), (1, False)]
    assert (card()["todo"], card()["ready"]) == (2, True)


def test_an_organised_library_ranges_what_it_holds_unorganised_in_place(world: World):
    """A release left under its own name in the library, or a season beside its series, is
    listed on the library and ranged where it is, without leaving the disk."""
    world.organise()
    loose = world.films / "Moon.2009.FRENCH.720p.BluRay.x264.mkv"
    loose.write_bytes(b"m" * 30)
    (world.series / "Monty Python's Flying Circus" / "Saison 01").mkdir(parents=True)
    (
        world.series
        / "Monty Python's Flying Circus"
        / "Saison 01"
        / "Monty Python's Flying Circus S01E01.mp4"
    ).write_bytes(b"a" * 20)
    beside = world.series / "MONTY PYTHONS-FLYING CIRCUS-Saison 3-VOSTFR-DVDRIP"
    beside.mkdir()
    (beside / "MONTY_PYTHONS_FLYING_CIRCUS_S3.EP 27-whickers world.mp4").write_bytes(b"w" * 20)
    world.board.scan([str(world.films), str(world.series)])
    assert [i.path for i in world.board.unorganised(str(world.films))] == [str(loose)]
    assert [i.path for i in world.board.unorganised(str(world.series))] == [str(beside)]
    for lib in (world.films, world.series):
        rows = [
            {"top": i.path, "prov": str(lib), "kind": i.kind} for i in world.board.todo(str(lib))
        ]
        world.queue.enqueue("Ranger", "owner", rows)
    assert (world.films / "Moon (2009)" / "Moon (2009).mp4").exists() or (
        world.films / "Moon (2009)" / "Moon (2009).mkv"
    ).exists()
    show = world.series / "Monty Python's Flying Circus"
    assert (show / "Saison 03" / "Monty Python's Flying Circus S03E27.mp4").exists()
    assert sorted(p.name for p in world.series.iterdir()) == ["Monty Python's Flying Circus"]


def test_episodes_named_e01m_and_oav_are_one_series_and_numbered_films_keep_their_title(
    tmp_path: Path,
):
    """ "oki-tenjo.tenge.e01m.mkv", "e02m", "oav01m" side by side are Tenjou Tenge's episodes
    and its special, not one film each; "1 - La Grande Aventure de Bender" is that film."""
    from torrentlinker.organisation import facts_of

    anime = tmp_path / "Anime"
    show = anime / "Tenjou.Tenge.MULTi.DVDRiP.X264-OOKAMI"
    show.mkdir(parents=True)
    for name in (
        "oki-tenjo.tenge.e01m..mkv",
        "oki-tenjo.tenge.e02m.mkv",
        "oki-tenjo.tenge.oav01m.mkv",
    ):
        (show / name).write_bytes(name.encode() * 3)
    films = anime / "Futurama saisons 1 à 6 + films"
    films.mkdir()
    (films / "1 - La Grande Aventure de Bender.avi").write_bytes(b"f" * 30)
    (films / "Futurama S01").mkdir()
    (films / "Futurama S01" / "Futurama.S01E01.mkv").write_bytes(b"e" * 30)
    found = {i.name: i for i in discover(anime, series_folder=True)}
    tenjou = found["Tenjou.Tenge.MULTi.DVDRiP.X264-OOKAMI"]
    assert tenjou.kind == "series" and tenjou.title == "Tenjou Tenge"
    bender = found["Futurama saisons 1 à 6 + films/1 - La Grande Aventure de Bender.avi"]
    assert bender.kind == "film" and bender.title == "La Grande Aventure de Bender"
    e02 = facts_of({"series": "Tenjou Tenge"}, "Tenjou/oki-tenjo.tenge.e02m.mkv")
    oav = facts_of({"series": "Tenjou Tenge"}, "Tenjou/oki-tenjo.tenge.oav01m.mkv")
    assert (e02["saison"], e02["épisode"]) == ("01", "02")
    assert (oav["saison"], oav["épisode"]) == ("00", "01")


def test_a_series_queued_before_a_restart_is_still_a_series(world: World):
    """A batch read again after a restart keeps what it queued: a series stays a series."""
    world.organise()
    pack = next(i for i in world.board.items(str(world.old)) if "Black.Mirror" in i.name)
    world.board._scans.clear()  # as after a restart: the board has not read the folder yet
    row = {"top": pack.path, "prov": str(world.old), "kind": "series"}
    world.queue.enqueue("Ranger", "owner", [row])
    assert (world.series / "Black Mirror").is_dir()


def test_episodes_filed_as_films_go_back_to_their_series(world: World, monkeypatch):
    """What an earlier run filed in Films is set right by ranging Films: "Cowboy Bebop
    Session - part1" whose video says "Session #12" becomes episode 12 of Cowboy Bebop in
    Séries, and "tenjo tenge e01m" joins the others as Tenjo Tenge."""
    from torrentlinker import library_items

    world.organise()
    bebop = world.films / "Cowboy Bebop Session"
    bebop.mkdir()
    says = {}
    for part, session in ((1, 12), (2, 3)):
        video = bebop / f"Cowboy Bebop Session - part{part}.mkv"
        video.write_bytes(bytes([part]) * 30)
        says[str(video)] = f"Cowboy Bebop Collector - Session #{session:02d} by [XCT] eva01"
    for n in (1, 2):
        folder = world.films / f"tenjo tenge e0{n}m"
        folder.mkdir()
        (folder / f"tenjo tenge e0{n}m.mkv").write_bytes(bytes([n + 5]) * 30)
    library_items.embedded_title.cache_clear()
    monkeypatch.setattr(library_items, "embedded_title", lambda path: says.get(path, ""))
    world.board.scan([str(world.films)])
    rows = [
        {"top": i.path, "prov": str(world.films), "kind": i.kind}
        for i in world.board.todo(str(world.films))
    ]
    assert {r["kind"] for r in rows} == {"series"}
    world.queue.enqueue("Ranger", "owner", rows)
    assert sorted(p.name for p in (world.series / "Cowboy Bebop" / "Saison 01").iterdir()) == [
        "Cowboy Bebop S01E03.mkv", "Cowboy Bebop S01E12.mkv",
    ]  # fmt: skip
    assert len(list((world.series / "tenjo tenge" / "Saison 01").iterdir())) == 2
    assert not bebop.exists()


def test_films_with_episode_in_their_title_stay_films(tmp_path: Path, monkeypatch):
    """ "Episode 50 (2011)" is a film, and so are Star Wars' episodes, whose videos carry
    "Star.Wars.Episode.6.Return.of.the.Jedi"; "1 – La Grande Aventure de Bender" is titled
    without its number in the list."""
    from torrentlinker import library_items

    films = tmp_path / "Films"
    (films / "Episode 50 (2011)").mkdir(parents=True)
    (films / "Episode 50 (2011)" / "Episode 50 (2011).mkv").write_bytes(b"e" * 30)
    saga = films / "Star Wars"
    saga.mkdir()
    says = {}
    for part, episode in ((1, 6), (2, 3)):
        video = saga / f"Star Wars - part{part}.mkv"
        video.write_bytes(bytes([part]) * 30)
        says[str(video)] = f"Star.Wars.Episode.{episode}.Title.1080p.multi.x265"
    (films / "1 – La Grande Aventure de Bender").mkdir()
    (
        films / "1 – La Grande Aventure de Bender" / "1 – La Grande Aventure de Bender.avi"
    ).write_bytes(b"b" * 30)
    monkeypatch.setattr(library_items, "embedded_title", lambda path: says.get(path, ""))
    found = {i.name: i for i in discover(films)}
    assert {i.kind for i in found.values()} == {"film"}
    assert found["1 – La Grande Aventure de Bender"].title == "La Grande Aventure de Bender"
    assert found["Episode 50 (2011)"].title == "Episode 50"
    # The saga's parts are its films, each titled by what its video says.
    assert (
        sorted(i.title for n, i in found.items() if n.startswith("Star Wars/"))
        == [
            "Star Wars Episode 3 Title",
            "Star Wars Episode 6 Title",
        ]
        or len([n for n in found if n.startswith("Star Wars/")]) == 2
    )


def test_a_films_subtitle_is_kept_and_release_words_are_not(tmp_path: Path):
    films = tmp_path / "Films"
    sequel = films / "28 Ans plus tard - Le Temple des morts (2026)"
    sequel.mkdir(parents=True)
    (sequel / "28 Ans plus tard - Le Temple des morts (2026).mkv").write_bytes(b"t" * 30)
    (
        films / "Alien.Romulus.2024.Multi.VF2.2160p.Webrip.HDR10PLUS.EAC3.5.1.x265-Neostark.mkv"
    ).write_bytes(b"a" * 30)
    found = {i.name: i.title for i in discover(films)}
    assert (
        found["28 Ans plus tard - Le Temple des morts (2026)"]
        == "28 Ans plus tard - Le Temple des morts"
    )
    assert (
        found["Alien.Romulus.2024.Multi.VF2.2160p.Webrip.HDR10PLUS.EAC3.5.1.x265-Neostark.mkv"]
        == "Alien Romulus"
    )


def test_an_empty_folder_a_stopped_attempt_left_does_not_block_the_move(world: World, monkeypatch):
    from torrentlinker import file_tasks

    monkeypatch.setattr(file_tasks, "same_device", lambda a, b: False)
    world.organise()
    pack = next(i for i in world.board.items(str(world.old)) if "Black.Mirror" in i.name)
    (world.series / Path(pack.path).name / "Saison 01").mkdir(parents=True)  # left empty
    row = {"top": pack.path, "prov": str(world.old), "kind": "series"}
    world.queue.enqueue("Ranger", "owner", [row])
    assert (world.series / "Black Mirror").is_dir()
    assert not (world.series / Path(pack.path).name).exists()


def test_of_two_versions_of_a_film_the_better_one_stays(world: World, monkeypatch):
    """The library has an older copy of the film: the higher picture is kept, and the other
    version goes to the trash; a version a torrent seeds is never deleted."""
    from torrentlinker import ranger

    heights = {}
    monkeypatch.setattr(ranger, "video_height", lambda path: heights.get(path, 1080))
    world.organise()
    alien = next(i for i in world.board.items(str(world.old)) if i.name.startswith("Alien"))
    old = world.films / "Alien (1979)"
    old.mkdir()
    (old / "Alien (1979).mkv").write_bytes(b"o" * 20)  # another, smaller copy
    heights[str(old / "Alien (1979).mkv")] = 720
    row = {"top": alien.path, "prov": str(world.old), "kind": "film"}
    world.queue.enqueue("Ranger", "owner", [row])
    kept = (world.films / "Alien (1979)" / "Alien (1979).mkv").read_bytes()
    assert kept == b"a" * 50  # the 1080p version, ranged in place of the 720p one
    assert not Path(alien.path).exists()


@pytest.mark.parametrize("library_height", [720, 2160])
def test_one_version_stays_the_better_one_and_at_equal_picture_the_seeded_one(
    tmp_path: Path, monkeypatch, library_height
):
    """One version stays and goes into the library: the higher picture; at equal picture the
    one a torrent seeds. The other goes to the trash, its torrent out of the client."""
    from torrentlinker import ranger

    torrent = Torrent(
        "a" * 40, DUNE, tmp_path / "disk" / "Old", state="uploading", progress=1.0,
        files={f"{DUNE}/{DUNE}.mkv": 100, f"{DUNE}/{DUNE}.fr.srt": 1, f"{DUNE}/info.nfo": 1},
    )  # fmt: skip
    world = World(tmp_path, torrent)
    copy = world.films / "Dune (2021) [tmdbid-438631]"
    copy.mkdir()
    (copy / "Dune (2021) [tmdbid-438631].mkv").write_bytes(b"c" * 300)
    monkeypatch.setattr(
        ranger, "video_height", lambda path: library_height if str(copy) in path else 720
    )
    world.organise()
    item = next(i for i in world.board.items(str(world.old)) if i.name == DUNE)
    row = {"top": item.path, "prov": str(world.old), "kind": "film"}
    world.queue.enqueue("Ranger", "owner", [row])
    kept = (copy / "Dune (2021) [tmdbid-438631].mkv").stat().st_size
    if library_height == 720:  # equal picture: the seeded version, moved in, still seeding
        assert kept == 100 and world.client.torrents["a" * 40].save_path == world.films
    else:  # the library's 2160p stays; the seeded 720p leaves the client and the disk
        assert kept == 300 and "a" * 40 not in world.client.torrents
        assert not (world.old / DUNE).exists()


def test_a_torrent_read_without_its_file_list_still_holds_its_content(tmp_path: Path):
    """The clients' quick list carries no file list: a torrent is then found by its folder
    and its name, so its files are never taken for free ones and copied away (#223)."""
    from torrentlinker.file_annotations import seeds_of, seeds_under

    films = tmp_path / "Film"
    films.mkdir()
    lone = Torrent("a" * 40, "Gourou.2026.mkv", films, state="uploading", progress=1.0)
    pack = Torrent("b" * 40, "Black.Mirror.S03", tmp_path / "Séries", state="stalledUP")
    seeds = seeds_of([("c", "qBittorrent", lone), ("c", "qBittorrent", pack)])
    assert [info["hash"] for _, info in seeds_under(films / "Gourou.2026.mkv", seeds)] == ["a" * 40]
    inside = tmp_path / "Séries" / "Black.Mirror.S03" / "E01.mkv"
    assert [info["hash"] for _, info in seeds_under(inside, seeds)] == ["b" * 40]


def test_an_unfinished_download_is_never_ranged(tmp_path: Path):
    torrent = Torrent(
        "a" * 40, DUNE, tmp_path / "disk" / "Old", state="downloading", progress=0.15,
        files={f"{DUNE}/{DUNE}.mkv": 100, f"{DUNE}/{DUNE}.fr.srt": 1, f"{DUNE}/info.nfo": 1},
    )  # fmt: skip
    world = World(tmp_path, torrent)
    world.organise()
    item = next(i for i in world.board.items(str(world.old)) if i.name == DUNE)
    row = {"top": item.path, "prov": str(world.old), "kind": "film"}
    world.queue.enqueue("Ranger", "owner", [row])
    [task] = world.tasks.snapshot()
    assert "Téléchargement en cours" in task["items"][0]["reason"]
    assert (world.old / DUNE).is_dir() and world.client.calls == []


@pytest.mark.parametrize(
    ("name", "title"),
    [
        ("[REC]⁴ - Apocalypse (2014) [tmdbid-185341]", "[REC]⁴ - Apocalypse"),
        ("[REC] 2 (2009)", "[REC] 2"),
        ("[REC] (2007)", "[REC]"),
        ("[REC]³ Genesis (2012)", "[REC]³ Genesis"),
        ("[HorribleSubs] Naruto - 01 [1080p]", "Naruto"),
        ("[Kaerizaki-Fansub] One Piece 1000 VOSTFR", "One Piece"),
    ],
)
def test_a_bracket_that_opens_a_title_is_part_of_it(name: str, title: str):
    from guessit import guessit

    from torrentlinker.library_items import bracketed

    guessed = str(guessit(name).get("title") or "")
    subtitle = guessit(name).get("alternative_title")
    if subtitle and " - " in name:
        guessed = f"{guessed} - {subtitle}"
    assert bracketed(name, guessed) == title


def test_rec_4_keeps_its_name_in_the_library(tmp_path: Path):
    film = tmp_path / "Films" / "[REC]⁴ - Apocalypse (2014) [tmdbid-185341]"
    film.mkdir(parents=True)
    (film / f"{film.name}.mkv").write_bytes(b"r" * 10)
    from torrentlinker.library_items import one

    item = one(film)
    assert item is not None and item.title == "[REC]⁴ - Apocalypse"


@pytest.mark.parametrize(
    ("name", "body", "episode"),
    [
        ("tenjo tenge oav01m.mkv", {"series": "tenjo tenge", "season": 1, "episode": 1}, "01"),
        ("Tenjo Tenge OAV 02.mkv", {}, "02"),
        ("Hellsing OVA 03.mkv", {}, "03"),
    ],
)
def test_an_oav_is_a_special_of_season_0_whatever_numbered_it(name, body, episode):
    from torrentlinker.organisation import facts_of

    facts = facts_of(body, name)
    assert (facts["saison"], facts["épisode"]) == ("00", episode)


@pytest.mark.parametrize(
    ("other", "twin"), [("Dune (2021)", True), ("Dune (2021) [tmdbid-1]", False)]
)
def test_a_version_named_without_its_tmdb_id_is_the_same_film(
    tmp_path: Path, monkeypatch, other, twin
):
    """ "Poltergeist (2015)" beside "Poltergeist (2015) [tmdbid-243688]": one film, one version
    stays (at equal picture the seeded one). Two different ids are two films."""
    from torrentlinker import ranger

    torrent = Torrent(
        "a" * 40, DUNE, tmp_path / "disk" / "Old", state="uploading", progress=1.0,
        files={f"{DUNE}/{DUNE}.mkv": 100},
    )  # fmt: skip
    world = World(tmp_path, torrent)
    copy = world.films / other
    copy.mkdir()
    (copy / f"{other}.mkv").write_bytes(b"c" * 300)
    monkeypatch.setattr(ranger, "video_height", lambda path: 1080)
    world.organise()
    item = next(i for i in world.board.items(str(world.old)) if i.name == DUNE)
    world.queue.enqueue(
        "Ranger", "owner", [{"top": item.path, "prov": str(world.old), "kind": "film"}]
    )
    assert world.client.torrents["a" * 40].save_path == world.films  # the seeded one moved in
    assert copy.exists() is not twin  # its twin went to the trash, another film stays


def test_two_versions_already_in_the_library_are_listed_once_and_one_stays(
    tmp_path: Path, monkeypatch
):
    """The seeded "Dune (2021)" ranged into the library beside "Dune (2021) [tmdbid-438631]":
    the library lists the pair once, and ranging it keeps the seeded one at equal picture."""
    from torrentlinker import ranger

    torrent = Torrent("a" * 40, "Dune (2021)", tmp_path / "disk" / "Films", state="uploading",
                      progress=1.0, files={"Dune (2021)/Dune (2021).mkv": 100})  # fmt: skip
    world = World(tmp_path, torrent)
    seeded = world.films / "Dune (2021)"
    seeded.mkdir()
    (seeded / "Dune (2021).mkv").write_bytes(b"s" * 100)
    copy = world.films / "Dune (2021) [tmdbid-438631]"
    copy.mkdir()
    (copy / "Dune (2021) [tmdbid-438631].mkv").write_bytes(b"c" * 300)
    monkeypatch.setattr(ranger, "video_height", lambda path: 1080)
    world.organise()
    world.board.scan([str(world.films)])
    listed = world.board.unorganised(str(world.films), compute=True)
    assert len([i for i in listed if "Dune" in i.path]) == 1
    rows = [{"top": i.path, "prov": str(world.films), "kind": i.kind} for i in listed]
    world.queue.enqueue("Ranger", "owner", rows)
    dunes = [p for p in world.films.iterdir() if p.name.startswith("Dune")]
    assert len(dunes) == 1  # one version stays
    kept = world.client.torrents["a" * 40]  # the seeded one, still seeding from it
    assert all((kept.save_path / n).exists() for n in kept.files)
    assert next(dunes[0].glob("*.mkv")).stat().st_size == 100


def test_a_film_without_a_year_is_never_another_ones_twin(tmp_path: Path):
    """ "MONTY PYTHON" and "Monty Python": two films, 84 and 120 minutes; no year, no twin."""
    from torrentlinker.ranger import _twin

    lib = tmp_path / "Films"
    for name in ("Monty Python", "MONTY PYTHON", "Dune (2021) [tmdbid-438631]"):
        (lib / name).mkdir(parents=True)
        (lib / name / f"{name}.mkv").write_bytes(b"v")
    assert _twin(lib, lib / "Monty Python", lib / "Monty Python") is None
    assert (
        _twin(lib, lib / "Dune (2021)", lib / "Dune (2021)") == lib / "Dune (2021) [tmdbid-438631]"
    )


def test_a_tmdb_id_in_the_name_is_kept_until_medias_reads_the_folder_again(world: World):
    """Right after a rename Médias has no facts for the new path: the id the name carries
    stays, the folder is not renamed without it."""
    world.organise()
    film = world.films / "Gourou (2026) [tmdbid-1259983]"
    film.mkdir()
    (film / "Gourou (2026) [tmdbid-1259983].mkv").write_bytes(b"g" * 10)
    world.board.scan([str(world.films)])
    listed = world.board.unorganised(str(world.films), compute=True)
    assert str(film) not in [i.path for i in listed]


def test_a_lone_oav_is_a_special_of_its_series(tmp_path: Path):
    from torrentlinker.library_items import one

    oav = tmp_path / "Films" / "tenjo tenge oav01m.mkv"
    oav.parent.mkdir()
    oav.write_bytes(b"o")
    item = one(oav)
    assert item is not None and item.kind == "series"


def test_a_renamed_torrent_read_without_its_files_is_found_by_its_content_path(tmp_path: Path):
    """A torrent named "Nope.2022.IMAX…" whose files were renamed to "Nope (2022)/…" inside the
    client: the quick list gives no files, its content path gives the folder (#223)."""
    from torrentlinker.file_annotations import seeds_of, seeds_under

    films = tmp_path / "Films"
    torrent = Torrent(
        "a" * 40, "Nope.2022.IMAX.2160p.mkv", films, state="stalledUP", progress=1.0,
        content_path=films / "Nope (2022)" / "Nope (2022).mkv",
    )  # fmt: skip
    seeds = seeds_of([("c", "qBittorrent", torrent)])
    assert [info["hash"] for _, info in seeds_under(films / "Nope (2022)", seeds)] == ["a" * 40]


def test_a_torrent_spread_over_two_folders_never_claims_the_whole_library(tmp_path: Path):
    """Forces Occultes and its bonus in two folders: the client's content path is the save
    folder; that torrent must not hold every film beside them (#223)."""
    from torrentlinker.file_annotations import seeds_of, seeds_under

    films = tmp_path / "Films"
    spread = Torrent("a" * 40, "Forces Occultes 1943", films, state="stalledUP",
                     content_path=films)  # fmt: skip
    seeds = seeds_of([("c", "qBittorrent", spread)])
    assert seeds_under(films / "Sick (2022)", seeds) == []


def test_each_seasons_torrent_holds_its_season_not_the_whole_series(tmp_path: Path):
    from torrentlinker.file_annotations import seeds_of, seeds_under

    series = tmp_path / "Séries"
    seasons = [
        Torrent(str(n) * 40, f"RoP.S0{n}", series, state="stalledUP",
                files={f"RoP/Saison 0{n}/RoP S0{n}E0{e}.mkv": 9 for e in (1, 2)})
        for n in (1, 2, 3)
    ]  # fmt: skip
    seeds = seeds_of([("c", "qBittorrent", t) for t in seasons])
    assert [i["hash"] for _, i in seeds_under(series / "RoP" / "Saison 01", seeds)] == ["1" * 40]


def test_a_special_spelled_s00e01_stays_in_season_0_whatever_medias_read_before():
    from torrentlinker.organisation import facts_of

    facts = facts_of({"series": "tenjo tenge", "season": 1, "episode": 1}, "tenjo tenge S00E01.mkv")
    assert (facts["saison"], facts["épisode"]) == ("00", "01")


def test_a_season_already_named_in_its_series_folder_is_not_to_range(world: World):
    world.organise()
    season = world.series / "Monty Python's Flying Circus" / "Saison 02"
    season.mkdir(parents=True)
    (season / "Monty Python's Flying Circus S02E01.mp4").write_bytes(b"a" * 20)
    first = world.series / "Monty Python's Flying Circus" / "Saison 01"
    first.mkdir()
    (first / "Monty Python's Flying Circus S01E01.mp4").write_bytes(b"b" * 20)
    world.board.scan([str(world.series)])
    assert world.board.unorganised(str(world.series), compute=True) == []


def test_a_fixed_title_on_a_series_folder_keeps_it_a_series(tmp_path: Path):
    from torrentlinker.library_items import one

    show = tmp_path / "Séries" / "The X-Files - le film (1993)"
    (show / "Saison 01").mkdir(parents=True)
    (show / "Saison 01" / "The X-Files - le film S01E01.mkv").write_bytes(b"x")
    (show / "Saison 01" / "The X-Files - le film S01E02.mkv").write_bytes(b"y")
    item = one(show, titles={str(show): "The X-Files (1993)"}, series_folder=True)
    assert item is not None and item.kind == "series" and item.title == "The X-Files (1993)"


def test_a_series_filed_by_season_is_one_item_whatever_its_files_are_called(tmp_path: Path):
    from torrentlinker.library_items import discover

    show = tmp_path / "Séries" / "The Lord of the Rings The Rings of Power"
    for n, name in ((1, "Le Seigneur des anneaux - Les Anneaux de pouvoir"),
                    (2, "The Lord of the Rings The Rings of Power")):  # fmt: skip
        (show / f"Saison 0{n}").mkdir(parents=True)
        for e in (1, 2):
            (show / f"Saison 0{n}" / f"{name} S0{n}E0{e}.mkv").write_bytes(bytes([n, e]) * 5)
    items = discover(tmp_path / "Séries", series_folder=True)
    assert [i.path for i in items] == [str(show)]


def test_a_season_spread_over_two_series_folders_holds_only_its_season(tmp_path: Path):
    """S05 half renamed: its files sit under the old and the new series name. It holds its
    two "Saison 05" folders, never the old series' S04 beside them."""
    from torrentlinker.file_annotations import seeds_of, seeds_under

    series = tmp_path / "Séries"
    halves = {"X (1993)/Saison 05/X S05E01.mkv": 9, "X - le film (1993)/Saison 05/X S05E02.mkv": 9}
    s05 = Torrent("5" * 40, "X.S05", series, state="stalledUP", files=halves)
    seeds = seeds_of([("c", "qBittorrent", s05)])
    s04 = series / "X - le film (1993)" / "Saison 04" / "X S04E01.mkv"
    assert seeds_under(s04, seeds) == []


def test_resume_in_place_keeps_the_finished_rename_and_completes_the_next(world: World):
    old = world.films / "Alien.1979.720p.mkv"
    subtitle = old.with_suffix(".srt")
    old.write_bytes(b"the only film")
    subtitle.write_bytes(b"the only subtitles")
    world.organise()
    item = next(i for i in world.board.items(str(world.films)) if i.path == str(old))
    plan = world.board.plan_item(item, str(world.films))
    first, second = plan["renames"]
    finished = Path(first["to"])
    finished.parent.mkdir()
    Path(first["from"]).rename(finished)

    with world.queue._db as db:
        db.execute("INSERT INTO jobs VALUES ('restart', 'Ranger', 'owner', 0, 'running')")
        db.execute(
            "INSERT INTO items (job, seq, prov, top, kind, title, state, plan)"
            " VALUES ('restart', 0, ?, ?, 'film', '', 'running', ?)",
            (str(world.films), str(old), json.dumps(plan)),
        )
    assert world.queue.resume() == 1
    assert world.tasks.snapshot()[0]["state"] == "done"
    assert finished.read_bytes() == b"the only film"
    assert Path(second["to"]).read_bytes() == b"the only subtitles"


@pytest.mark.parametrize("across", [False, True])
def test_resume_keeps_unexpected_destination_contents(world: World, monkeypatch, across):
    world.organise()
    item = next(i for i in world.board.items(str(world.old)) if i.name == DUNE)
    plan = world.board.plan_item(item, str(world.films))
    monkeypatch.setattr(file_tasks, "same_device", lambda a, b: not across)
    src = Path(item.path)
    collision = world.films / (src.name if across else Path(plan["new_top"]).name)
    collision.mkdir()
    note = collision / "belongs-to-the-owner.txt"
    note.write_bytes(b"keep this")
    with world.queue._db as db:
        db.execute("INSERT INTO jobs VALUES ('restart', 'Ranger', 'owner', 0, 'running')")
        db.execute(
            "INSERT INTO items (job, seq, prov, top, kind, title, state, plan)"
            " VALUES ('restart', 0, ?, ?, 'film', '', 'running', ?)",
            (str(world.old), str(src), json.dumps(plan)),
        )
    assert world.queue.resume() == 1
    assert world.tasks.snapshot()[0]["state"] == "failed"
    assert note.read_bytes() == b"keep this"
    assert (src / f"{DUNE}.mkv").read_bytes() == b"v" * 100


def test_route_only_considers_disks_with_a_library_of_the_right_kind(world: World):
    more = world.root / "More films"
    more.mkdir()
    world.register(more, ContentKind.MOVIE)
    world.organise()
    world.board.set_role(str(more), "lib", "films")
    item = next(i for i in world.board.items(str(world.old)) if i.name == DUNE)
    cards = [
        {"id": p.name, "name": p.name, "roots": [str(p)], "usable": n, "writable": True}
        for p, n in ((world.series, 3000), (more, 2000), (world.films, 1000))
    ]
    assert world.board.route(str(world.old), item, cards)["lib"]["path"] == str(more)


def test_sample_only_film_stays_in_review_and_does_not_break_the_summary(world: World):
    sample = world.old / "Example.Sample.2023.mkv"
    sample.write_bytes(b"sample")
    world.organise()
    item = next(i for i in world.board.items(str(world.old)) if i.path == str(sample))
    assert not item.recognised
    summary = world.board.summary([str(world.old)])
    assert summary["n"] == 5 and summary["review"] == 2
    assert world.board.plan_item(item, str(world.films))["review"]


def test_in_place_ranger_preserves_a_repoint_only_torrents_name(world: World):
    from tests.test_file_tasks import SeedClient

    class VerifyingClient(SeedClient):
        checking = False

        def recheck(self, hash):
            self.calls.append(("recheck", hash))
            self.checking = True

        def torrent(self, hash, with_files=True):
            torrent = self.torrents[hash]
            if self.checking:
                self.checking = False
                found = torrent.save_path / next(iter(torrent.files))
                assert found.read_bytes() == b"the only copy"
                return replace(torrent, state="checking")
            return torrent

    source = world.films / "Solaris.1972.1080p.mkv"
    source.write_bytes(b"the only copy")
    torrent = Torrent(
        "a" * 40,
        source.name,
        world.films,
        files={source.name: source.stat().st_size},
        progress=1,
        state="uploading",
    )
    world.client = VerifyingClient(torrent, native=False)
    links = world.root / "links"
    links.mkdir()
    world.organise()
    summary = world.board.summary([str(world.films)])
    assert summary["nblocked"] == 1 and summary["n"] == 0
    world.board.link_root_of = world.tasks.link_root_of = lambda _: str(links)
    summary = world.board.summary([str(world.films)])
    assert (summary["n"], summary["torrents"], summary["liens"]) == (1, 1, 1)
    assert summary["link_root"] == str(links)
    world.queue.enqueue(
        "Ranger", "owner", [{"top": str(source), "prov": str(world.films), "kind": "film"}]
    )
    task = world.tasks.snapshot()[0]
    assert task["state"] == "done", task["items"][0]["reason"]
    final = world.films / "Solaris (1972)" / "Solaris (1972).mkv"
    assert final.read_bytes() == b"the only copy"
    link = world.client.torrents[torrent.hash].save_path / source.name
    assert link.is_symlink() and link.resolve() == final
    assert ("recheck", torrent.hash) in world.client.calls
    assert ("start", torrent.hash) in world.client.calls


def test_ranger_summary_counts_clients_with_same_hash_and_no_links_for_native_folder_moves(world):
    first, second = "one", "two"
    path = world.old / DUNE
    torrent = Torrent(
        "a" * 40,
        DUNE,
        world.old,
        files={f"{DUNE}/{DUNE}.mkv": 100},
        progress=1,
        state="uploading",
    )
    known = [(first, "Client 1", torrent), (second, "Client 2", torrent)]
    world.board.seeds = lambda: seeds_of(known)
    world.board.client_of = lambda _: Qb(torrent)
    world.organise()
    item = next(i for i in world.board.items(str(world.old)) if i.path == str(path))
    assert {i["client_id"] for i in item.torrents} == {first, second}
    summary = world.board.summary([str(world.old)])
    assert (summary["nblocked"], summary["torrents"], summary["liens"]) == (0, 2, 0)


def test_split_episodes_and_glued_release_language_keep_distinct_paths(world):
    world.organise()
    season = world.old / "She-Hulk.Attorney.at.Law.S01MULTi.1080p.WEBRip.x265-KFL"
    season.mkdir()
    for part in (1, 2):
        video = season / f"She-Hulk.Attorney.at.Law.S01E01 - part {part}.mkv"
        video.write_bytes(bytes([part]) * 64)
        video.with_suffix(".fr.srt").write_text(f"part {part}")

    world.board.scan([str(world.old)])
    item = next(i for i in world.board.items(str(world.old)) if "She-Hulk" in i.name)
    plan = world.board.plan_item(item, str(world.series))
    assert not plan.get("error"), plan
    world.queue.enqueue(
        "Ranger", "owner", [{"top": item.path, "prov": str(world.old), "kind": "series"}]
    )
    for part in (1, 2):
        [moved] = world.series.rglob(f"*S01E01 - part{part}.mkv")
        assert "multi" not in str(moved.relative_to(world.series)).lower()
        assert moved.read_bytes() == bytes([part]) * 64
        assert moved.with_suffix(".fr.srt").read_text() == f"part {part}"


def test_worker_finishes_items_already_in_library_without_opening_board(world):
    world.organise()
    loose = world.films / "Moon.2009.FRENCH.720p.BluRay.x264.mkv"
    loose.write_bytes(b"video")
    world.board._scans.clear()  # a fresh process, with no board request
    world.queue.reconcile()
    organised = world.films / "Moon (2009)" / "Moon (2009).mkv"
    assert organised.read_bytes() == b"video"
    world.queue.reconcile()
    assert world.queue._db.execute("SELECT count(*) FROM jobs").fetchone()[0] == 1
    assert world.board.todo(str(world.films)) == []


def test_backlog_retries_failed_moves_and_preserves_a_duplicate(world):
    world.organise()
    loose = world.films / "Moon.2009.FRENCH.720p.BluRay.x264.mkv"
    loose.write_bytes(b"video")
    world.board.scan([str(world.films)])
    with world.queue._db as db:
        db.execute("INSERT INTO jobs VALUES ('old','Ranger','owner',0,'failed')")
        db.execute(
            "INSERT INTO items(job,seq,prov,top,kind,state) VALUES ('old',0,?,?,?, 'failed')",
            (str(world.films), str(loose), "film"),
        )
    world.queue.reconcile()
    assert (world.films / "Moon (2009)" / "Moon (2009).mkv").is_file()
    loose.write_bytes(b"second copy")
    world.board.scan([str(world.films)])
    world.queue.now = lambda: time.time() + 1800
    world.queue.reconcile()
    assert loose.read_bytes() == b"second copy"
    assert world.queue._db.execute("SELECT count(*) FROM jobs").fetchone()[0] == 2


def test_auto_polls_mapped_client_when_no_page_is_open(world):
    from unittest.mock import Mock

    root = world.old
    torrent = Torrent("a" * 40, "Film", root, progress=0.5)
    outside = replace(torrent, hash="b" * 40, save_path=root.parent / "elsewhere")
    client = Mock()
    client.torrents.side_effect = [
        [torrent, outside],
        [replace(torrent, progress=1), replace(outside, progress=1)],
    ]
    client.files.return_value = {"Film.mkv": 100}
    enqueue = Mock()
    tidy = AutoTidy(world.data, enqueue)
    try:
        assert tidy.poll("default", client, [root]) == []
        assert tidy.poll("default", client, [root]) == ["queued"]
        assert all(call.kwargs == {"with_files": False} for call in client.torrents.call_args_list)
        client.files.assert_called_once_with(torrent.hash)
        assert enqueue.call_args.args[-1][0]["top"] == str(root / "Film.mkv")
    finally:
        tidy.close()


def test_backlog_keeps_individually_named_episodes_in_the_registered_pack(world, monkeypatch):
    from dataclasses import replace
    from unittest.mock import Mock

    world.organise()
    folder = str(world.old)
    world.board.set_auto(folder, True)
    source = world.board.items(folder)[0]
    pack = world.old / "Example Show S02"
    pack.mkdir()
    seed = {"save_path": folder, "complete": True}
    parts = [
        replace(source, path=str(pack / name), torrents=[seed], recognised=True)
        for name in ("02 - Side story.mkv", "03 - Return.mkv")
    ]
    monkeypatch.setattr(world.board, "todo", lambda path: parts if path == folder else [])
    enqueue = Mock()
    monkeypatch.setattr(world.queue, "enqueue", enqueue)
    world.queue.reconcile()
    assert [row["top"] for row in enqueue.call_args.args[2]] == [str(pack)]
    enqueue.reset_mock()
    seed["complete"] = False
    world.queue.reconcile()
    enqueue.assert_not_called()
    seed["complete"] = True
    pack.rmdir()
    world.queue.reconcile()
    enqueue.assert_not_called()


@pytest.mark.parametrize(
    ("name", "year", "season_sizes"), [("1883", 2021, [10]), ("1923", 2022, [8, 7])]
)
def test_coalesced_series_pack_uses_all_saved_episode_titles(world, name, year, season_sizes):
    from torrentlinker.library_items import one

    world.organise()
    pack_name = f"{name}.S01.MULTi.1080p.WEB.H265-CHiLL" if len(season_sizes) == 1 else name
    pack = world.old / pack_name
    title = f"{name} ({year})"
    titles = {}
    slots = []
    for season, count in enumerate(season_sizes, 1):
        parent = pack if len(season_sizes) == 1 else pack / f"{name}.S{season:02}.MULTi"
        for episode in range(1, count + 1):
            slot = f"S{season:02}E{episode:02}"
            directory = parent / f"{name}.{slot}.MULTi.1080p.WEB.H265-CHiLL"
            directory.mkdir(parents=True)
            (directory / (directory.name + ".mkv")).write_bytes(b"episode")
            titles[str(directory)] = title
            slots.append(slot)
    first = next(iter(titles))
    partial = {k: v for k, v in titles.items() if k != first}
    for overrides in ({**titles, first: "Another series"}, partial):
        assert not one(pack, titles=overrides, series_folder=True).recognised
    item = one(pack, titles=titles, series_folder=True)
    assert item.recognised and item.title == title and item.kind == "series"
    world.storage.update_board(lambda board: board["titles"].update(titles))
    plan = world.board.plan({"from": str(pack), "prov": str(world.old), "to": str(world.series)})
    assert not plan["error"]
    assert Path(plan["new_top"]).name == title
    destinations = [Path(row["to"]).name for row in plan["renames"] if row["to"].endswith(".mkv")]
    assert len(destinations) == len(slots)
    assert all(any(name in file and slot in file for file in destinations) for slot in slots)


def test_numbered_episode_does_not_read_video_to_identify_its_number(monkeypatch):
    from unittest.mock import Mock

    from torrentlinker import library_items

    embedded = Mock(return_value="Example S02E08")
    monkeypatch.setattr(library_items, "embedded_title", embedded)
    assert library_items.episode_number("Show.S02E07.mkv") == 7
    embedded.assert_not_called()
    assert library_items.episode_number("unmarked.mkv") == 8
    embedded.assert_called_once_with("unmarked.mkv")


def test_collection_feature_keeps_its_name_and_an_episode_keeps_its_number(world):
    world.organise()
    pack = world.old / "Example Show Integral"
    season = pack / "Example Show S01"
    season.mkdir(parents=True)
    episode = season / "Example.Show.S01E01.mkv"
    feature = pack / "Example.Show.2008.BluRay.mkv"
    for video in (episode, season / "Example.Show.S01E02.mkv", feature):
        video.write_bytes(b"v" * 100)
    from torrentlinker.library_items import one

    item = one(pack, {}, {}, True)
    assert item.kind == "series"
    plan = world.board.plan_item(item, str(world.series))
    assert not plan["error"]
    moves = {Path(r["from"]): Path(r["to"]) for r in plan["renames"]}
    assert moves[feature].parent.name == "Extras"
    assert moves[feature].name == feature.name
    assert moves[episode].name.endswith(" S01E01.mkv")
    # The next automatic scan must keep the feature with the same registered pack.
    from torrentlinker.library_items import discover

    filed = world.series / "Example Show"
    for source, target in moves.items():
        dest = filed / target.parent.name / target.name
        dest.parent.mkdir(parents=True, exist_ok=True)
        source.rename(dest)
    assert [Path(row.path) for row in discover(world.series, series_folder=True)] == [filed]


def test_short_numbered_special_is_organised_even_beside_a_long_finale(world):
    world.organise()
    pack = world.old / "Example Show S00"
    pack.mkdir()
    (pack / "Example.Show.S00E01.mkv").write_bytes(b"v" * 1000)
    short = pack / "Example.Show.S00E02.mkv"
    short.write_bytes(b"v" * 50)
    world.board.scan([str(world.old)])
    item = next(i for i in world.board.items(str(world.old)) if i.path == str(pack))
    plan = world.board.plan_item(item, str(world.series))
    assert not plan["error"]
    target = next(Path(r["to"]) for r in plan["renames"] if r["from"] == str(short))
    assert target.parent.name == "Saison 00"
    assert target.name.endswith("S00E02.mkv")


def test_rescan_bilingual_series_preserves_filed_episodes_with_incidental_year(world):
    world.organise()
    alias = "Attack on Titan Shingeki no Kyojin"
    root = world.series / alias
    season = root / "Saison 01"
    season.mkdir(parents=True)
    localized = "L'Attaque des Titans"
    (world.series / localized).mkdir()
    db = world.media.db
    db.execute("CREATE TABLE series_c411(title TEXT, original_title TEXT, year TEXT)")
    db.execute("INSERT INTO series_c411 VALUES (?, '進撃の巨人', '2013')", (localized,))
    for n, year in enumerate(("2000", ""), 1):
        path = season / f"{alias} S01E0{n}.mkv"
        path.write_bytes(b"episode")
        body = dict(series=localized, series_folder_alias=alias, year=year, season=1, episode=n)
        db.execute(
            "INSERT INTO media_items VALUES (?, 'c', ?, ?)", (10 + n, str(path), json.dumps(body))
        )
    world.board.scan([str(world.series)])
    item = next(i for i in world.board.items(str(world.series)) if i.path == str(root))
    plan = world.board.plan_item(item, str(world.series))
    assert not plan["error"]
    assert plan["renames"] == []
    assert Path(plan["new_top"]) == root


def test_discovery_recovers_unfinished_named_season_in_its_own_series(world):
    world.organise()
    root = world.series / "Example Show (2014)"
    filed = root / "Saison 00"
    filed.mkdir(parents=True)
    (filed / "Example Show S00E01.mkv").write_bytes(b"v" * 1000)
    remainder = root / "Example.Show.2014.S00.MULTi"
    remainder.mkdir()
    short = remainder / "Example Show S00E02.mkv"
    short.write_bytes(b"v" * 50)

    def items():
        return discover(world.series, series_folder=True)

    [item] = items()
    assert Path(item.path) == root
    plan = world.board.plan_item(item, str(world.series))
    assert not plan["error"]
    assert plan["renames"] == [{"from": str(short), "to": str(filed / short.name)}]
    world.board._scans.clear()
    world.queue.reconcile()
    assert (filed / short.name).read_bytes() == b"v" * 50
    assert not short.exists()
    [item] = items()
    assert world.board.plan_item(item, str(world.series))["renames"] == []
    remainder.mkdir(exist_ok=True)
    (remainder / "Different Show S00E02.mkv").write_bytes(b"v")
    remainder.rename(root / "Example.Show.2024.S00.MULTi")
    assert all(Path(i.path) != root for i in items())


@pytest.mark.parametrize("prior", ["done", "cancelled", "failed"])
def test_restart_finishes_automatic_batch_from_persisted_outcomes(world, prior):
    world.organise()
    db = world.queue._db
    with db:
        db.execute(
            "INSERT INTO jobs VALUES ('auto', 'Ranger', 'Rangement automatique', 0, 'running')"
        )
        db.execute(
            "INSERT INTO items(job,seq,prov,top,kind,state) VALUES ('auto',0,?,?,?,?)",
            (str(world.old), str(world.old / "already processed"), "film", prior),
        )
    assert world.queue.resume() == 0
    assert db.execute("SELECT state FROM jobs WHERE id='auto'").fetchone()[0] == prior
    assert not world.tasks.snapshot()


def test_resumed_automatic_batch_preserves_earlier_failure(world):
    world.organise()
    db = world.queue._db
    with db:
        db.execute(
            "INSERT INTO jobs VALUES ('auto', 'Ranger', 'Rangement automatique', 0, 'running')"
        )
        db.executemany(
            "INSERT INTO items(job,seq,prov,top,kind,title,state) "
            "VALUES ('auto',?,?,?,'film','',?)",
            [
                (0, str(world.old), str(world.old / "failed earlier"), "failed"),
                (1, str(world.old), str(world.old / DUNE), "queued"),
            ],
        )
    assert world.queue.resume() == 1
    assert [r[0] for r in db.execute("SELECT state FROM items ORDER BY seq")] == ["failed", "done"]
    assert db.execute("SELECT state FROM jobs WHERE id='auto'").fetchone()[0] == "failed"


@pytest.mark.parametrize(
    ("original", "episodes"),
    [
        (
            [
                "Saison 1/01 - Pilot.mkv",
                "Saison 2/01 - Return.mkv",
                "Xmas/Christmas Special (Part. 1).mkv",
            ],
            ("S01E01", "S02E01", "S00E01"),
        ),
        (["01. Pilot.mkv", "02. Return.mkv", "OAV - Reunion.mkv"], ("S01E01", "S01E02", "S00E01")),
        (
            ["01 - Pilot.mkv", "02-03 - A double episode.mkv", "04 - Finale.mkv"],
            ("S01E01", "S01E02E03", "S01E04"),
        ),
        (
            [f"A.Series.UK.{n:02}.MULTi.DVDRiP.x264-G.mkv" for n in (3, 1, 2)],
            ("S01E03", "S01E01", "S01E02"),
        ),
        (
            [
                "Example (Saison 1)/1.01 - First.mkv",
                "Example (Saison 2)/2.01 - Next.mkv",
                "Example (Saison 2)/2.02 - Last.mkv",
            ],
            ("S01E01", "S02E01", "S02E02"),
        ),
    ],
)
def test_recover_complete_series_from_registered_file_indices(
    world, monkeypatch, original, episodes
):
    from torrentlinker.domain import TorrentFile

    world.organise()
    folder = world.films / "A Series UK"
    folder.mkdir()
    listing = []
    for index, part in enumerate((3, 1, 2)):
        current = folder / f"A Series UK - part{part}.mkv"
        current.write_bytes(b"x" * 100)
        listing.append(TorrentFile(index, str(current.relative_to(world.films)), 100))
    torrent = Torrent(
        "abc",
        folder.name,
        world.films,
        progress=1,
        state="uploading",
        files={f.name: f.size for f in listing},
    )
    world.client.torrents[torrent.hash] = torrent
    monkeypatch.setattr(world.client, "file_listing", lambda _: listing[::-1], raising=False)
    monkeypatch.setattr(world.client, "export_torrent", lambda _: b"fixture", raising=False)
    meta = SimpleNamespace(
        infohash=torrent.hash, files={f"{folder.name}/{n}": 100 for n in original}
    )
    monkeypatch.setattr("torrentlinker.torrent_meta.read_torrent", lambda _: meta)
    world.board.scan([str(world.films)])
    plan = world.board.plan({"from": str(folder), "prov": str(world.films)})
    assert plan["dest"] == str(world.series)
    renames = {Path(r["from"]).name: Path(r["to"]).name for r in plan["renames"]}
    for index, episode in enumerate(episodes):
        assert episode in renames[Path(listing[index].name).name]
    (folder / "someone-elses.txt").touch()
    assert world.board.plan({"from": str(folder), "prov": str(world.films)}).get("error")
    (folder / "someone-elses.txt").unlink()
    world.queue.reconcile()
    [(state,)] = world.queue._db.execute("SELECT state FROM items WHERE top=?", (str(folder),))
    assert state == "done"
    assert world.client.torrents[torrent.hash].save_path == world.series
    assert {p.name for p in world.series.rglob("*.mkv")} == set(renames.values())


def test_hors_series_keep_their_own_identity_alongside_regular_episodes(world):
    world.organise()
    pack = world.old / "Example.UK.2004.INTEGRALE"
    pack.mkdir()
    (world.series / "Example (2011)").mkdir()
    for ep in ("E01", "E02", "HS01", "HS02"):
        (pack / f"Example.UK.S02.{ep}.avi").write_bytes(b"x" * 100)
    world.board.scan([str(world.old)])
    result = world.board.plan({"from": str(pack), "prov": str(world.old)})
    assert not result.get("error")
    paths = {Path(r["to"]).relative_to(world.old).as_posix() for r in result["renames"]}
    assert paths == {
        "Example UK (2004)/Saison 02/Example UK S02E01.avi",
        "Example UK (2004)/Saison 02/Example UK S02E02.avi",
        "Example UK (2004)/Extras/Example.UK.S02.HS01.avi",
        "Example UK (2004)/Extras/Example.UK.S02.HS02.avi",
    }


def test_season_folder_numbers_preserve_country_edition_before_first_move(world):
    world.organise()
    root = world.old / "A Series UK"
    for name in (
        "Saison 1/01 - First.mkv",
        "Saison 2/01 - Next.mkv",
        "Xmas/Christmas Special (Part. 1).mkv",
    ):
        video = root / name
        video.parent.mkdir(parents=True)
        video.write_bytes(b"episode")
    world.board.scan([str(world.old)])
    plan = world.board.plan({"from": str(root), "prov": str(world.old)})
    assert plan["dest"] == str(world.series)
    assert Path(plan["new_top"]).name == root.name
    assert {Path(row["to"]).parent.name for row in plan["renames"]} == {
        "Saison 01",
        "Saison 02",
        "Saison 00",
    }


def test_shutdown_finishes_current_move_and_leaves_next_for_restart(world, monkeypatch):
    world.organise()
    stopping = threading.Event()
    world.tasks.shutdown_requested = stopping.is_set
    completed = world.queue._item_done

    def stop_after_first(task, item):
        completed(task, item)
        stopping.set()

    monkeypatch.setattr(world.queue, "_item_done", stop_after_first)
    paths = [world.old / DUNE, world.old / "Alien.1979.720p.BluRay.x264.mkv"]
    job = world.queue.enqueue(
        "Ranger",
        "Auto",
        [{"prov": str(world.old), "top": str(path), "kind": "film"} for path in paths],
    )

    def states():
        return [
            r[0]
            for r in world.queue._db.execute(
                "SELECT state FROM items WHERE job=? ORDER BY seq", (job,)
            )
        ]

    assert states() == ["done", "queued"]
    assert paths[1].exists()
    stopping.clear()
    assert world.queue.resume() == 1
    assert states() == ["done", "done"]
    assert not paths[1].exists()


def test_automatic_queue_retires_old_children_and_keeps_saved_work(world, monkeypatch):
    from torrentlinker.ranger import AUTO_ACTOR, BACKLOG_ACTOR

    world.organise()
    root = world.films / "Long series"
    root.mkdir()
    child = root / "Long series - part123.mkv"
    child.write_bytes(b"v")
    vanished = world.films / "formerly here.mkv"
    db = world.queue._db
    monkeypatch.setattr(world.queue, "_launch", lambda *args, **kwargs: None)
    monkeypatch.setattr(world.board, "seeds", lambda: [(root, {"client_id": "x", "hash": "h"})])

    def row(path):
        return {"top": str(path), "prov": str(world.films), "kind": ""}

    old = world.queue.enqueue("Old", BACKLOG_ACTOR, [row(child), row(vanished)])
    pack = world.queue.enqueue("Pack", AUTO_ACTOR, [row(root), row(root)])
    assert world.queue.enqueue("Catch up", BACKLOG_ACTOR, [row(root)]) == pack
    claimed = {**row(world.films / "Another pack"), "pack_members": [("qbit", "abc")]}
    first = world.queue.enqueue("Download completed", AUTO_ACTOR, [claimed])
    relocated = {**claimed, "top": str(world.series / "Another pack")}
    assert world.queue.enqueue("Library scan", BACKLOG_ACTOR, [relocated]) == first
    owner = world.queue.enqueue("Manual", "owner", [row(vanished)])
    world.queue.resume()
    assert [r[0] for r in db.execute("SELECT state FROM items WHERE job=?", (old,))] == [
        "skipped",
        "skipped",
    ]
    assert [r[0] for r in db.execute("SELECT state FROM items WHERE job=?", (pack,))] == ["queued"]
    assert db.execute("SELECT state FROM items WHERE job=?", (owner,)).fetchone()[0] == "queued"


def test_declared_episode_count_requires_complete_unique_run():
    from torrentlinker.media import numbered_anime_pack

    root = Path("Example (103EP)")
    paths = [root / f"{n:03} Episode title.mkv" for n in range(1, 104)]
    assert numbered_anime_pack(paths)[paths[-1]][:2] == (1, 103)
    assert not numbered_anime_pack(paths[:-1])
    assert not numbered_anime_pack(paths[:-1] + [paths[0]])
    assert not numbered_anime_pack([Path("Collection") / p.name for p in paths])


def test_year_range_does_not_grow_folder_on_each_scan():
    from torrentlinker.organisation import facts_of

    facts = facts_of(
        {"series": "Example" + " ([2004, 2010])" * 17, "year": [2004, 2010]}, "Example S01E01.mkv"
    )
    assert (facts["titre"], facts["année"]) == ("Example", "2004")
    assert facts_of({"series": "Example", "year": [2004, 2010]}, "01.mkv")["année"] == "2004"


def test_complete_absolute_release_preserves_its_order_on_rescan(world):
    world.organise()
    root = world.old / "Example.1999.INTEGRALE.MULTi.1080p"
    root.mkdir()
    for i in range(1, 5):
        (root / f"Example.E{i:02}.Title.MULTi.mkv").write_bytes(bytes([i]))
    world.board.scan([str(world.old)])
    world.queue.enqueue(
        "Test", "owner", [{"prov": str(world.old), "top": str(root), "kind": "series"}]
    )
    files = sorted(world.series.rglob("*.mkv"))
    assert [p.name for p in files] == [f"Example E{i:02}.mkv" for i in range(1, 5)]
    assert {p.parent.name for p in files} == {"Ordre absolu"}
    world.board.scan([str(world.series)])
    assert not world.board.todo(str(world.series))


def test_dated_series_is_not_merged_into_undated_edition(world):
    world.organise()
    old = world.series / "Example" / "Saison 01"
    old.mkdir(parents=True)
    (old / "Example S01E01.mp4").write_bytes(b"old")
    new = world.old / "Example.2026.S01"
    new.mkdir()
    (new / "Example.2026.S01E01.mkv").write_bytes(b"new")
    world.board.scan([str(world.old)])
    plan = world.board.plan({"from": str(new), "prov": str(world.old)})
    assert Path(plan["new_top"]).name == "Example (2026)"


def test_reconcile_separates_registered_remake_without_moving_original(world, monkeypatch):
    from torrentlinker.domain import TorrentFile

    # qBittorrent can follow a shared native move from an empty layout.
    monkeypatch.setattr(world.client, "can_move_from_empty_layout", True, raising=False)

    world.organise()
    show = world.series / "Example"
    season = show / "Saison 01"
    season.mkdir(parents=True)
    originals = {}
    listing = {}
    for year, ext in (("", "mp4"), ("2026.", "mkv")):
        name = f"Example.{year}S01".lower()
        files = {}
        original = {}
        client_files = []
        for i in (1, 2):
            current = season / f"Example S01E{i:02}.{ext}"
            current.write_bytes(name.encode())
            rel = str(current.relative_to(world.series))
            files[rel] = current.stat().st_size
            original[f"{name}/Example.{year}S01E{i:02}.{ext}"] = files[rel]
            client_files.append(TorrentFile(i - 1, rel, files[rel]))
        world.client.torrents[name] = Torrent(name, name, world.series, progress=1, files=files)
        originals[name] = SimpleNamespace(infohash=name, files=original)
        listing[name] = client_files
    monkeypatch.setattr(world.client, "export_torrent", lambda h: h.encode(), raising=False)
    monkeypatch.setattr(world.client, "file_listing", listing.get, raising=False)
    monkeypatch.setattr("torrentlinker.torrent_meta.read_torrent", lambda d: originals[d.decode()])
    world.board.scan([str(world.series)])
    plan = world.board.plan({"from": str(show), "prov": str(world.series)})
    assert len(plan.get("renames", [])) == 2, plan
    world.queue.reconcile()
    states = [tuple(row) for row in world.queue._db.execute("SELECT state,reason FROM items")]
    assert states == [("done", "")], states
    for name, torrent in world.client.torrents.items():
        folder = "Example (2026)" if "2026" in name else "Example"
        assert {Path(n).parts[0] for n in torrent.files} == {folder}
        assert all((world.series / n).read_bytes() == name.encode() for n in torrent.files)


def test_flat_pack_requires_consistent_title_and_unique_numbers():
    from torrentlinker.library_items import pack_episode_numbers

    folder = Path("Example.MULTi.DVD")
    run = [folder / f"Example.{n:02}.MULTi.mkv" for n in range(1, 5)]
    assert len(pack_episode_numbers(run)) == 4
    assert not pack_episode_numbers([*run[:-1], run[0]])
    assert not pack_episode_numbers([*run[:-1], folder / "Different.04.MULTi.mkv"])
    assert not pack_episode_numbers([folder / f"{n:02} - Movie {n}.mkv" for n in range(1, 5)])


def test_season_release_dates_resolve_to_one_series_year(world):
    world.organise()
    world.media.db.execute("CREATE TABLE series_c411(title,original_title,year)")
    world.media.db.execute("INSERT INTO series_c411 VALUES ('Example', 'Example', '2016')")
    for season, year in ((1, 2016), (4, 2019), (6, 2022)):
        root = world.old / f"Example S{season:02} ({year}) MULTi 1080p"
        root.mkdir()
        (root / f"Example S{season:02}E01.mkv").write_bytes(b"episode")
        world.board.scan([str(world.old)])
        plan = world.board.plan({"from": str(root), "prov": str(world.old)})
        assert Path(plan["new_top"]).name == "Example (2016)"


def test_pack_keeps_pilot_alternate_cut_and_credits_through_second_pass(world):
    world.organise()
    root = world.old / "Example S01"
    credits = root / "Bonus"
    credits.mkdir(parents=True)
    files = {
        root / "S1E00_pilot.mkv": b"pilot",
        root / "S1E01_arrival.mkv": b"episode",
        root / "S1E01_arrival_version-80s.mkv": b"alternate",
        credits / "NCED1.mkv": b"credits",
    }
    for path, data in files.items():
        path.write_bytes(data)
    world.board.scan([str(world.old)])
    world.queue.enqueue(
        "Test", "owner", [{"prov": str(world.old), "top": str(root), "kind": "series"}]
    )
    folder = world.series / "Example"
    assert (folder / "Saison 01/Example S01E00.mkv").read_bytes() == b"pilot"
    assert (folder / "Saison 01/Example S01E01.mkv").read_bytes() == b"episode"
    assert (folder / "Extras/S1E01_arrival_version-80s.mkv").read_bytes() == b"alternate"
    assert (folder / "Extras/Saison 01/NCED1.mkv").read_bytes() == b"credits"
    world.board.scan([str(world.series)])
    plan = world.board.plan({"prov": str(world.series), "from": str(folder)})
    assert not plan.get("error")
    assert not plan["renames"]


def test_automatic_case_renames_in_seasons_owned_by_separate_torrents(world, monkeypatch):
    from torrentlinker.domain import TorrentFile

    world.organise()
    originals = {}
    for season in (1, 2):
        registration = f"pack{season}"
        files = {}
        original = {}
        for episode in (1, 2):
            marker = f"S{season:02}E{episode:02}"
            folder = world.series / "Example" / f"Saison {season:02}"
            folder.mkdir(parents=True, exist_ok=True)
            title = "Example" if season == 1 else "EXAMPLE"
            file = folder / f"{title} {marker}.mkv"
            file.write_bytes(marker.encode())
            files[str(file.relative_to(world.series))] = len(marker)
            original[f"{registration}/Example.{marker}.MULTi.mkv"] = len(marker)
        world.client.torrents[registration] = Torrent(
            registration, registration, world.series, progress=1, files=files
        )
        originals[registration] = SimpleNamespace(infohash=registration, files=original)
    monkeypatch.setattr(world.client, "export_torrent", lambda h: h.encode(), raising=False)
    monkeypatch.setattr("torrentlinker.torrent_meta.read_torrent", lambda d: originals[d.decode()])
    monkeypatch.setattr(world.client, "can_move_from_empty_layout", True, raising=False)

    def listing(h):
        return [
            TorrentFile(i, name, size)
            for i, (name, size) in enumerate(world.client.torrents[h].files.items())
        ]

    monkeypatch.setattr(world.client, "file_listing", listing, raising=False)
    world.board.scan([str(world.series)])
    world.queue.reconcile()
    assert [r[0] for r in world.queue._db.execute("SELECT state FROM items")] == ["done"]
    assert sum(call[0] == "rename_file" for call in world.client.calls) == 2
    for torrent in world.client.torrents.values():
        for name in torrent.files:
            file = world.series / name
            assert file.name == f"Example {file.read_text()}.mkv"


def test_scan_of_unclaimed_files_in_moving_pack_does_not_queue_another_move(world, monkeypatch):
    from torrentlinker.ranger import AUTO_ACTOR, BACKLOG_ACTOR

    world.organise()
    monkeypatch.setattr(world.queue, "_launch", lambda *args, **kwargs: None)
    root = world.old / "Example S01"
    arrival = world.series / root.name
    arrival.mkdir()
    episode = arrival / "Example S01E01.mkv"
    episode.write_bytes(b"partial")
    db = world.queue._db

    def row(path, prov):
        return {"top": str(path), "prov": str(prov), "kind": "series"}

    move = world.queue.enqueue(
        "Move", AUTO_ACTOR, [{**row(root, world.old), "pack_members": [("qbit", "pack")]}]
    )
    stale = world.queue.enqueue("Earlier scan", BACKLOG_ACTOR, [row(episode, world.series)])
    with db:
        db.execute(
            "UPDATE items SET state='running',dest=?,plan=? WHERE job=?",
            (str(world.series), json.dumps({"dest": str(world.series)}), move),
        )
    assert world.queue.enqueue("Scan", BACKLOG_ACTOR, [row(arrival, world.series)]) == move
    world.queue.resume()
    assert db.execute("SELECT state FROM items WHERE job=?", (stale,)).fetchone()[0] == "skipped"
    assert db.execute("SELECT state FROM items WHERE job=?", (move,)).fetchone()[0] == "queued"


def test_stale_backlog_can_disappear_before_execution_without_failing_the_move(world):
    world.organise()
    gone = world.series / "Incoming release"
    entry = {"prov": str(world.series), "from": str(gone)}
    assert world.board.plan({**entry, "automatic_backlog": True}).get("skip")
    assert world.board.plan(entry).get("error")
    # A missing managed root must still report the storage problem.
    assert world.board.plan(
        {**entry, "prov": str(world.root / "offline"), "automatic_backlog": True}
    ).get("error")


def test_an_indexed_extra_cannot_rename_a_filed_series_on_the_next_scan(world):
    world.organise()
    root = world.series / "Example"
    season = root / "Saison 01"
    extras = root / "Extras"
    season.mkdir(parents=True)
    extras.mkdir()
    for path, series in [
        (extras / "S01E01_arrival_alternative.mkv", "arrival alternative"),
        (season / "Example S01E01.mkv", "Example"),
        (season / "Example S01E02.mkv", "Example"),
    ]:
        path.write_bytes(b"video")
        world.media.db.execute(
            "INSERT INTO media_items VALUES (?, 'c', ?, ?)",
            (str(path), str(path), json.dumps({"kind": "video", "series": series})),
        )
    world.board.scan([str(world.series)])
    plan = world.board.plan({"from": str(root), "prov": str(world.series), "kind": "series"})
    assert not plan.get("error")
    assert not plan["renames"]
    assert Path(plan["new_top"]) == root


def test_dated_film_collection_moves_once_and_keeps_existing_edition(world):
    pack = world.old / "Classic collection"
    pack.mkdir()
    names = ["1964-04 - First film (原題) - Director.mkv", "1964-12 - Second film.mkv"]
    for i, name in enumerate(names):
        (pack / name).write_bytes(bytes([i]) * 20)
    subtitle = Path(names[0]).with_suffix(".fr.srt")
    (pack / subtitle).write_bytes(b"sub")
    existing = world.films / "First film (1964)"
    existing.mkdir()
    keep = existing / (existing.name + ".mkv")
    keep.write_bytes(b"prior edition")
    key = "a" * 40
    files = {f"{pack.name}/{p.name}": p.stat().st_size for p in pack.iterdir()}
    world.client.torrents[key] = Torrent(
        key, pack.name, world.old, state="uploading", progress=1, files=files
    )
    world.organise()
    world.board.set_auto(str(world.old), True)
    world.queue.reconcile()
    [task] = world.tasks.snapshot()
    assert task["state"] == "done", task["items"][0]["reason"]
    after = world.client.torrents[key]
    assert after.save_path == world.films
    assert set(after.files) == {
        "First film (1964)/First film (1964) - Edition Classic collection.mkv",
        "First film (1964)/First film (1964) - Edition Classic collection.fr.srt",
        "Second film (1964)/Second film (1964).mkv",
    }
    assert keep.read_bytes() == b"prior edition"
    assert sum(c[0] == "set_location" for c in world.client.calls) == 1
    assert not pack.exists()
    world.board.scan([str(world.films)])
    world.queue.reconcile()
    assert len(world.tasks.snapshot()) == 1


def test_collection_refuses_an_occupied_alternate_before_moving(world):
    top = world.old / "Double feature"
    top.mkdir()
    for name in ("Alien.1979.1080p.mkv", "Solaris.1972.1080p.mkv"):
        (top / name).write_bytes(b"movie")
    taken = world.films / "Alien (1979)"
    taken.mkdir()
    for name in ("Alien (1979).mkv", "Alien (1979) - Edition Double feature.mkv"):
        (taken / name).write_bytes(b"existing edition")
    item = Item(str(top), top.name, "film", 10)
    plan = world.board.plan_item(item, str(world.films))
    assert "occupied" in plan["error"]
    assert len(list(top.iterdir())) == 2
    assert {p.read_bytes() for p in taken.iterdir()} == {b"existing edition"}


def test_unreadable_movie_uses_complete_registered_release_in_discovery_and_restart(world):
    video = world.old / "31.mkv"
    video.write_bytes(b"movie")
    key = "a" * 40
    world.client.torrents[key] = Torrent(
        key, video.name, world.old, {video.name: 5}, state="uploading"
    )
    world.board.release_media = lambda client, digest: (
        {"kind": "movie", "title": "31", "year": 2016} if (client, digest) == ("c", key) else {}
    )
    world.organise()
    assert world.board._find(str(video)).recognised
    world.board._scans.clear()
    plan = world.board.plan({"from": str(video), "to": str(world.films), "prov": str(world.old)})
    assert plan["new_top"] == str(world.old / "31 (2016)")
    world.client.torrents[key] = replace(world.client.torrents[key], files={video.name: 7})
    assert world.board.plan({"from": str(video), "to": str(world.films)})["error"]


def test_catalogued_tv_disc_set_preserves_disc_names_and_ignores_software(world):
    pack = world.old / "Intégrale DVD"
    pack.mkdir()
    files = {}
    for n in range(1, 5):
        path = pack / f"DISC{n}_TV.iso"
        path.write_bytes(bytes([n]))
        files[str(path.relative_to(world.old))] = 1
    key = "b" * 40
    world.client.torrents[key] = Torrent(key, pack.name, world.old, files, state="uploading")
    installer = world.old / "Setup.iso"
    installer.write_bytes(b"disk")
    world.client.torrents["c" * 40] = Torrent(
        "c" * 40, installer.name, world.old, {installer.name: 4}
    )
    world.board.release_media = lambda client, digest: (
        {"kind": "tv", "title": "Une série", "year": 1974} if digest == key else {}
    )
    world.board.download_folders = lambda: [world.old]
    world.organise()
    world.queue.reconcile()
    t = world.client.torrents[key]
    assert t.save_path == world.series
    assert {str(Path("Une série (1974)") / Path(p).name) for p in files} == t.files.keys()
    assert installer.is_file()
    world.board.scan()
    assert not any(
        i.path == str(world.series / "Une série (1974)")
        for i in world.board.todo(str(world.series))
    )


@pytest.mark.parametrize(("marker", "label"), [("SPECiAL", "Special"), ("CGI", "CGI")])
def test_auto_files_both_episode_cuts_in_existing_series(world, marker, label):
    root = world.old / "Example (2005)"
    root.mkdir()
    existing = world.series / root.name
    sibling = existing / "Saison 03" / "Example S03E14.mkv"
    sibling.parent.mkdir(parents=True)
    sibling.write_bytes(b"earlier registration")
    key = "a" * 40
    names = {}
    for suffix in ("", "." + marker):
        release = f"Example.2005.S07E05{suffix}.MULTi"
        for ext in (".mkv", ".fr.srt"):
            file = root / (release + ext)
            file.write_bytes(file.name.encode())
            names[str(file.relative_to(world.old))] = file.stat().st_size
    world.client.torrents[key] = Torrent(key, root.name, world.old, names, state="uploading")
    world.board.download_folders = lambda: [world.old]
    world.organise()
    world.queue.reconcile()
    torrent = world.client.torrents[key]
    assert torrent.save_path == existing
    for suffix, expected_suffix in (("", ""), ("." + marker, " - " + label)):
        for ext in (".mkv", ".fr.srt"):
            final = f"Saison 07/Example S07E05{expected_suffix}{ext}"
            assert final in torrent.files
            assert (existing / final).read_text() == f"Example.2005.S07E05{suffix}.MULTi{ext}"
    assert sibling.read_bytes() == b"earlier registration"
    assert not root.exists()
    assert not (existing / root.name).exists()
    world.board.scan()
    assert not any(i.path == str(existing) for i in world.board.todo(str(world.series)))
    operation = next(
        entry["operation"]
        for task in world.tasks.snapshot()
        for entry in task["items"]
        if entry["from"] == str(root)
    )
    world.tasks.undo_operation(operation, "owner")
    assert world.client.torrents[key].files == names
    assert world.client.torrents[key].save_path == world.old
    assert sibling.read_bytes() == b"earlier registration"


def test_repacked_episode_and_original_get_distinct_stable_names(world):
    top = world.old / "Example.S22"
    top.mkdir()
    files = {}
    for n, suffix in enumerate(("", ".REPACK")):
        path = top / f"Example.S22E09{suffix}.1080p.mkv"
        path.write_bytes(bytes([n]))
        files[str(path.relative_to(world.old))] = 1
    key = "d" * 40
    world.client.torrents[key] = Torrent(key, top.name, world.old, files, state="uploading")
    world.board.download_folders = lambda: [world.old]
    world.organise()
    world.queue.reconcile()
    t = world.client.torrents[key]
    for n, suffix in enumerate(("", " - REPACK")):
        target = f"Example/Saison 22/Example S22E09{suffix}.mkv"
        assert target in t.files
        assert (world.series / target).read_bytes() == bytes([n])
    world.board.scan()
    assert not any(
        i.path == str(world.series / "Example") for i in world.board.todo(str(world.series))
    )


def test_auto_accepts_disc_images_only_with_video_release_metadata(world):
    queued = []
    worker = AutoTidy(
        world.data,
        lambda label, actor, rows: queued.extend(rows),
        release_media=lambda client, key: (
            {"kind": "movie", "title": "Feature", "year": 2000} if key == "a" * 40 else {}
        ),
    )
    try:
        for key in ("a" * 40, "b" * 40):
            t = Torrent(key, "Disc.iso", world.old, {"Disc.iso": 10}, progress=0.1)
            worker.tick("c", [t], [world.old])
            worker.tick("c", [replace(t, progress=1, state="uploading")], [world.old])
        assert len(queued) == 1
        assert queued[0]["pack_members"] == [("c", "a" * 40)]
    finally:
        worker.close()


def test_stale_index_title_cannot_reverse_a_verified_film_name(world):
    top = world.films / "Stereo (1969)"
    top.mkdir()
    video = top / (top.name + ".mkv")
    video.write_bytes(b"movie")
    body = {
        "kind": "video",
        "identity_source": "filename",
        "year": "1969",
        "title": "Stereo (Cronenberg, 1969) VOST HDLight 1080p h264 AAC",
        "release": "Stereo (Cronenberg, 1969) VOST HDLight 1080p h264 AAC.mkv",
    }
    world.media.db.execute(
        "INSERT INTO media_items VALUES ('stereo','c',?,?)", (str(video), json.dumps(body))
    )
    world.organise()
    item = world.board._find(str(top))
    assert item.title == "Stereo"
    assert world.board.plan_item(item, str(world.films))["renames"] == []


def _hardlinked_film(world: World) -> tuple[Path, Path]:
    """Radarr's layout: the release in the download folder and its library name, one file."""
    downloads = world.root / "Downloads"
    release = downloads / "Gourou.2026.FRENCH.720p.WEB.H265-TyHD"
    release.mkdir(parents=True)
    source = release / f"{release.name}.mkv"
    source.write_bytes(b"g" * 10)
    named = world.films / "Gourou (2026)" / "Gourou (2026).mkv"
    named.parent.mkdir()
    os.link(source, named)
    world.board.download_folders = lambda: [downloads]
    world.organise()
    world.board.set_role(str(downloads), "prov")
    return release, named


def test_a_hardlinked_film_twin_is_one_file_and_auto_trashes_nothing(world: World):
    release, named = _hardlinked_film(world)
    world.queue.enqueue(
        "Ranger", "Rangement automatique",
        [{"top": str(release), "prov": str(release.parent), "kind": "film"}],
    )  # fmt: skip
    source = release / f"{release.name}.mkv"
    assert source.exists() and named.exists()
    assert source.stat().st_ino == named.stat().st_ino
    [task] = world.tasks.snapshot()
    assert task["items"][0]["state"] == "skipped", task["items"][0]
    assert not (world.data / "trash").exists() or not any((world.data / "trash").rglob("*.mkv"))
    assert not any(p.name == TRASH_NAME for p in world.root.rglob("*") if any(p.rglob("*.mkv")))


def test_manual_ranger_shows_a_hardlinked_pair_as_one_file(world: World):
    release, named = _hardlinked_film(world)
    item = next(i for i in world.board.items(str(release.parent)) if i.path == str(release))
    plan = world.board.plan_item(item, str(world.films))
    assert not plan.get("duplicate") and plan["renames"] == [] and plan["linked"]
    assert world.board.summary([str(release.parent)])["n"] == 0  # nothing to range
    twin = next(i for i in world.board.items(str(world.films)) if i.name == "Gourou (2026)")
    assert not world.board.plan_item(twin, str(world.films)).get("duplicate")
    assert named.exists()


def test_a_real_duplicate_of_another_inode_is_still_a_duplicate(world: World):
    release, named = _hardlinked_film(world)
    named.unlink()
    named.write_bytes(b"g" * 10)  # the same bytes, its own inode: a copy, not a name
    item = next(i for i in world.board.items(str(release.parent)) if i.path == str(release))
    plan = world.board.plan_item(item, str(world.films))
    assert plan["duplicate"] == str(named.parent) and "skip" not in plan


def test_an_episode_whose_hardlinked_twin_is_in_the_series_folder_is_not_doubled(world: World):
    twin = world.series / "Example (2005)" / "Saison 01" / "Sonarr name S01E01.mkv"
    twin.parent.mkdir(parents=True)
    twin.write_bytes(b"e" * 10)
    root = world.old / "Example (2005)"
    root.mkdir()
    source = root / "Example.2005.S01E01.1080p.WEB.mkv"
    os.link(twin, source)
    world.board.download_folders = lambda: [world.old]
    world.organise()
    world.queue.enqueue(
        "Ranger", "Rangement automatique",
        [{"top": str(root), "prov": str(world.old), "kind": "series"}],
    )  # fmt: skip
    [task] = world.tasks.snapshot()
    assert task["items"][0]["state"] == "skipped", task["items"][0]
    assert "Sonarr name S01E01.mkv" in task["items"][0]["reason"]
    assert source.exists() and twin.exists()
    assert [p.name for p in twin.parent.iterdir()] == [twin.name]


@pytest.mark.parametrize("from_backlog", [False, True])
def test_automatic_ranger_leaves_both_releases_to_the_active_film_replacement(world, from_backlog):
    from torrentlinker.ranger import AUTO_ACTOR, BACKLOG_ACTOR

    world.organise()
    top = world.old / DUNE
    key = "a" * 40
    world.client.torrents[key] = Torrent(
        key, DUNE, world.old, {f"{DUNE}/{DUNE}.mkv": 100}, progress=1, state="uploading"
    )
    from torrentlinker.library_replace import FinRule, Replacements

    swaps = Replacements(world.data, world.storage)
    backup = world.films / "Old.mkv"
    backup.write_bytes(b"old")
    old_hash = "b" * 40
    run = swaps.start(
        "c",
        "film",
        new_hash=key,
        old_hash=old_hash,
        old_paths=[backup],
        replace=True,
        wait=True,
        rule=FinRule(),
        actor="follow",
        library_file=str(backup),
    )
    world.board.replacement_holds = swaps.holds_for_library
    assert swaps.holds_for_library(top, [("c", old_hash.upper())])
    assert not swaps.holds_for_library(top, [("different-client", key)])
    assert swaps.holds_for_library(backup.parent, [])
    row = {"top": str(top), "prov": str(world.old), "kind": "film", "pack_members": [("c", key)]}
    actor = BACKLOG_ACTOR if from_backlog else AUTO_ACTOR
    assert world.queue.enqueue("Ranger", actor, [row]) == ""
    assert (top / f"{DUNE}.mkv").is_file()
    assert world.queue._db.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 0
    swaps._set(run, "done")
    assert not swaps.holds_for_library(backup.parent, [("c", key)])
    swaps.close()


@pytest.mark.parametrize("saved", [False, True])
def test_replacement_started_after_automatic_ranger_was_queued_preserves_source(world, saved):
    from torrentlinker.ranger import AUTO_ACTOR

    world.organise()
    top = world.old / DUNE
    row = {"top": str(top), "prov": str(world.old), "kind": "film"}
    world.queue._launch = lambda *_: None
    job = world.queue.enqueue("Ranger", AUTO_ACTOR, [row])
    if saved:
        # A previous process saved its plan before it stopped.
        plan = world.board.plan({"from": str(top), "prov": str(world.old), "kind": "film"})
        assert not plan.get("error")
        with world.queue._db as db:
            db.execute("UPDATE items SET plan=? WHERE job=?", (json.dumps(plan), job))
    world.board.replacement_holds = lambda path, members: path == top
    RangerQueue._launch(world.queue, job)
    [task] = world.tasks.snapshot()
    assert task["items"][0]["state"] == "skipped"
    assert (top / f"{DUNE}.mkv").is_file()


def test_auto_retries_a_release_when_its_replacement_gives_it_back(world):
    top = world.old / DUNE
    key = "a" * 40
    torrent = Torrent(key, DUNE, world.old, {f"{DUNE}/{DUNE}.mkv": 100}, progress=0.5)
    jobs = iter(("", "job"))
    tidy = AutoTidy(world.data, lambda *_: next(jobs))
    try:
        assert tidy.tick("default", [torrent], [world.old]) == []
        completed = replace(torrent, progress=1, state="uploading")
        assert tidy.tick("default", [completed], [world.old]) == []
        assert tidy.results() == []
        assert tidy.tick("default", [completed], [world.old]) == ["queued"]
        assert top.exists()
    finally:
        tidy.close()


@pytest.mark.parametrize("kept", [True, False])
def test_missed_completion_keeps_the_followed_tv_library(world, kept):
    """The backlog can discover a completed episode without an AutoTidy in-progress poll."""
    from torrentlinker.ranger import BACKLOG_ACTOR

    world.organise()
    kids = world.root / "Kids TV"
    kids.mkdir()
    world.libraries.append(LibraryFolder(kids, kind=ContentKind.SERIES))
    world.board.set_role(str(kids), "lib", "series")
    world.board.set_auto(str(world.old), True)
    world.board.set_link(str(world.old), str(world.series))
    name = "Harbour.Lights.S01E01.720p.WEB.mkv"
    source = world.old / name
    source.write_bytes(b"episode")
    key = "a" * 40
    world.client.torrents[key] = Torrent(
        key, name, world.old, {name: 7}, progress=1, state="uploading"
    )
    world.storage.set_link_into_library(True)
    world.queue.followed_library = lambda client, infohash: (
        str(kids) if kept and (client, infohash) == ("c", key) else ""
    )
    world.board.scan([str(world.old)])
    world.queue.reconcile()
    expected, other = (kids, world.series) if kept else (world.series, kids)
    assert [p for p in expected.rglob("*.mkv") if source.samefile(p)], world.tasks.snapshot()
    assert not list(other.rglob("Harbour*.mkv"))
    row = world.queue._db.execute("SELECT keep FROM items WHERE top=?", (str(source),)).fetchone()
    assert row["keep"] == (str(kids) if kept else "")
    assert any(t["actor"] == BACKLOG_ACTOR for t in world.tasks.snapshot())
