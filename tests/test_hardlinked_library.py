import os
from pathlib import Path

from torrentlinker.domain import ItemState, LibraryFolder, LocalItem, Torrent
from torrentlinker.library import build_library
from torrentlinker.reconcile import classify
from torrentlinker.web.library import Library


def test_reconcile_by_inode_and_mark_the_library_rows(tmp_path):
    library, downloads = tmp_path / "Films", tmp_path / "complete"
    library.mkdir()
    downloads.mkdir()
    source = downloads / "Scene.Release.mkv"
    source.write_bytes(b"film")
    linked = library / "My Film.mkv"
    os.link(source, linked)
    copy = library / "Independent.mkv"
    copy.write_bytes(source.read_bytes())
    pack = library / "Two films"
    pack.mkdir()
    os.link(source, pack / "First.mkv")
    (pack / "Second.mkv").write_bytes(b"film")
    torrent = Torrent("a" * 40, source.name, downloads, {source.name: 4})

    entries = build_library([LibraryFolder(library)], [torrent])
    by_path = {e.item.path: e for e in entries}
    for path, state in ((linked, ItemState.SEEDED), (pack, ItemState.PARTIALLY_SEEDED)):
        assert by_path[path].state == state
        assert by_path[path].hardlinked
        assert by_path[path].torrent_hashes == {torrent.hash}
    assert by_path[copy].state == ItemState.ORPHAN
    assert not by_path[copy].hardlinked
    panel = Library.__new__(Library)
    panel.entries, panel.selection_rows = entries, {}
    assert {Path(row["path"]) for row in panel.rows() if row["hardlinked"]} == {linked, pack}


def test_pack_registration_does_not_seed_linked_individual_episodes(tmp_path):
    downloads, library = tmp_path / "downloads", tmp_path / "Season"
    downloads.mkdir()
    library.mkdir()
    for episode in ("E1", "E2"):
        (downloads / episode).write_bytes(b"video")
        os.link(downloads / episode, library / (episode + ".mkv"))
    pack = Torrent("pack", "Season", downloads, {"E1": 5, "E2": 5})
    item = LocalItem(library / "E1.mkv", {"E1.mkv": 5}, within=library)
    assert classify([item], [pack])[item.path] == ItemState.ORPHAN
    single = Torrent("single", "E1", downloads, {"E1": 5})
    assert classify([item], [pack, single])[item.path] == ItemState.SEEDED
