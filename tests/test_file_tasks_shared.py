"""A file several torrents share moves once and the others follow (ADR-0029, rule 3, #222).
Fake Torrent Clients only: they record what they are told and move nothing on their own."""

# ruff: noqa: F811  (the `world` fixture is imported, then used as an argument)

from dataclasses import replace
from pathlib import Path

from tests.test_file_tasks import SeedClient, one, world  # noqa: F401
from torrentlinker.domain import Torrent
from torrentlinker.file_annotations import seeds_of, seeds_under
from torrentlinker.file_tasks import Tasks

A, B = "a" * 40, "b" * 40


class Follower(SeedClient):
    """The second client: it is pointed at files already moved, so it moves nothing."""

    def __init__(self, torrent, native=True, rechecked=1.0):
        super().__init__(torrent, native)
        self.rechecked = rechecked
        self.original = torrent.save_path

    def set_location(self, hash, path):
        self.calls.append(("set_location", hash, path))
        self.torrents[hash] = replace(self.torrents[hash], save_path=Path(path))

    def recheck(self, hash):
        self.checking.add(hash)
        self.calls.append(("recheck", hash))
        self.torrents[hash] = replace(
            self.torrents[hash],
            progress=1.0 if self.torrents[hash].save_path == self.original else self.rechecked,
        )


def shared_world(world, link_root="", rechecked=1.0):
    root, storage, _ = world
    films = root / "Films"
    first = Torrent(A, "Dune.mkv", films, files={"Dune.mkv": 3000}, state="uploading", progress=1.0)
    second = Torrent(
        B, "Dune.mkv", films, files={"Dune.mkv": 3000}, state="uploading", progress=1.0
    )
    one_client, other = SeedClient(first, True), Follower(second, rechecked=rechecked)
    clients = {"c411": one_client, "tr4ker": other}

    def seeds(path):
        known = [(cid, cid, t) for cid, c in clients.items() for t in c.torrents.values()]
        return seeds_under(path, seeds_of(known))

    tasks = Tasks(
        storage, seeds=seeds, client_of=clients.get, threaded=False,
        link_root_of=lambda cid: link_root if cid == "tr4ker" else "",
    )  # fmt: skip
    return root, tasks, one_client, other


def test_a_move_of_a_shared_file_moves_it_once_and_re_points_the_other_torrent(world):
    root, tasks, first, second = shared_world(world)
    _, item = one(tasks, "move", root / "Films" / "Dune.mkv", root / "Downloads")
    assert item["state"] == "done", item
    assert (root / "Downloads" / "Dune.mkv").exists() and not (root / "Films" / "Dune.mkv").exists()
    assert ("set_location", A, str(root / "Downloads")) in first.calls
    assert ("set_location", B, str(root / "Downloads")) in second.calls
    assert ("recheck", B) in second.calls and ("start", B) in second.calls
    assert second.torrents[B].save_path == root / "Downloads"
    assert item["torrents"] == ["Dune.mkv", "Dune.mkv"]  # the confirmation lists both


def test_a_rename_re_points_the_other_torrent_to_links_in_its_link_folder(world, tmp_path):
    links = tmp_path / "liens"
    links.mkdir()
    root, tasks, first, second = shared_world(world, link_root=str(links))
    _, item = one(tasks, "rename", root / "Films" / "Dune.mkv", root / "Films" / "Dune (2021).mkv")
    assert item["state"] == "done", item
    assert ("rename_file", "Dune.mkv", "Dune (2021).mkv") in first.calls
    folder = second.torrents[B].save_path
    assert folder.parent == links and (folder / "Dune.mkv").is_symlink()
    assert (folder / "Dune.mkv").resolve() == (root / "Films" / "Dune (2021).mkv").resolve()
    assert ("recheck", B) in second.calls


def test_without_a_link_folder_a_layout_that_differs_is_refused_before_anything_moves(world):
    root, tasks, first, second = shared_world(world)
    _, item = one(tasks, "rename", root / "Films" / "Dune.mkv", root / "Films" / "Dune (2021).mkv")
    assert item["state"] == "failed" and item["reason"].startswith("Dossier de liens requis")
    assert (root / "Films" / "Dune.mkv").exists() and not first.calls
    assert not second.calls


def test_a_failed_recheck_puts_every_torrent_back_at_its_old_place_still_seeding(world):
    root, tasks, first, second = shared_world(world, rechecked=0.5)
    second.torrents[A] = replace(second.torrents.pop(B), hash=A)
    _, item = one(tasks, "move", root / "Films" / "Dune.mkv", root / "Downloads")
    assert item["state"] == "failed", item
    assert (root / "Films" / "Dune.mkv").exists() and not (root / "Downloads" / "Dune.mkv").exists()
    assert first.torrents[A].save_path == root / "Films"
    assert second.torrents[A].save_path == root / "Films"
    assert second.calls[-1] == ("start", A)  # it seeds again


def test_same_hash_in_two_profiles_is_moved_and_rechecked_in_both(world):
    root, tasks, first, second = shared_world(world)
    second.torrents[A] = replace(second.torrents.pop(B), hash=A)
    _, item = one(tasks, "move", root / "Films" / "Dune.mkv", root / "Downloads")
    assert item["verified"] and item["state"] == "done", item
    assert first.torrents[A].save_path == second.torrents[A].save_path == root / "Downloads"
    assert ("recheck", A) in second.calls
    assert (root / "Downloads" / "Dune.mkv").read_bytes() == b"d" * 3000
    assert not (root / "Films" / "Dune.mkv").exists()


def test_original_behind_a_mapped_link_is_protected_in_a_fresh_listing(world, tmp_path):
    from torrentlinker.file_annotations import link_sources
    from torrentlinker.paths import PathMapper, PathMapping

    root, storage, _ = world
    original = root / "Films" / "Dune.mkv"
    links = tmp_path / "Links" / "layout"
    links.mkdir(parents=True)
    (links / "renamed.mkv").symlink_to("/media/Films/Dune.mkv")
    mapper = PathMapper([PathMapping(str(root), "/media")])
    torrent = Torrent(A, "renamed.mkv", links, {"renamed.mkv": 3000}, state="uploading")
    originals = link_sources("box", "box", torrent, mapper)
    tasks = Tasks(storage, threaded=False, seeds=lambda path: seeds_under(path, originals))
    _, item = one(tasks, "move", original, root / "Downloads")
    assert item["state"] == "failed" and "Link Folder" in item["reason"]
    assert original.read_bytes() == b"d" * 3000


def test_repoint_only_single_file_rename_uses_client_namespace(world, tmp_path):
    root, storage, _ = world
    links = tmp_path / "Links"
    links.mkdir()
    old = root / "Films" / "Dune.mkv"
    new = old.parent / "Dune (2021)" / "Dune (2021).mkv"
    torrent = Torrent(A, old.name, old.parent, {old.name: 3000}, state="uploading")
    client = Follower(torrent, native=False)
    client.client_path = lambda path: str(path).replace(str(root), "/remote")
    tasks = Tasks(
        storage,
        seeds=lambda path: seeds_under(path, seeds_of([("box", "box", torrent)])),
        client_of=lambda _: client,
        link_root_of=lambda _: str(links),
        threaded=False,
    )
    _, item = one(tasks, "rename", old, new)
    assert item["state"] == "done", item
    assert new.read_bytes() == b"d" * 3000 and not old.exists()
    layout = client.torrents[A].save_path
    assert layout.parent == links and (layout / old.name).readlink() == Path(
        client.client_path(new)
    )
    assert ("recheck", A) in client.calls and client.calls[-1] == ("start", A)


def test_failed_shared_rename_keeps_link_layout_when_follower_cannot_roll_back(world, tmp_path):
    links = tmp_path / "links"
    links.mkdir()
    root, tasks, _, follower = shared_world(world, link_root=str(links), rechecked=0.5)
    relocate = follower.set_location

    def refuse_original(hash, path):
        if Path(path) == follower.original:
            raise RuntimeError("original location refused")
        relocate(hash, path)

    follower.set_location = refuse_original
    source = root / "Films" / "Dune.mkv"
    _, item = one(tasks, "rename", source, source.with_name("Dune (2021).mkv"))
    assert item["state"] == "failed" and "Recovery needs attention" in item["reason"]
    assert not item["verified"]
    assert source.read_bytes() == b"d" * 3000
    assert (follower.torrents[B].save_path / source.name).is_symlink()
    assert ("start", B) not in follower.calls


def test_overlapping_torrents_restore_names_when_client_applies_rename_then_errors(world):
    root, storage, _ = world
    save = root / "Films"
    season = save / "series" / "season"
    season.mkdir(parents=True)
    source = season / "episode.mkv"
    target = season / "new.mkv"
    source.write_bytes(b"episode")
    old = source.relative_to(save).as_posix()
    new = target.relative_to(save).as_posix()
    primary = SeedClient(Torrent(A, "series", save, {old: 7}), True)
    secondary = SeedClient(Torrent(B, "season", save, {old: 7}), True)
    apply = secondary.rename_file

    def rename(hash, before, after):
        apply(hash, before, after)
        if after == new:
            raise RuntimeError("lost client response")

    secondary.rename_file = rename
    clients = {"primary": primary, "secondary": secondary}
    seeds = seeds_of([(name, name, t) for name, c in clients.items() for t in c.torrents.values()])
    tasks = Tasks(
        storage, seeds=lambda p: seeds_under(p, seeds), client_of=clients.get, threaded=False
    )
    _, item = one(tasks, "rename", source, target)
    assert item["state"] == "failed" and "lost client response" in item["reason"]
    assert source.read_bytes() == b"episode" and not target.exists()
    assert old in primary.torrents[A].files and old in secondary.torrents[B].files

    secondary.rename_file = apply
    for client, key in ((primary, A), (secondary, B)):
        client.torrents[key] = replace(client.torrents[key], progress=1)
    _, item = one(tasks, "rename", source, target)
    tasks.undo_operation(item["operation"], "owner")
    assert source.read_bytes() == b"episode" and not target.exists()
    assert old in primary.torrents[A].files and old in secondary.torrents[B].files


def test_shared_move_undo_survives_restart(world):
    root, tasks, first, second = shared_world(world)
    source, to = root / "Films/Dune.mkv", root / "Downloads"
    _, item = one(tasks, "move", source, to)
    restarted = Tasks(tasks.storage, seeds=tasks.seeds, client_of=tasks.client_of, threaded=False)
    assert restarted.undo_operation(item["operation"], "owner") == str(source)
    assert source.exists() and not (to / source.name).exists()
    for client, hash in ((first, A), (second, B)):
        assert client.torrents[hash].save_path == source.parent
        assert ("recheck", hash) in client.calls


def test_shared_rename_undo_validates_layout_and_owners(world, tmp_path):
    import pytest

    from torrentlinker.file_storage import StorageError

    links = tmp_path / "layouts"
    links.mkdir()
    root, tasks, first, second = shared_world(world, str(links))
    source, final = root / "Films/Dune.mkv", root / "Films/Renamed.mkv"
    _, item = one(tasks, "rename", source, final)
    layout = second.torrents[B].save_path
    extra = layout / "unrelated"
    extra.write_bytes(b"keep")
    with pytest.raises(StorageError, match="contents changed"):
        tasks.undo_operation(item["operation"], "owner")
    assert final.exists() and not source.exists() and extra.read_bytes() == b"keep"
    extra.unlink()
    tasks.undo_operation(item["operation"], "owner")
    assert source.exists() and not final.exists() and not layout.exists()
    assert first.torrents[A].files == second.torrents[B].files == {"Dune.mkv": 3000}


def test_repoint_only_cross_disk_undo_restores_retained_original(world, monkeypatch):
    import pytest

    from tests.test_file_tasks import seeded_world
    from torrentlinker import file_tasks
    from torrentlinker.file_storage import StorageError

    root, storage, tasks, client = seeded_world(world, native=False)
    monkeypatch.setattr(file_tasks, "same_device", lambda a, b: False)
    client.torrents[A] = replace(client.torrents[A], progress=1)
    source, target = root / "Films/Dune.mkv", root / "Downloads/Dune.mkv"
    inode = source.stat().st_ino
    _, item = one(tasks, "move", source, target.parent)
    assert item["verified"]
    with pytest.raises(StorageError, match="may not touch"):
        tasks.undo_operation(item["operation"], "member", lambda path: path == target)
    tasks.undo_operation(item["operation"], "owner")
    assert source.stat().st_ino == inode and not target.exists()
    assert client.torrents[A].save_path == source.parent
    assert all(
        entry["id"] != item["trashed"]
        for disk in storage.listing()["disks"]
        for entry in disk["items"]
    )


def test_failed_inverse_recheck_restores_both_clients_and_allows_retry(world, monkeypatch):
    import pytest

    from torrentlinker import file_move_undo
    from torrentlinker.file_storage import StorageError

    root, tasks, first, second = shared_world(world)
    source, to = root / "Films/Dune.mkv", root / "Downloads"
    _, item = one(tasks, "move", source, to)
    original = file_move_undo.verify_at

    def reject_second(client, key, folder, **kwargs):
        if key == B and folder == source.parent:
            raise StorageError("fixture verification failed")
        original(client, key, folder, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(file_move_undo, "verify_at", reject_second)
        with pytest.raises(StorageError, match="^fixture verification failed$"):
            tasks.undo_operation(item["operation"], "owner")
    assert not source.exists() and (to / source.name).read_bytes() == b"d" * 3000
    assert first.torrents[A].save_path == second.torrents[B].save_path == to
    restarted = Tasks(tasks.storage, seeds=tasks.seeds, client_of=tasks.client_of, threaded=False)
    restarted.undo_operation(item["operation"], "owner")
    assert first.torrents[A].save_path == second.torrents[B].save_path == source.parent


def test_native_client_moves_shared_bytes_when_repoint_only_client_is_listed_first(world):
    root, storage, _ = world
    old, new = root / "Films", root / "Downloads"
    torrent = Torrent(A, "Dune.mkv", old, files={"Dune.mkv": 3000}, state="uploading", progress=1.0)
    follower = Follower(torrent, native=False)
    follower.set_location = None
    native = SeedClient(torrent, native=True)
    clients = {"repoint-first": follower, "native-second": native}

    def seeds(path):
        known = [(cid, cid, c.torrents[A]) for cid, c in clients.items()]
        return seeds_under(path, seeds_of(known))

    tasks = Tasks(storage, seeds=seeds, client_of=clients.get, threaded=False)
    _, item = one(tasks, "move", old / torrent.name, new)
    assert item["state"] == "done", item
    assert (
        item["verified"] and native.torrents[A].save_path == follower.torrents[A].save_path == new
    )
    assert ("set_location", A, str(new)) in native.calls
    assert ("repoint", A, str(new)) in follower.calls
    assert follower.calls[-1] == ("start", A)
    assert not (old / torrent.name).exists()
    assert (new / torrent.name).read_bytes() == b"d" * 3000
    tasks.undo_operation(item["operation"], "owner")
    assert native.torrents[A].save_path == follower.torrents[A].save_path == old
    assert (old / torrent.name).read_bytes() == b"d" * 3000
    assert not (new / torrent.name).exists()
