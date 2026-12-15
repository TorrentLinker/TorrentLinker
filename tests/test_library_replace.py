"""Replace a library film with a better release, with the old one waiting for its share to end."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.file_features import FILES_ON
from torrentlinker.config import Settings
from torrentlinker.domain import Torrent
from torrentlinker.file_storage import TRASH_NAME, FileStorage
from torrentlinker.library_replace import FinRule, Replacements, placement

OLD, NEW = "a" * 40, "b" * 40


class Held(dict):
    """The torrents by hash; called, it lists them as a client does."""

    def __call__(self, tag=None, with_files: bool = True) -> list[Torrent]:
        return list(self.values())


class Client:
    """A Torrent Client with two torrents; it records what it was asked to remove."""

    def __init__(self, torrents: list[Torrent]) -> None:
        self.torrents = Held((t.hash, t) for t in torrents)
        self.removed: list[tuple[str, bool]] = []

    def torrent(self, hash: str, with_files: bool = True) -> Torrent | None:
        return self.torrents.get(hash)

    def remove(self, hash: str, *, delete_files: bool = False) -> None:
        self.removed.append((hash, delete_files))
        del self.torrents[hash]


def torrent(hash: str, *, progress: float = 1.0, state: str = "uploading", **fields) -> Torrent:
    return Torrent(hash, hash[:1], Path("/x"), progress=progress, state=state, **fields)


@pytest.fixture
def world(tmp_path: Path):
    root = tmp_path / "library"
    folder = root / "Films" / "Dune (2021)"
    folder.mkdir(parents=True)
    (folder / "Dune.2021.1080p.mkv").write_bytes(b"x" * 100)
    data = tmp_path / "data"
    data.mkdir()
    storage = FileStorage(data, (root,))
    return root, folder, storage, Replacements(data, storage)


def start(replacements, folder, *, replace=True, wait=True, rule=FinRule()):
    return replacements.start(
        "default", "film-1", new_hash=NEW, old_hash=OLD, old_paths=[folder / "Dune.2021.1080p.mkv"],
        replace=replace, wait=wait, rule=rule, actor="owner",
    )  # fmt: skip


def test_a_finished_download_without_waiting_removes_the_old_torrent_and_trashes_its_files(world):
    root, folder, storage, replacements = world
    start(replacements, folder, wait=False)
    client = Client([torrent(OLD), torrent(NEW, progress=0.4)])
    assert replacements.tick(client, "default") == []  # still downloading
    client.torrents[NEW] = torrent(NEW)
    assert replacements.tick(client, "default") != []
    assert client.removed == [(OLD, False)]  # never with its data
    assert not (folder / "Dune.2021.1080p.mkv").exists()
    [disk] = storage.listing()["disks"]
    assert disk["items"][0]["name"] == "Dune.2021.1080p.mkv" and (root / TRASH_NAME).exists()
    assert replacements.runs()[0]["state"] == "done"


def test_a_release_cannot_replace_its_own_torrent(world):
    _, folder, _, replacements = world
    with pytest.raises(ValueError, match="same torrent"):
        replacements.start(
            "default",
            "film",
            new_hash=OLD.upper(),
            old_hash=OLD,
            old_paths=[folder],
            replace=True,
            wait=False,
            rule=FinRule(),
            actor="follow",
        )
    assert replacements.runs() == []


@pytest.mark.parametrize("state", ["downloading", "seeding-out"])
def test_resuming_a_self_replacement_preserves_the_torrent_and_library(world, state):
    _, folder, storage, replacements = world
    identifier = start(replacements, folder, wait=False)
    # A previous build could store the current release as its own upgrade.
    with replacements._db:
        replacements._db.execute(
            "UPDATE replacement SET new_hash=?, state=? WHERE id=?", (OLD, state, identifier)
        )
    client = Client([torrent(OLD, ratio=3.0)])
    calls = []
    replacements.on_complete = lambda *_: calls.append("completed")

    assert replacements.tick(client, "default") == [identifier]
    assert replacements.active() == set()
    assert replacements.hidden("default") == set()
    assert replacements.runs()[0]["state"] == "cancelled"
    assert "same torrent" in replacements.runs()[0]["error"]
    assert client.removed == [] and calls == []
    assert (folder / "Dune.2021.1080p.mkv").read_bytes() == b"x" * 100
    assert not any(disk["items"] for disk in storage.listing()["disks"])
    assert replacements.tick(client, "default") == []


def test_without_replace_the_old_version_is_left_alone(world):
    _, folder, _, replacements = world
    start(replacements, folder, replace=False)
    client = Client([torrent(OLD), torrent(NEW)])
    replacements.tick(client, "default")
    assert client.removed == [] and (folder / "Dune.2021.1080p.mkv").exists()
    assert replacements.hidden("default") == set()


def test_waiting_keeps_the_old_torrent_seeding_hidden_and_marked_until_the_rule_is_met(world):
    _, folder, _, replacements = world
    start(replacements, folder, rule=FinRule(use_time=True, hours=48, use_ratio=True, ratio=2.0))
    client = Client([torrent(OLD, seeding_time=3600, ratio=0.5), torrent(NEW)])
    replacements.tick(client, "default")
    assert replacements.runs()[0]["state"] == "seeding-out"
    assert replacements.hidden("default") == {"film-1"}  # hidden from Médias
    assert replacements.ending("default")[OLD]["ratio"] == 2.0  # the badge in Torrents
    assert client.removed == []
    client.torrents[OLD] = torrent(OLD, seeding_time=3600, ratio=2.5)  # ratio: l'un ou l'autre
    replacements.tick(client, "default")
    assert client.removed == [(OLD, False)] and replacements.runs()[0]["state"] == "done"


def test_an_old_release_that_no_longer_seeds_goes_at_once_even_with_wait_on(world):
    _, folder, _, replacements = world
    start(replacements, folder)
    client = Client([torrent(OLD, state="pausedUP"), torrent(NEW)])
    replacements.tick(client, "default")
    assert replacements.runs()[0]["state"] == "done"


@pytest.mark.parametrize(
    ("combine", "hours", "ratio", "met"),
    [
        ("any", 100, 0.1, True),
        ("any", 1, 0.1, False),
        ("all", 100, 0.1, False),
        ("all", 100, 3, True),
    ],
)
def test_the_fin_du_partage_rule_is_either_or_both(combine, hours, ratio, met):
    rule = FinRule(use_time=True, hours=48, use_ratio=True, ratio=1.0, combine=combine)
    assert rule.met(hours, ratio) is met


def test_a_rule_with_no_condition_is_met_at_once():
    assert FinRule(use_time=False, use_ratio=False).met(0, 0)
    with pytest.raises(ValueError):
        FinRule.parse({"hours": 0})


def test_a_trashed_old_release_can_be_restored(world):
    _, folder, storage, replacements = world
    start(replacements, folder, wait=False)
    replacements.tick(Client([torrent(OLD), torrent(NEW)]), "default")
    item = storage.listing()["disks"][0]["items"][0]
    storage.restore(item["id"], "owner")
    assert (folder / "Dune.2021.1080p.mkv").exists()


@pytest.mark.usefixtures("roomy_test_disk")
def test_the_new_release_lands_beside_the_old_one_or_in_the_download_folder(tmp_path: Path):
    beside = placement(tmp_path, 1, tmp_path / "downloads")
    assert beside.folder == tmp_path and not beside.fallback
    elsewhere = placement(tmp_path, 10**18, tmp_path / "downloads")
    assert elsewhere.fallback and elsewhere.folder == tmp_path / "downloads"
    assert "needed" in elsewhere.reason
    with pytest.raises(ValueError, match="Download Folder"):
        placement(tmp_path, 10**18, None)


@pytest.mark.usefixtures("roomy_test_disk")
def test_the_routes_are_the_owners_and_record_a_replacement(tmp_path: Path):
    from fastapi.testclient import TestClient

    from tests.test_web_jobs import login
    from torrentlinker.web.app import create_app

    library = tmp_path / "lib"
    library.mkdir()
    Settings(feature_choices=FILES_ON).save(tmp_path / "app" / "settings.json")
    app = create_app(
        tmp_path / "app",
        password="test-password-long",
        roots=(library,),
        monitor_verifications=False,
    )
    body = {"film": "f", "new_hash": NEW, "old_hash": OLD, "old_paths": [], "new_size": 1,
            "replace": True, "wait": True}  # fmt: skip
    with TestClient(app) as browser:
        assert browser.get("/api/media/replacements").status_code == 401
        login(browser)
        assert browser.post("/api/media/replacements", json=body).status_code == 201
        [run] = browser.get("/api/media/replacements").json()["replacements"]
        assert run["state"] == "downloading" and run["wait"] and run["actor"] == "owner"
        found = browser.post(
            "/api/media/replacements/placement", json={"folder": str(library), "size": 1}
        ).json()
        assert found["fallback"] is False


def test_the_hidden_paths_are_the_old_files_waiting_for_their_share_to_end(world):
    _, folder, _, replacements = world
    start(replacements, folder, rule=FinRule(use_time=True, hours=48, use_ratio=False))
    assert replacements.hidden_paths("default") == []  # still downloading
    replacements.tick(Client([torrent(OLD, seeding_time=60), torrent(NEW)]), "default")
    assert replacements.hidden_paths("default") == [folder / "Dune.2021.1080p.mkv"]


def test_the_film_s_progress_and_playlists_follow_the_new_file(tmp_path: Path):
    import json
    import sqlite3
    import threading
    from types import SimpleNamespace

    from torrentlinker.media import identity
    from torrentlinker.media_replace import follow_replacement

    db = sqlite3.connect(":memory:", check_same_thread=False)
    db.row_factory = sqlite3.Row
    db.executescript(
        """
        CREATE TABLE media_items (id TEXT, client TEXT, path TEXT);
        CREATE TABLE media_progress (client TEXT, item TEXT, position REAL, duration REAL,
            watched INTEGER, account TEXT, viewer TEXT, updated REAL,
            PRIMARY KEY(client,item,account,viewer));
        CREATE TABLE media_playlists (id TEXT, client TEXT, items TEXT);
        INSERT INTO media_items VALUES ('old', 'c', '/lib/old.mkv');
        INSERT INTO media_progress
          (client, item, position, duration, watched, account, viewer, updated)
        VALUES ('c', 'old', 120, 7200, 1, 'owner', '', 5);
        INSERT INTO media_playlists VALUES ('p', 'c', '["x", "old", "y"]');
        """
    )
    media = SimpleNamespace(db=db, lock=threading.RLock())
    follow_replacement(media, "c", ["old"], [tmp_path / "new.mkv", tmp_path / "new.nfo"])
    new = identity(str((tmp_path / "new.mkv").absolute()))
    row = db.execute("SELECT * FROM media_progress").fetchall()
    assert [(r["item"], r["position"], r["watched"]) for r in row] == [(new, 120, 1)]
    assert json.loads(db.execute("SELECT items FROM media_playlists").fetchone()[0]) == [
        "x", new, "y",
    ]  # fmt: skip
    assert db.execute("SELECT COUNT(*) FROM media_items").fetchone()[0] == 0


def test_the_better_release_completing_tells_médias_before_the_old_one_leaves(world):
    _, folder, _, replacements = world
    start(replacements, folder, wait=False)
    seen = []
    replacements.on_complete = lambda client, run: seen.append(run["new_hash"])
    replacements.tick(Client([torrent(OLD), torrent(NEW, progress=0.5)]), "default")
    assert seen == []
    replacements.tick(Client([torrent(OLD), torrent(NEW)]), "default")
    assert seen == [NEW]


def test_ranger_leaves_episodes_with_their_season_upgrade_until_each_old_share_finishes(world):
    root, _, _, replacements = world
    show = root / "TV" / "The Lighthouse Keepers" / "Season 01"
    show.mkdir(parents=True)
    pack = "f" * 40
    runs = []
    for episode, infohash in ((1, OLD), (2, NEW)):
        path = show / f"The Lighthouse Keepers S01E{episode:02d}.mkv"
        path.write_bytes(bytes([episode]))
        stat = path.stat()
        runs.append(
            replacements.start(
                "client",
                "series:90001:1",
                old_hash=infohash,
                new_hash=pack,
                old_paths=[path],
                replace=True,
                wait=True,
                rule=FinRule(),
                actor="follow",
                film_run=False,
                series_files={
                    str(path): [stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns]
                },
            )
        )
    import json

    source = root / "Downloads" / "S01E03.mkv"
    published = show / "The Lighthouse Keepers S01E03.mkv"
    links = {str(source): {"library": str(published), "episodes": [3], "identity": [1, 2, 3, 4]}}
    with replacements._db:
        replacements._db.execute(
            "UPDATE replacement SET series_links=? WHERE id=?", (json.dumps(links), runs[1])
        )
    assert replacements.holds_for_library(source, []) and replacements.holds_for_library(
        published, []
    )
    assert not replacements.holds_for_library(root / "Kids TV" / published.name, [])
    sibling = show / "The Lighthouse Keepers S01E04.mkv"
    assert replacements.holds_for_library(show, [])
    assert not replacements.holds_for_library(sibling, [])
    assert replacements.holds_for_library(sibling, [("client", pack.upper())])
    assert not replacements.holds_for_library(sibling, [("other-client", pack)])
    replacements._set(runs[0], "done")
    assert not replacements.holds_for_library(sibling, [("client", OLD)])
    assert replacements.holds_for_library(sibling, [("client", NEW)])
    assert replacements.holds_for_library(sibling, [("client", pack)])
    replacements._set(runs[1], "done")
    assert not replacements.holds_for_library(show, [("client", pack)])


@pytest.mark.parametrize(
    "obstacle",
    [
        "none",
        "same-bytes",
        "extra-name",
        "shared-source",
        "shared-library",
        "replaced-source",
        "claimed-later",
        "other-client",
        "outside-roots",
        "vanished",
        "interrupted",
        "resume-legacy",
    ],
)
def test_a_library_hardlink_made_outside_the_app_needs_exclusive_native_files(
    world, obstacle, monkeypatch
):
    from dataclasses import replace

    from tests.fake_qbit import FakeQbit
    from torrentlinker.library_replace_links import TorrentFileIndex
    from torrentlinker.paths import PathMapper

    root, folder, _, swaps = world
    library = folder / "Dune.2021.1080p.mkv"
    downloads = (root.parent if obstacle == "outside-roots" else root) / "Downloads"
    downloads.mkdir()
    original = downloads / "Dune.old.mkv"
    if obstacle == "same-bytes":
        original.write_bytes(library.read_bytes())
    else:
        original.hardlink_to(library)
    surprise = root / "Another edition.mkv"
    if obstacle == "extra-name":
        surprise.hardlink_to(original)
    new = downloads / "Dune.new.mkv"
    new.write_bytes(b"new film")
    client = FakeQbit()
    old_torrent = Torrent(
        OLD, original.name, downloads, {original.name: original.stat().st_size}, state="uploading"
    )
    client.by_hash[OLD] = old_torrent
    client.by_hash[NEW] = Torrent(
        NEW, new.name, downloads, {new.name: new.stat().st_size}, state="uploading"
    )
    if obstacle in {"shared-source", "shared-library"}:
        other = original if obstacle == "shared-source" else library
        client.by_hash["c" * 40] = Torrent(
            "c" * 40, other.name, other.parent, {other.name: other.stat().st_size}
        )
    if obstacle == "other-client":
        second = FakeQbit(by_hash={OLD: old_torrent})
        swaps.other_file_indexes = lambda _client: [TorrentFileIndex(second, PathMapper([]))]
    swaps.library_roots = lambda _client: [folder]
    run = start(swaps, folder)
    swaps.tick(client, "default")
    [result] = swaps.runs()
    assert result["id"] == run
    after_publication = {
        "none",
        "replaced-source",
        "claimed-later",
        "vanished",
        "interrupted",
        "resume-legacy",
    }
    if obstacle in after_publication:
        assert result["state"] == "seeding-out", result
        assert set(result["old_paths"]) == {str(original), str(library)}
        assert Path(result["new_library_file"]).samefile(new)
        if obstacle == "resume-legacy":
            # A previous build already published the new link but retained only the library path.
            import json

            identities = json.loads(
                swaps._db.execute("SELECT old_files FROM replacement").fetchone()[0]
            )
            with swaps._db:
                swaps._db.execute(
                    "UPDATE replacement SET old_paths=?, old_files=?, external_source=''",
                    (
                        json.dumps([str(library)]),
                        json.dumps({str(library): identities[str(library)]}),
                    ),
                )
        if obstacle == "replaced-source":
            original.unlink()
            original.write_bytes(b"Different original")
        if obstacle == "claimed-later":
            client.by_hash["c" * 40] = replace(old_torrent, hash="c" * 40)
        client.by_hash[OLD] = replace(old_torrent, ratio=2)
        if obstacle == "vanished":
            del client.by_hash[OLD]
        if obstacle == "interrupted":
            remove = client.remove

            def dropped_after_removal(*args, **kwargs):
                remove(*args, **kwargs)
                raise OSError("Client disconnected after recording its removal")

            with monkeypatch.context() as patch:
                patch.setattr(client, "remove", dropped_after_removal)
                swaps.tick(client, "default")
                assert not client.torrent(OLD) and library.exists() and original.exists()
                assert swaps.runs()[0]["state"] == "seeding-out"
            storage = swaps.storage
            swaps.close()
            swaps = Replacements(root.parent / "data", storage)
            swaps.library_roots = lambda _client: [folder]
        swaps.tick(client, "default")
    [result] = swaps.runs()
    if obstacle in {"none", "interrupted", "resume-legacy"}:
        assert result["state"] == "done", result
        assert not original.exists() and not library.exists()
        assert client.removed == [(OLD, False)]
        assert Path(result["new_library_file"]).samefile(new)
    else:
        assert result["error"] and result["state"] != "done", result
        assert original.exists() and library.exists() and not client.removed
        if obstacle not in after_publication:
            assert not (folder / new.name).exists()


def test_two_hosts_upgrade_external_replacement_columns_together(world, monkeypatch):
    import sqlite3
    from concurrent.futures import ThreadPoolExecutor
    from contextlib import closing
    from threading import Event

    root, folder, storage, original = world
    run = start(original, folder)
    original.close()
    directory = root.parent / "data"
    with closing(sqlite3.connect(directory / "replacements.sqlite")) as legacy, legacy:
        legacy.execute("ALTER TABLE replacement DROP COLUMN external_source")
        legacy.execute("ALTER TABLE replacement DROP COLUMN external_retiring")

    changing, second, resume = Event(), Event(), Event()
    alteration = "ALTER TABLE replacement ADD COLUMN external_source"
    connect = sqlite3.connect

    def observed(*args, **kwargs):
        db = connect(*args, **kwargs)
        if not changing.is_set():

            def pause(sql):
                if sql.startswith(alteration):
                    changing.set()
                    resume.wait(10)

            db.set_trace_callback(pause)
        else:
            db.set_trace_callback(
                lambda sql: (
                    second.set() if sql.startswith(("BEGIN IMMEDIATE", alteration)) else None
                )
            )
        return db

    monkeypatch.setattr(sqlite3, "connect", observed)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first_host = pool.submit(Replacements, directory, storage)
        try:
            assert changing.wait(10)
            second_host = pool.submit(Replacements, directory, storage)
            assert second.wait(10)
        finally:
            resume.set()
        with closing(first_host.result()) as first, closing(second_host.result()) as other:
            assert [r["id"] for r in first.runs()] == [r["id"] for r in other.runs()] == [run]
            assert tuple(
                first._db.execute(
                    "SELECT external_source, external_retiring FROM replacement"
                ).fetchone()
            ) == ("", 0)


def unlinked_film(world, *others: Torrent):
    root, folder, storage, replacements = world
    film = folder / "Dune.2021.1080p.mkv"
    old = Torrent(OLD, "Dune", folder, files={film.name: 100}, content_path=film)
    new = Torrent(NEW, "Dune new", folder, files={"Dune.2160p.mkv": 1}, progress=1.0)
    start(replacements, folder, wait=False)
    return Client([old, new, *others]), film


def test_a_film_outside_every_library_is_not_trashed_while_a_second_torrent_shares_its_save_path(
    world,
):
    root, folder, storage, replacements = world
    twin = Torrent(
        "c" * 40, "Cross-seed", folder, files={"Dune.2021.1080p.mkv": 100},
        content_path=folder / "Dune.2021.1080p.mkv", state="stoppedUP",
    )  # fmt: skip
    client, film = unlinked_film(world, twin)
    replacements.tick(client, "default")
    assert "Another torrent" in replacements.runs()[0]["error"]
    assert film.exists() and client.removed == []


def test_a_film_outside_every_library_is_not_trashed_while_a_symlink_points_at_it(world):
    root, folder, storage, replacements = world
    client, film = unlinked_film(world)
    storage.torrents_using = lambda p: [
        {"client_id": "default", "client": "default", "hash": OLD, "name": "Dune"},  # itself
        {"client_id": "default", "client": "default", "hash": "d" * 40, "name": "Linked"},
    ]
    replacements.tick(client, "default")
    assert "Linked" in replacements.runs()[0]["error"]
    assert film.exists() and client.removed == []


def test_a_film_outside_every_library_still_goes_when_only_its_own_torrent_uses_it(world):
    root, folder, storage, replacements = world
    client, film = unlinked_film(world)
    storage.torrents_using = lambda p: [  # the client lists what it still holds
        {"client_id": "default", "client": "default", "hash": h, "name": "Dune"}
        for h in client.torrents
        if h == OLD
    ]
    replacements.tick(client, "default")
    assert client.removed == [(OLD, False)] and not film.exists()
