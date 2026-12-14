"""Folders a connected Sonarr or Radarr owns are left alone until it is disconnected (#241).
The instance is a fake behind the read-only source interface; the disks are real."""

from __future__ import annotations

import json
import threading
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.test_ranger import World
from torrentlinker.arr_guard import ArrGuard
from torrentlinker.arr_sources import ArrConnections
from torrentlinker.auto_tidy import AutoTidy
from torrentlinker.domain import Torrent
from torrentlinker.file_storage import StorageError
from torrentlinker.library_replace import FinRule, Replacements


@pytest.fixture
def world(tmp_path: Path) -> World:
    return World(tmp_path)


class Secrets(dict):
    def update(self, values):
        super().update(values)


class Instance:
    """What the instance reports: where its movies live and which category it downloads in."""

    def __init__(self, roots: list[str], category: str = "") -> None:
        self.answers = True
        self.resources = {
            "rootfolder": [{"id": n, "path": p} for n, p in enumerate(roots, 1)],
            "downloadclient": [{"id": 1, "fields": [{"name": "movieCategory", "value": category}]}]
            if category
            else [],
        }

    def request(self, method, resource, **params):
        assert method == "GET"
        if not self.answers:
            raise ValueError("Could not read the instance API response.")
        return self.resources[resource]


def connect(world: World, app: str, instance: Instance, torrents: list[Torrent] = ()):
    """Connect a fake instance to the world's storage, as Settings does."""
    client = SimpleNamespace(torrents=lambda with_files: list(torrents))
    setup = SimpleNamespace(
        _root=None,
        path=world.data / "settings.json",
        lock=threading.RLock(),
        secrets=Secrets(),
        roots=[world.root],
        settings=SimpleNamespace(
            library_folders=[], client_profiles=[SimpleNamespace(id="c")], path_mappings=[]
        ),
        for_client=lambda _id: SimpleNamespace(settings=setup.settings, client=lambda: client),
    )
    setup.secrets.get = lambda key: "key"  # type: ignore[method-assign]
    url = f"http://{app}.test"
    (world.data / "arr-connections.json").write_text(
        json.dumps({app: {"app": app, "url": url, "instance_name": "Disposable"}})
    )
    guard = ArrGuard(setup, make_source=lambda url, key: instance, ttl=0)
    world.storage.owner_of = guard.owner
    return guard, ArrConnections(setup)


def test_manual_ranger_on_a_film_under_a_radarr_root_is_refused_naming_radarr(world: World):
    film = world.films / "Gourou (2026)"
    film.mkdir()
    (film / "Gourou (2026).mkv").write_bytes(b"g" * 10)
    world.organise()
    guard, connections = connect(world, "radarr", Instance(["/data/Films"]))
    rows = [{"top": str(film), "prov": str(world.films), "kind": "film"}]
    with pytest.raises(StorageError, match=r"Radarr \(Disposable\) manages this folder"):
        world.queue.enqueue("Ranger", "owner", rows)
    assert world.tasks.snapshot() == []
    world.queue.enqueue("Ranger", "owner", rows, override=True)  # one action, by the Owner
    assert len(world.tasks.snapshot()) == 1
    connections.disconnect("radarr")
    assert guard.owner(film) is None  # disconnecting lifts the guard
    world.queue.enqueue("Ranger", "owner", rows)


def test_ranging_into_a_radarr_root_is_refused_too(world: World):
    world.organise()
    connect(world, "radarr", Instance(["/data/Films"]))
    item = next(i for i in world.board.items(str(world.old)) if i.name.startswith("Alien"))
    world.queue.enqueue(
        "Ranger", "owner", [{"top": item.path, "prov": str(world.old), "kind": "film"}]
    )
    [task] = world.tasks.snapshot()
    assert task["items"][0]["state"] == "failed"
    assert "Radarr (Disposable) manages this folder" in task["items"][0]["reason"]
    assert Path(item.path).exists()


def test_fichiers_trash_rename_and_move_under_a_root_need_the_override(world: World):
    film = world.films / "Gourou (2026)" / "Gourou (2026).mkv"
    film.parent.mkdir()
    film.write_bytes(b"g" * 10)
    guard, connections = connect(world, "radarr", Instance(["/data/Films"]))
    for kind, item in (
        ("trash", {"from": str(film)}),
        ("rename", {"from": str(film), "to": str(film.with_name("Other.mkv"))}),
        ("move", {"from": str(world.old / "IMG_3310.mov"), "to": str(film.parent)}),
    ):
        with pytest.raises(StorageError, match="Radarr .* manages this folder"):
            world.tasks.submit(kind, [item], "owner")
    assert film.exists() and (world.old / "IMG_3310.mov").exists()
    world.tasks.submit("trash", [{"from": str(film)}], "owner", override=True)
    assert not film.exists()
    connections.disconnect("radarr")
    other = world.films / "Other.mkv"
    other.write_bytes(b"o")
    world.tasks.submit("trash", [{"from": str(other)}], "owner")
    assert not other.exists()


def test_replace_and_fin_du_partage_refuse_old_files_under_a_root(world: World):
    film = world.films / "Gourou (2026)" / "Gourou (2026).mkv"
    film.parent.mkdir()
    film.write_bytes(b"g" * 10)
    connect(world, "radarr", Instance(["/data/Films"]))
    replacements = Replacements(world.data, world.storage)
    args = dict(new_hash="a" * 40, old_paths=[film], replace=True, wait=True, rule=FinRule(),
                actor="owner")  # fmt: skip
    with pytest.raises(StorageError, match="Radarr .* manages this folder"):
        replacements.start("c", "Gourou", **args)
    assert replacements.runs() == []
    replacements.start("c", "Gourou", override=True, **args)
    assert len(replacements.runs()) == 1


def test_a_download_finishing_in_sonarr_s_category_folder_queues_no_task(world: World):
    category = world.root / "Downloads" / "tv-sonarr"
    release = category / "Example.2005.S01E01.1080p.WEB.mkv"
    category.mkdir(parents=True)
    release.write_bytes(b"e" * 10)
    world.board.download_folders = lambda: [world.root / "Downloads"]
    world.organise()
    world.board.set_role(str(world.root / "Downloads"), "prov")
    torrent = Torrent(
        "e" * 40, release.name, category, {release.name: 10}, state="uploading", progress=0.5,
        category="tv-sonarr",
    )  # fmt: skip
    guard, connections = connect(
        world, "sonarr", Instance(["/data/Series"], category="tv-sonarr"), [torrent]
    )
    queued: list = []
    tidy = AutoTidy(
        world.data, lambda label, actor, rows: queued.append(rows), owner_of=world.storage.owner_of
    )
    roots = world.board.auto_roots()
    done = replace(torrent, progress=1.0)
    assert tidy.tick("c", [torrent], roots) == []
    assert tidy.tick("c", [done], roots) == [] and queued == []  # Sonarr's folder: left alone
    [refused] = tidy.results()
    assert refused["hash"] == done.hash and refused["state"] == "skipped"
    assert refused["detail"] == guard.owner(release) == "Sonarr (Disposable) manages this folder."
    assert tidy.tick("c", [done], roots) == [] and tidy.results() == [refused]
    assert world.queue.enqueue("Ranger", "Rangement automatique", [
        {"top": str(release), "prov": str(category.parent), "kind": "series"}
    ]) == ""  # fmt: skip
    assert world.tasks.snapshot() == []
    connections.disconnect("sonarr")
    assert tidy.tick("c", [done], roots) == ["queued"]  # the guard is gone with the source
    assert [(r["hash"], r["state"]) for r in tidy.results()] == [(done.hash, "queued")]


def test_a_source_that_stops_answering_keeps_its_last_known_folders(world: World):
    category = world.root / "Downloads" / "tv-sonarr"
    category.mkdir(parents=True)
    torrent = Torrent("e" * 40, "x", category, {"x.mkv": 1}, category="tv-sonarr")
    instance = Instance(["/data/Films"], category="tv-sonarr")
    guard, connections = connect(world, "sonarr", instance, [torrent])
    assert guard.owner(world.films) and guard.owner(category)
    instance.answers = False  # an update restart, a network blip
    assert guard.owner(world.films) and guard.owner(category)
    again = ArrGuard(guard.setup, make_source=lambda url, key: instance, ttl=0)
    assert again.owner(world.films) and again.owner(category)  # after an app restart too
    connections.disconnect("sonarr")
    assert again.owner(world.films) is None and again.owner(category) is None
    assert json.loads((world.data / "arr-owned.json").read_text()) == {}


def test_a_source_never_read_guards_nothing_and_logs_once(world: World, caplog):
    instance = Instance(["/data/Films"])
    instance.answers = False
    guard, _ = connect(world, "radarr", instance)
    assert guard.owner(world.films) is None and guard.owner(world.films) is None
    assert len([r for r in caplog.records if "does not answer" in r.message]) == 1
