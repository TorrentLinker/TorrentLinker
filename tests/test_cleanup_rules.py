"""Cleanup rules on watch state: list, grace period, keep, Fin du partage, Corbeille (#273)."""

from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from torrentlinker.cleanup_rules import CleanupRules, Evidence, Rule
from torrentlinker.domain import Torrent
from torrentlinker.file_storage import TRASH_NAME, FileStorage
from torrentlinker.library_replace import FinRule

DAY = 86400.0
NOW = 1_000_000_000.0


class Media:
    """The two Médias tables the rules read, and nothing else."""

    def __init__(self) -> None:
        self.db = sqlite3.connect(":memory:", check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.lock = threading.RLock()
        self.db.executescript(
            """
            CREATE TABLE media_items (id TEXT, client TEXT, path TEXT, folder TEXT,
                size INTEGER, modified INTEGER, added REAL, body TEXT, PRIMARY KEY(client,id));
            CREATE TABLE media_progress (client TEXT, item TEXT, position REAL, duration REAL,
                watched INTEGER, account TEXT NOT NULL DEFAULT 'owner',
                viewer TEXT NOT NULL DEFAULT '', updated REAL,
                PRIMARY KEY(client,item,account,viewer));
            """
        )

    def item(self, folder: Path, name: str, *, added: float, size: int = 1000, **body) -> str:
        path = folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x")
        identifier = f"id-{name}"
        body = {"kind": "video", "title": name, **body}
        self.db.execute(
            "INSERT INTO media_items VALUES (?,?,?,?,?,?,?,?)",
            (identifier, "default", str(path), str(folder), size, 0, added, json.dumps(body)),
        )
        return identifier

    def watch(self, item: str, account: str, at: float, viewer: str = "") -> None:
        self.db.execute(
            "INSERT OR REPLACE INTO media_progress"
            " (client, item, position, duration, watched, account, viewer, updated)"
            " VALUES ('default',?,0,0,1,?,?,?)",
            (item, account, viewer, at),
        )


class Client:
    def __init__(self, torrents: list[Torrent]) -> None:
        self.held = {t.hash: t for t in torrents}
        self.removed: list[tuple[str, bool]] = []

    def __call__(self, client_id: str) -> Client:
        return self

    def torrents(self, with_files: bool = True) -> list[Torrent]:
        return list(self.held.values())

    def remove(self, hash: str, *, delete_files: bool = False) -> None:
        self.removed.append((hash, delete_files))
        del self.held[hash]


@pytest.fixture
def world(tmp_path: Path):
    root = tmp_path / "library"
    films = root / "Films"
    films.mkdir(parents=True)
    data = tmp_path / "data"
    data.mkdir()
    storage = FileStorage(data, (root,))
    media = Media()
    clock = SimpleNamespace(now=NOW)
    rules = CleanupRules(data, storage, media, lambda: ["owner", "anna"], now=lambda: clock.now)
    yield SimpleNamespace(
        root=root, films=films, storage=storage, media=media, rules=rules, clock=clock
    )
    rules.close()


def rule(world, **fields) -> int:
    return world.rules.add(Rule(client="default", folder=str(world.films), **fields))["id"]


def pending(world) -> list[dict]:
    return world.rules.candidates()


def test_there_is_no_rule_and_nothing_is_listed_until_the_owner_adds_one(world):
    film = world.media.item(world.films, "Old.mkv", added=NOW - 400 * DAY)
    world.media.watch(film, "owner", NOW - 300 * DAY)
    world.media.watch(film, "anna", NOW - 300 * DAY)
    assert world.rules.rules() == []
    assert world.rules.evaluate(Client([])) == []
    assert pending(world) == []


def test_a_film_watched_by_every_account_and_old_enough_is_listed_not_trashed(world):
    film = world.media.item(world.films, "Old.mkv", added=NOW - 90 * DAY, title="Old")
    world.media.watch(film, "owner", NOW - 70 * DAY)
    world.media.watch(film, "anna", NOW - 65 * DAY)
    rule(world, watched_by="everyone", older_days=60)
    world.rules.evaluate(Client([]))
    [found] = pending(world)
    assert found["state"] == "listed" and found["label"] == "Old"
    assert found["trash_at"] == NOW + 7 * DAY  # the 7-day grace period by default
    assert (world.films / "Old.mkv").exists()


def test_a_film_one_account_has_not_watched_does_not_match_everyone_but_matches_any(world):
    film = world.media.item(world.films, "Half.mkv", added=NOW - 90 * DAY)
    world.media.watch(film, "owner", NOW - 70 * DAY)
    every = rule(world, watched_by="everyone", older_days=60)
    world.rules.evaluate(Client([]))
    assert pending(world) == []
    world.rules.remove(every)
    rule(world, watched_by="any", older_days=60)
    world.rules.evaluate(Client([]))
    assert [c["state"] for c in pending(world)] == ["listed"]


def test_a_viewer_counts_for_its_account(world):
    film = world.media.item(world.films, "Kid.mkv", added=NOW - 90 * DAY)
    world.media.watch(film, "owner", NOW - 70 * DAY)
    world.media.watch(film, "anna", NOW - 70 * DAY, viewer="v1")  # a Viewer of Anna
    rule(world, watched_by="everyone", older_days=60)
    world.rules.evaluate(Client([]))
    assert len(pending(world)) == 1


def test_the_age_counts_from_the_addition_or_from_the_last_watch(world):
    film = world.media.item(world.films, "Fresh.mkv", added=NOW - 400 * DAY)
    world.media.watch(film, "owner", NOW - 5 * DAY)
    world.media.watch(film, "anna", NOW - 5 * DAY)
    by_watch = rule(world, watched_by="everyone", older_days=60, basis="watched")
    world.rules.evaluate(Client([]))
    assert pending(world) == []  # watched five days ago
    world.rules.remove(by_watch)
    rule(world, watched_by="everyone", older_days=60, basis="added")
    world.rules.evaluate(Client([]))
    assert len(pending(world)) == 1


def test_a_minimum_size_and_a_minimum_rating_narrow_the_rule(world):
    small = world.media.item(world.films, "Small.mkv", added=NOW - 90 * DAY, size=10, rating="6.0")
    big = world.media.item(world.films, "Big.mkv", added=NOW - 90 * DAY, size=9000, rating="8.0")
    for film in (small, big):
        world.media.watch(film, "owner", NOW - 80 * DAY)
        world.media.watch(film, "anna", NOW - 80 * DAY)
    rule(world, watched_by="everyone", older_days=60, min_size=1000)
    world.rules.evaluate(Client([]))
    assert [c["label"] for c in pending(world)] == ["Big.mkv"]


def test_a_maximum_rating_keeps_the_well_rated_films(world):
    good = world.media.item(world.films, "Good.mkv", added=NOW - 90 * DAY, rating="8.1")
    poor = world.media.item(world.films, "Poor.mkv", added=NOW - 90 * DAY, rating="4.0")
    for film in (good, poor):
        world.media.watch(film, "owner", NOW - 80 * DAY)
        world.media.watch(film, "anna", NOW - 80 * DAY)
    rule(world, watched_by="everyone", older_days=60, max_rating=7.0)
    world.rules.evaluate(Client([]))
    assert [c["label"] for c in pending(world)] == ["Poor.mkv"]


def test_a_season_matches_only_when_every_episode_is_watched(world):
    episodes = [
        world.media.item(
            world.films, f"Show S01E0{n}.mkv", added=NOW - 90 * DAY,
            series="Show", season=1, episode=n, tmdb_id="55",
        )
        for n in (1, 2)
    ]  # fmt: skip
    for account in ("owner", "anna"):
        world.media.watch(episodes[0], account, NOW - 80 * DAY)
    rule(world, watched_by="everyone", older_days=60)
    world.rules.evaluate(Client([]))
    assert pending(world) == []
    for account in ("owner", "anna"):
        world.media.watch(episodes[1], account, NOW - 80 * DAY)
    world.rules.evaluate(Client([]))
    [found] = pending(world)
    assert found["kind"] == "season" and found["label"] == "Show, saison 1"
    assert len(found["paths"]) == 2


def test_a_kept_unit_never_matches_again_and_leaves_the_list(world):
    film = world.media.item(world.films, "Keep.mkv", added=NOW - 90 * DAY)
    world.media.watch(film, "owner", NOW - 80 * DAY)
    world.media.watch(film, "anna", NOW - 80 * DAY)
    rule(world, watched_by="everyone", older_days=60)
    world.rules.evaluate(Client([]))
    [found] = pending(world)
    world.rules.keep(found["id"])
    assert pending(world) == []
    world.clock.now += 30 * DAY
    world.rules.evaluate(Client([]))
    assert pending(world) == [] and (world.films / "Keep.mkv").exists()
    assert [k["label"] for k in world.rules.kept()] == ["Keep.mkv"]
    world.rules.unkeep(world.rules.kept()[0]["id"])
    world.rules.evaluate(Client([]))
    assert len(pending(world)) == 1


def test_after_the_grace_period_the_files_go_to_the_corbeille_and_can_be_restored(world):
    film = world.media.item(world.films, "Gone.mkv", added=NOW - 90 * DAY)
    world.media.watch(film, "owner", NOW - 80 * DAY)
    world.media.watch(film, "anna", NOW - 80 * DAY)
    rule(world, watched_by="everyone", older_days=60)
    world.rules.evaluate(Client([]))
    world.clock.now += 6 * DAY
    world.rules.evaluate(Client([]))
    assert (world.films / "Gone.mkv").exists()  # still inside the grace period
    world.clock.now += 2 * DAY
    world.rules.evaluate(Client([]))
    assert not (world.films / "Gone.mkv").exists()
    assert (world.root / TRASH_NAME).exists()
    [found] = pending(world) + world.rules.candidates(states=("trashed",))
    assert found["state"] == "trashed"
    [disk] = world.storage.listing()["disks"]
    [trashed] = disk["items"]
    assert trashed["name"] == "Gone.mkv"
    journal = [j for j in world.storage.journal() if j["kind"] == "trash"]
    assert journal and journal[0]["actor"] == "cleanup"
    world.storage.restore(trashed["id"], "owner")
    assert (world.films / "Gone.mkv").exists()


def test_a_restored_film_is_kept_and_does_not_match_again(world):
    film = world.media.item(world.films, "Back.mkv", added=NOW - 90 * DAY)
    world.media.watch(film, "owner", NOW - 80 * DAY)
    world.media.watch(film, "anna", NOW - 80 * DAY)
    rule(world, watched_by="everyone", older_days=60, grace_days=0)
    world.rules.evaluate(Client([]))
    [trashed] = world.storage.listing()["disks"][0]["items"]
    world.storage.restore(trashed["id"], "owner")
    world.clock.now += DAY
    world.rules.evaluate(Client([]))
    world.rules.evaluate(Client([]))
    assert (world.films / "Back.mkv").exists()
    assert [k["label"] for k in world.rules.kept()] == ["Back.mkv"]


def test_a_unit_that_stops_matching_leaves_the_list(world):
    film = world.media.item(world.films, "Rewatch.mkv", added=NOW - 400 * DAY)
    world.media.watch(film, "owner", NOW - 80 * DAY)
    world.media.watch(film, "anna", NOW - 80 * DAY)
    rule(world, watched_by="everyone", older_days=60, basis="watched")
    world.rules.evaluate(Client([]))
    assert len(pending(world)) == 1
    world.media.watch(film, "anna", NOW)  # watched again today
    world.rules.evaluate(Client([]))
    assert pending(world) == []


@pytest.mark.parametrize("library_hardlink", [False, True])
def test_a_seeded_release_waits_for_its_fin_du_partage_rule_first(world, library_hardlink):
    film = world.media.item(world.films, "Seed.mkv", added=NOW - 90 * DAY)
    world.media.watch(film, "owner", NOW - 80 * DAY)
    world.media.watch(film, "anna", NOW - 80 * DAY)
    fin = FinRule(use_time=True, hours=48, use_ratio=True, ratio=2.0, combine="all")
    rule(world, watched_by="everyone", older_days=60, grace_days=0, fin=fin)
    source = world.films / "Seed.mkv"
    if library_hardlink:
        source = world.films.parent / "downloads" / "Original release.mkv"
        source.parent.mkdir()
        source.hardlink_to(world.films / "Seed.mkv")
    seed = Torrent(
        "a" * 40, "Seed", source.parent, files={source.name: 1}, state="uploading",
        seeding_time=3600, ratio=0.5,
    )  # fmt: skip
    other = source.parent / "Different file.mkv"
    other.write_bytes(source.read_bytes())
    independent = Torrent("b" * 40, "Other", other.parent, files={other.name: 1}, state="uploading")
    client = Client([seed, independent])
    world.rules.evaluate(client)
    world.clock.now += DAY
    world.rules.evaluate(client)
    [found] = pending(world)
    assert found["state"] == "waiting-share" and "Fin du partage" in found["reason"]
    assert (world.films / "Seed.mkv").exists() and client.removed == []
    client.held["a" * 40] = Torrent(
        "a" * 40, "Seed", source.parent, files={source.name: 1}, state="uploading",
        seeding_time=3 * 24 * 3600, ratio=2.5,
    )  # fmt: skip
    world.rules.evaluate(client)
    assert client.removed == [("a" * 40, False)]  # never with its data
    assert not (world.films / "Seed.mkv").exists()
    assert independent.hash in client.held and other.exists()
    if library_hardlink:
        assert source.read_bytes() == b"x"


def test_a_client_that_cannot_be_read_never_cuts_a_seed_short(world):
    film = world.media.item(world.films, "Blind.mkv", added=NOW - 90 * DAY)
    world.media.watch(film, "owner", NOW - 80 * DAY)
    world.media.watch(film, "anna", NOW - 80 * DAY)
    rule(world, watched_by="everyone", older_days=60, grace_days=0)

    def broken(client_id: str) -> Client:
        raise OSError("connection refused")

    world.rules.evaluate(broken)
    world.clock.now += DAY
    world.rules.evaluate(broken)
    assert (world.films / "Blind.mkv").exists()
    assert pending(world)[0]["state"] == "listed"


def test_an_external_watch_source_counts_with_the_medias_state(world):
    film = world.media.item(world.films, "Jelly.mkv", added=NOW - 90 * DAY, tmdb_id="7")

    class Source:
        def evidence(self, client_id, units):
            return {u.key: Evidence(everyone=True, anyone=True, last=NOW - 80 * DAY) for u in units}

    world.rules.sources = [Source()]
    rule(world, watched_by="everyone", older_days=60)
    world.rules.evaluate(Client([]))
    assert film and len(pending(world)) == 1


def test_an_external_source_that_fails_does_not_stop_the_medias_rules(world):
    film = world.media.item(world.films, "Fine.mkv", added=NOW - 90 * DAY)
    world.media.watch(film, "owner", NOW - 80 * DAY)
    world.media.watch(film, "anna", NOW - 80 * DAY)

    class Broken:
        def evidence(self, client_id, units):
            raise OSError("down")

    world.rules.sources = [Broken()]
    rule(world, watched_by="everyone", older_days=60)
    world.rules.evaluate(Client([]))
    assert len(pending(world)) == 1


def test_a_rule_is_validated(world):
    with pytest.raises(ValueError):
        world.rules.add(Rule(client="default", folder="", older_days=-1))
    with pytest.raises(ValueError):
        world.rules.add(Rule(client="default", folder=str(world.films), watched_by="nobody"))


class Flaky:
    """A media server that answers, then cannot be read (timeout, restart), then answers again."""

    name = "plex"

    def __init__(self) -> None:
        self.down = False

    def evidence(self, client_id, units):
        if self.down:
            raise TimeoutError("timed out")
        return {u.key: Evidence(everyone=True, anyone=True, last=NOW - 80 * DAY) for u in units}


def test_a_listed_item_keeps_its_place_while_its_server_cannot_be_read(world):
    world.media.item(world.films, "Slow.mkv", added=NOW - 90 * DAY)
    server = Flaky()
    world.rules.sources = [server]
    rule(world, watched_by="everyone", older_days=60, grace_days=7)
    world.rules.evaluate(Client([]))
    [listed] = pending(world)
    server.down = True
    world.clock.now += DAY
    world.rules.evaluate(Client([]))
    assert [(c["label"], c["matched"]) for c in pending(world)] == [("Slow.mkv", listed["matched"])]
    assert world.rules.unreadable == ["plex"]
    server.down = False
    world.clock.now += DAY
    world.rules.evaluate(Client([]))
    # The grace period kept running from the first match.
    assert [c["matched"] for c in pending(world)] == [listed["matched"]]
    assert world.rules.unreadable == []


def test_nothing_is_trashed_on_the_word_of_a_server_that_cannot_be_read(world):
    world.media.item(world.films, "Due.mkv", added=NOW - 90 * DAY)
    server = Flaky()
    world.rules.sources = [server]
    rule(world, watched_by="everyone", older_days=60, grace_days=1)
    world.rules.evaluate(Client([]))
    server.down = True
    world.clock.now += 2 * DAY
    world.rules.evaluate(Client([]))
    assert (world.films / "Due.mkv").exists()
    assert [c["state"] for c in pending(world)] == ["listed"]
    server.down = False
    world.rules.evaluate(Client([]))
    assert not (world.films / "Due.mkv").exists()


def test_what_the_readable_sources_match_still_goes_ahead(world):
    film = world.media.item(world.films, "Medias.mkv", added=NOW - 90 * DAY)
    world.media.watch(film, "owner", NOW - 80 * DAY)
    world.media.watch(film, "anna", NOW - 80 * DAY)
    server = Flaky()
    server.down = True
    world.rules.sources = [server]
    rule(world, watched_by="everyone", older_days=60, grace_days=0)
    world.rules.evaluate(Client([]))
    assert not (world.films / "Medias.mkv").exists()  # Médias alone says everyone watched it


def test_a_media_server_that_times_out_is_named_as_unreadable():
    from torrentlinker.cleanup_rules import Unit
    from torrentlinker.media_server_watch import MediaServersWatch

    class Server:
        kind = "jellyfin"

        def users(self):
            raise ValueError("The server returned HTTP 503.")

    class Servers:
        def sources(self):
            return [(Server(), [])]

    watch = MediaServersWatch(Servers())  # type: ignore[arg-type]
    unit = Unit(
        key="film:x", kind="film", label="X", items=(), paths=(), size=1, added=0.0, rating=0.0
    )
    assert watch.evidence("default", [unit]) == {}
    assert watch.unreadable == ["jellyfin"]


def due_film(world, name: str, **fields) -> Path:
    film = world.media.item(world.films, name, added=NOW - 90 * DAY)
    world.media.watch(film, "owner", NOW - 80 * DAY)
    world.media.watch(film, "anna", NOW - 80 * DAY)
    rule(world, watched_by="everyone", older_days=60, grace_days=0, **fields)
    return world.films / name


def run_twice(world, client) -> None:
    world.rules.evaluate(client)
    world.clock.now += DAY
    world.rules.evaluate(client)


@pytest.mark.parametrize("state", ["stoppedUP", "pausedUP", "error", "missingFiles"])
def test_a_torrent_in_any_state_waits_for_its_fin_du_partage_and_leaves_before_the_trash(
    world, state
):
    fin = FinRule(use_time=True, hours=48, use_ratio=False)
    path = due_film(world, "Stopped.mkv", fin=fin)
    held = Torrent("c" * 40, "Stopped", path.parent, files={path.name: 1}, state=state)
    client = Client([held])
    run_twice(world, client)
    [found] = pending(world)
    assert found["state"] == "waiting-share" and "Fin du partage" in found["reason"]
    assert path.exists() and client.removed == []
    client.held[held.hash] = Torrent(
        held.hash, "Stopped", path.parent, files={path.name: 1}, state=state,
        seeding_time=3 * 24 * 3600,
    )  # fmt: skip
    world.rules.evaluate(client)
    assert client.removed == [(held.hash, False)] and not path.exists()


def test_a_client_path_with_no_mapping_trashes_nothing_and_says_why(world):
    path = due_film(world, "Unmapped.mkv")
    held = Torrent(
        "d" * 40, "Unmapped", Path("/data/torrents"), files={path.name: 1}, state="uploading"
    )
    client = Client([held])
    run_twice(world, client)
    [found] = pending(world)
    assert path.exists() and client.removed == []
    assert found["state"] == "listed" and "Path Mappings" in found["reason"]


def test_a_rule_on_one_title_of_a_pack_leaves_the_pack_in_its_client(world):
    path = due_film(world, "Part1.mkv")
    other = world.films / "Part2.mkv"
    other.write_bytes(b"y")
    pack = Torrent(
        "e" * 40, "Pack", world.films, files={path.name: 1, other.name: 1, "Part1.srt": 1},
        state="uploading",
    )  # fmt: skip
    client = Client([pack])
    run_twice(world, client)
    [found] = pending(world)
    assert path.exists() and other.exists() and client.removed == []
    assert "other titles" in found["reason"]


def test_files_a_torrent_of_another_client_still_uses_are_not_trashed(world):
    path = due_film(world, "Shared.mkv")
    world.storage.torrents_using = lambda p: [
        {"client_id": "other", "client": "Other", "hash": "f" * 40, "name": "Twin"}
    ]
    run_twice(world, Client([]))
    [found] = pending(world)
    assert path.exists() and found["state"] == "failed" and "Twin" in found["reason"]
