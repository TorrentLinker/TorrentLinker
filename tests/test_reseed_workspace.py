"""Real symlinks and torrent hashes through the shared desktop/web workflow."""

import hashlib
import os
import threading
from pathlib import Path

import pytest

from tests.fake_qbit import FakeQbit
from tests.torrents import make_torrent
from torrentlinker.domain import ContentKind, ItemState, LibraryFolder, PathMapping
from torrentlinker.indexer import Candidate
from torrentlinker.library import LibraryEntry, indexer_contents
from torrentlinker.matching import Match, match
from torrentlinker.paths import PathMapper
from torrentlinker.reconcile import classify
from torrentlinker.reseed_links import prepare_links, validate_links
from torrentlinker.reseed_workspace import ReseedWorkspace, candidate_review_error
from torrentlinker.review import remember_candidates, remembered_candidates
from torrentlinker.scan import scan_item
from torrentlinker.torrent_meta import read_torrent
from torrentlinker.web.jobs import JobStop
from torrentlinker.web.library import Library
from torrentlinker.web.security import ServerSecrets
from torrentlinker.web.setup import Setup


class CheckingClient(FakeQbit):
    outcome = 1.0

    def recheck(self, hash):
        super().recheck(hash)
        self.polls = 0

    def torrent(self, hash, **kwargs):
        if (
            hash in self.by_hash
            and hash in self.rechecked
            and self.by_hash[hash].state == "checkingUP"
        ):
            self.polls += 1
            if self.polls >= 2:
                self.finish_check(hash, self.outcome)
        return super().torrent(hash, **kwargs)


def workspace(tmp_path, client=None, filename="Été - mon film.mkv"):
    config, library_root, links = (tmp_path / name for name in ("config", "Library", "Links"))
    for directory in (config, library_root, links):
        directory.mkdir()
    original = library_root / filename
    original.write_bytes(b"original content" * 5000)
    release = tmp_path / "Release.mkv"
    release.write_bytes(original.read_bytes())
    data = make_torrent(release)
    release.unlink()
    meta = read_torrent(data)
    client = client or CheckingClient()
    setup = Setup(config, (library_root, links), ServerSecrets(config), lambda *args: client)
    setup.configured = True
    setup.settings.profile().reseed_layout = "links"
    folder = LibraryFolder(library_root, 1, ContentKind.MOVIE)
    setup.settings.library_folders = [folder]
    setup.secrets.update({"indexer-api-key": "fixture-key"})
    indexer = setup.indexer()
    candidate = Candidate(
        meta.name,
        original.stat().st_size,
        "https://c411.org/download/fixture",
        infohash=meta.infohash,
    )
    remember_candidates(setup.store, indexer, original, [candidate])
    setup.store.cache_torrent(
        hashlib.sha1(indexer.redact(candidate.download_url).encode()).hexdigest(), data
    )
    library = Library(setup)
    library.entries = [LibraryEntry(folder, scan_item(original), ItemState.ORPHAN)]
    return ReseedWorkspace(library), client, original, links, meta


def run(board, original, links, action="all", stop=None, report=lambda _: None):
    return board.run([str(original)], action, str(links), stop or JobStop(), report)


@pytest.mark.parametrize(
    ("candidates", "expected"),
    [
        ([{"match": "none", "archive": False}], "none match this item's files"),
        ([{"match": "partial", "archive": False}], "Only partial Candidates"),
        ([{"match": "full", "archive": True}], "inside an archive"),
        (
            [{"match": "full", "archive": False, "files": [{"status": "ignored"}]}],
            "Full verification requires those files",
        ),
    ],
)
def test_candidate_review_error_describes_the_actual_match(candidates, expected):
    assert expected in candidate_review_error(candidates)


def test_old_generic_review_error_is_explained_from_saved_candidates(tmp_path):
    board, _client, original, _links, _meta = workspace(tmp_path)
    board.setup.store.save_reseed_record(
        str(original),
        {
            "stage": "incomplete",
            "error": "Incomplete or archived content needs a separate review.",
            "candidates": [{"match": "none", "archive": False}],
        },
    )

    assert "none match this item's files" in board.rows()[0]["error"]


def test_resumed_run_scans_after_library_memory_is_lost(tmp_path):
    board, client, original, links, meta = workspace(tmp_path)
    board.library.entries = []

    result = run(board, original, links)

    assert result["seeded"] == 1
    assert client.torrent(meta.infohash) is not None


def test_selected_candidate_ignores_an_unavailable_other_result(tmp_path, monkeypatch):
    board, client, original, links, meta = workspace(tmp_path)
    indexer = board.setup.indexer()
    good = remembered_candidates(board.setup.store, indexer, original)[0]
    stale = Candidate(
        "Unrelated stale result", good.size, "https://c411.org/download/stale", infohash="f" * 40
    )
    remember_candidates(board.setup.store, indexer, original, [stale, good])
    review = board.library.review

    def with_stale_result(path, stop, *, key="", action=""):
        if action == "check" and key == stale.infohash:
            raise ValueError("Stale candidate returned 404")
        return review(path, stop, key=key, action=action)

    monkeypatch.setattr(board.library, "review", with_stale_result)
    result = board.run(
        [str(original)], "all", str(links), JobStop(), lambda _: None, key=meta.infohash
    )

    assert result["seeded"] == 1, result["errors"]
    assert client.torrent(meta.infohash) is not None


def test_all_steps_use_links_and_seed_without_renaming_sources(tmp_path):
    board, client, original, links, meta = workspace(tmp_path)
    before = original.read_bytes(), original.stat().st_ino
    phases = []
    result = run(board, original, links, report=lambda p: phases.append(p["phase"]))
    assert not result["errors"], result
    assert result["seeded"] == 1
    row = result["rows"][0]
    assert row["stage"] == "seeding"
    link = Path(row["destination"]) / "Release.mkv"
    assert link.is_symlink() and link.resolve() == original
    assert (original.read_bytes(), original.stat().st_ino) == before
    assert not any("rename" in c for c in client.calls)
    assert client.started == [meta.infohash]
    assert "c411" in client.torrent(meta.infohash).tags
    assert {"find", "compare", "prepare", "local-hash", "client-hash", "seed"} <= set(phases)
    assert board.setup.store.for_client("another").reseed_records() == {}
    # The Library recognizes the original as seeded after restart/rescan.
    client._set(meta.infohash, tracker="https://c411.org/announce")
    torrents = indexer_contents(client, board.setup.store, "https://c411.org/api/torznab")
    assert classify([scan_item(original)], torrents)[original] == ItemState.SEEDED
    assert ReseedWorkspace(board.library).rows()[0]["stage"] == "seeding"


def test_pause_then_cancel_keeps_prepared_links_and_can_resume(tmp_path):
    board, client, original, links, _meta = workspace(tmp_path)
    stop, prepared = JobStop(), threading.Event()
    result = []

    def report(p):
        if p["phase"] == "prepare" and p.get("rows"):
            stop.paused.set()
            prepared.set()

    worker = threading.Thread(
        target=lambda: result.append(run(board, original, links, stop=stop, report=report))
    )
    worker.start()
    assert prepared.wait(5)
    assert not client.by_hash and not client.started
    stop.set()
    worker.join(5)
    assert not worker.is_alive()
    assert result[0]["cancelled"]
    destination = result[0]["rows"][0]["destination"]
    resumed = run(ReseedWorkspace(board.library), original, links)
    assert resumed["seeded"] == 1, resumed
    assert resumed["rows"][0]["destination"] == destination


def test_bad_source_hash_never_reaches_the_client(tmp_path):
    board, client, original, links, _meta = workspace(tmp_path)
    original.write_bytes(b"x" * original.stat().st_size)
    result = run(board, original, links)
    assert result["errors"] and not client.by_hash and not client.started
    assert original.read_bytes() == b"x" * original.stat().st_size


def test_failed_client_check_keeps_sources_and_never_seeds(tmp_path):
    client = CheckingClient()
    client.outcome = 0.0
    board, _, original, links, meta = workspace(tmp_path, client)
    before = original.read_bytes()
    result = run(board, original, links)
    assert result["errors"] and result["rows"][0]["stage"] == "incomplete"
    assert client.removed == [(meta.infohash, False)] and not client.started
    assert original.read_bytes() == before


def test_link_targets_use_client_mappings_and_validation_reads_originals(tmp_path):
    board, _, original, links, meta = workspace(tmp_path)
    item = scan_item(original)
    mapping = PathMapper([PathMapping(str(original.parent), "/client/library")])
    layout = prepare_links(links, item, meta, match(item, meta.files), mapping, [original.parent])
    link = Path(layout["destination"]) / "Release.mkv"
    assert os.readlink(link) == "/client/library/Été - mon film.mkv"
    validate_links(layout)  # the mapped absolute link is intentionally dangling locally
    link.unlink()
    link.symlink_to("/somewhere-else")
    with pytest.raises(ValueError, match="removed or changed"):
        validate_links(layout)


@pytest.mark.skipif(os.name != "posix", reason="SSHFS uses POSIX link targets")
def test_sshfs_relative_link_must_match_both_mapped_paths(tmp_path):
    _, _, original, links, meta = workspace(tmp_path)
    item = scan_item(original)
    mapper = PathMapper([PathMapping(str(tmp_path), "/seedbox/Media")])
    record = prepare_links(links, item, meta, match(item, meta.files), mapper, [original.parent])
    link = Path(record["destination"]) / "Release.mkv"
    link.unlink()
    link.symlink_to(os.path.relpath(original, link.parent))
    validate_links(record)

    # The container still reaches the original, but qBittorrent would reach another folder.
    with pytest.raises(ValueError, match="removed or changed"):
        validate_links({**record, "client_destination": "/other/mount/layout"})

    other = original.with_suffix(".other")
    other.write_bytes(original.read_bytes())
    link.unlink()
    link.symlink_to(os.path.relpath(other, link.parent))
    with pytest.raises(ValueError, match="removed or changed"):
        validate_links(record)


@pytest.mark.parametrize("unsafe", ["../escape", "/absolute", "dir/../../escape", "C:\\file"])
def test_unsafe_torrent_paths_do_not_create_any_layout(tmp_path, unsafe):
    board, _, original, links, meta = workspace(tmp_path)
    from dataclasses import replace

    item = scan_item(original)
    meta = replace(meta, files={unsafe: item.size})
    with pytest.raises(ValueError, match="Unsafe"):
        prepare_links(
            links, item, meta, Match({unsafe: original.name}), PathMapper([]), [original.parent]
        )
    assert list(links.iterdir()) == []


def test_link_folder_inside_library_and_symlink_roots_are_refused(tmp_path):
    board, _, original, links, meta = workspace(tmp_path)
    item = scan_item(original)
    found = match(item, meta.files)
    with pytest.raises(ValueError, match="outside"):
        prepare_links(original.parent, item, meta, found, PathMapper([]), [original.parent])
    alias = tmp_path / "alias"
    alias.symlink_to(links, target_is_directory=True)
    with pytest.raises(ValueError, match="symbolic link"):
        prepare_links(alias, item, meta, found, PathMapper([]), [original.parent])


def test_changed_source_cannot_start_after_manual_verification(tmp_path):
    board, client, original, links, _meta = workspace(tmp_path)
    for action in ("find", "compare", "prepare", "verify"):
        result = run(board, original, links, action)
        assert not result["errors"], result
    assert result["rows"][0]["status"] == "verified" and not client.started
    original.write_bytes(b"z" * original.stat().st_size)
    result = run(board, original, links, "seed")
    assert result["errors"] and not client.started


def test_refresh_recovers_after_client_removal_without_moving_originals(tmp_path):
    board, client, original, links, meta = workspace(tmp_path)
    assert run(board, original, links)["seeded"] == 1
    destination = board.rows()[0]["destination"]
    client.remove(meta.infohash)
    refreshed = board.refresh_client()
    assert refreshed["rows"][0]["stage"] == "verify"
    assert refreshed["rows"][0]["status"] == "prepared"
    assert run(board, original, links)["seeded"] == 1
    assert board.rows()[0]["destination"] == destination


def test_resumed_zero_percent_client_check_is_restarted(tmp_path):
    board, client, original, links, meta = workspace(tmp_path)
    for action in ("find", "compare", "prepare"):
        assert not run(board, original, links, action)["errors"]
    record = board.setup.store.reseed_record(str(original))
    client.add(meta.data, record["destination"], ["torrentlinker", "torrentlinker:links"])
    client._set(meta.infohash, state="checkingDL", progress=0.0)
    record["status"] = "checking"
    board.setup.store.save_reseed_record(str(original), record)

    result = run(board, original, links, "verify")

    assert not result["errors"], result
    assert client.rechecked == [meta.infohash]
    assert client.torrent(meta.infohash).progress == 1.0


def test_foreign_torrent_is_never_adopted_removed_or_started(tmp_path):
    board, client, original, links, meta = workspace(tmp_path)
    client.add(meta.data, str(tmp_path / "foreign"), [])
    result = run(board, original, links)
    assert result["errors"] and not client.started and not client.removed
    assert client.torrent(meta.infohash).save_path == tmp_path / "foreign"


def test_complete_torrent_at_prepared_location_is_reused(tmp_path):
    board, client, original, links, meta = workspace(tmp_path)
    board.setup.settings.profile().reseed_layout = "client"
    for action in ("find", "compare", "prepare"):
        assert not run(board, original, links, action)["errors"]
    record = board.setup.store.reseed_record(str(original))
    client.add(meta.data, record["destination"], ["torrentlinker"])
    client.rename_file(meta.infohash, "Release.mkv", record["files"][0]["local"])
    client._set(meta.infohash, state="stalledUP", progress=1.0)

    result = run(board, original, links)

    assert result["seeded"] == 1, result
    torrent = client.torrent(meta.infohash)
    assert {"torrentlinker:board", "c411"} <= torrent.tags
    assert not client.removed and not client.rechecked


def test_torrent_already_seeding_a_hard_link_of_the_item_is_recognised(tmp_path):
    """Sonarr/Radarr setups: the client seeds its own name for the Library file (#13)."""
    board, client, original, links, meta = workspace(tmp_path)
    download = tmp_path / "Library" / "transmission" / "complete" / "radarr"
    download.mkdir(parents=True)
    os.link(original, download / "Release.mkv")
    client.add(meta.data, str(download), ["radarr"])
    client._set(meta.infohash, state="stalledUP", progress=1.0)

    result = run(board, original, links)

    assert result["seeded"] == 1, result["errors"]
    torrent = client.torrent(meta.infohash)
    assert torrent.save_path == download
    assert {"radarr", "torrentlinker:board"} <= torrent.tags
    assert not client.removed and not client.rechecked
    assert not any(call.startswith("location ") for call in client.calls)
    assert board.refresh_client()["errors"] == []


def test_missing_torrent_location_is_recovered_from_verified_library_file(tmp_path):
    board, client, original, links, meta = workspace(tmp_path, filename="Release.mkv")
    board.setup.settings.profile().reseed_layout = "client"
    moved = original.parent / "Moved"
    moved.mkdir()
    source = moved / original.name
    original.rename(source)
    before = source.read_bytes(), source.stat().st_ino
    indexer = board.setup.indexer()
    candidate = remembered_candidates(board.setup.store, indexer, original)[0]
    remember_candidates(board.setup.store, indexer, moved, [candidate])
    folder = board.library.entries[0].folder
    board.library.entries = [LibraryEntry(folder, scan_item(moved), ItemState.ORPHAN)]
    old = original.parent / "Old"
    client.add(meta.data, str(old), ["user-tag"])
    client._set(meta.infohash, state="missingFiles")

    result = board.run(
        [str(moved)], "all", str(links), JobStop(), lambda _: None, key=meta.infohash
    )

    assert result["seeded"] == 1, result["errors"]
    torrent = client.torrent(meta.infohash)
    assert torrent.save_path == moved and torrent.progress == 1
    assert {"user-tag", "torrentlinker:board", "c411"} <= torrent.tags
    assert (source.read_bytes(), source.stat().st_ino) == before
    assert not client.removed and not old.exists()


def test_missing_location_does_not_move_a_torrent_with_files_at_its_old_path(tmp_path):
    board, client, original, links, meta = workspace(tmp_path, filename="Release.mkv")
    board.setup.settings.profile().reseed_layout = "client"
    moved = original.parent / "Moved"
    moved.mkdir()
    original.rename(moved / original.name)
    indexer = board.setup.indexer()
    remember_candidates(
        board.setup.store,
        indexer,
        moved,
        remembered_candidates(board.setup.store, indexer, original),
    )
    folder = board.library.entries[0].folder
    board.library.entries = [LibraryEntry(folder, scan_item(moved), ItemState.ORPHAN)]
    old = original.parent / "Old"
    old.mkdir()
    old_file = old / original.name
    old_file.write_bytes(b"another file")
    client.add(meta.data, str(old), ["user-tag"])
    client._set(meta.infohash, state="missingFiles")

    result = board.run(
        [str(moved)], "all", str(links), JobStop(), lambda _: None, key=meta.infohash
    )

    assert result["errors"] and result["seeded"] == 0
    assert client.torrent(meta.infohash).save_path == old
    assert old_file.read_bytes() == b"another file"
    assert not any(call.startswith("location ") for call in client.calls)


def test_linked_torrents_cannot_download_or_delete_through_management(tmp_path):
    from torrentlinker.torrent_management import manage

    board, client, original, links, meta = workspace(tmp_path)
    assert run(board, original, links)["seeded"] == 1
    assert manage(client, [meta.infohash], "delete")[0].outcome == "failed"
    assert manage(client, [meta.infohash], "want_files", file_indexes=[0])[0].outcome == "failed"
    client._set(meta.infohash, progress=0.2)
    starts = list(client.started)
    assert manage(client, [meta.infohash], "resume")[0].outcome == "verifying"
    assert client.started == starts and original.exists()


def test_other_items_compare_while_one_item_is_verifying(tmp_path):
    """A slow disk check must not hold up another item's candidate work."""
    board, client, original, links, meta = workspace(tmp_path)
    other = original.with_name("Another movie.mkv")
    other.write_bytes(original.read_bytes())
    folder = board.library.entries[0].folder
    board.library.entries.append(LibraryEntry(folder, scan_item(other), ItemState.ORPHAN))
    candidate = Candidate(
        meta.name, other.stat().st_size, "https://c411.org/download/fixture", infohash=meta.infohash
    )
    remember_candidates(board.setup.store, board.setup.indexer(), other, [candidate])
    hashing = threading.Event()
    compared = threading.Event()
    stop = JobStop()
    observed = []

    def report(p):
        observed.append(p)
        if p["path"] == str(original) and p["phase"] == "local-hash":
            hashing.set()
            assert compared.wait(3), "Candidate work blocked behind another item's hash check"
            stop.set()
        if p["path"] == str(other) and p["phase"] == "compare":
            assert hashing.wait(3), "First item did not reach verification"
            compared.set()

    result = board.run([str(original), str(other)], "all", str(links), stop, report)
    assert hashing.is_set() and compared.is_set(), result
    assert any(len(p.get("active", {})) > 1 for p in observed)


def test_paused_item_does_not_block_others_and_can_resume(tmp_path):
    board, client, original, links, meta = workspace(tmp_path)

    second = original.with_name("Second.mkv")
    second.write_bytes(original.read_bytes())
    entry = board.library.entries[0]
    board.library.entries.append(LibraryEntry(entry.folder, scan_item(second), ItemState.ORPHAN))
    candidate = Candidate(
        meta.name,
        second.stat().st_size,
        "https://c411.org/download/fixture",
        infohash=meta.infohash,
    )
    remember_candidates(board.setup.store, board.setup.indexer(), second, [candidate])
    board.control([str(original)], paused=True)
    stop = JobStop()
    saw_pause = []

    def progress(value):
        if value.get("path") == str(second) and value.get("phase") == "item-complete":
            saw_pause.append(str(original) in value["paused_paths"])
            board.control([str(original)], paused=False)

    result = board.run([str(original), str(second)], "find", str(links), stop, progress)
    assert result["done"] == 2
    assert saw_pause and saw_pause[0]


def test_scan_during_run_admits_new_items_without_restarting_library(tmp_path):
    board, client, original, links, meta = workspace(tmp_path)
    second = original.with_name("Newly discovered.mkv")
    stop = JobStop()
    scans = []

    def progress(value):
        if value["phase"] == "find" and not second.exists():
            second.write_bytes(original.read_bytes())
            board.request_scan()
        if value.get("scan_complete"):
            scans.append(value)
            stop.set()

    result = board.run([str(original)], "all", str(links), stop, progress)
    assert scans
    assert str(second) in {row["path"] for row in scans[0]["rows"]}
    assert result["total"] == 2
    assert result["cancelled"]


def test_missing_item_does_not_abort_other_items(tmp_path):
    board, client, original, links, meta = workspace(tmp_path)
    result = board.run(
        [str(tmp_path / "gone"), str(original)], "all", str(links), JobStop(), lambda p: None
    )
    assert result["done"] == 2
    assert len(result["errors"]) == 1
    assert client.started == [meta.infohash]


def test_progress_reports_only_new_item_errors_in_a_large_run(tmp_path):
    board, _, _, links, _ = workspace(tmp_path)
    missing = [str(tmp_path / f"missing-{n}") for n in range(3)]
    reports = []
    result = board.run(missing, "all", str(links), JobStop(), reports.append)
    assert len(result["errors"]) == 3
    assert len([r for r in reports if r["phase"] == "item-complete"]) == 3
    assert all(len(r["errors"]) <= 1 for r in reports)
    assert sum(len(r["errors"]) for r in reports) == 3


def test_completed_item_can_rejoin_the_active_run(tmp_path):
    board, _, original, links, _ = workspace(tmp_path)
    reports = []

    def progress(value):
        if value["phase"] == "item-complete":
            reports.append(value)
            if len(reports) == 1:
                board.enqueue([str(original)])

    result = board.run([str(original)], "find", str(links), JobStop(), progress)
    assert len(reports) == 2
    assert result["done"] == result["total"] == 1


def test_failed_scan_reports_error_and_other_item_still_seeds(tmp_path):
    board, client, original, links, meta = workspace(tmp_path)
    requested = []
    errors = []

    def progress(value):
        if value["phase"] == "find" and not requested:
            requested.append(True)
            (original.parent / "unsafe-link").symlink_to(original)
            board.request_scan()
        errors.extend(value.get("errors", []))

    result = board.run([str(original)], "all", str(links), JobStop(), progress)
    assert result["errors"] and errors
    assert "symbolic links" in result["errors"][0]["message"]
    assert client.started == [meta.infohash]


def test_selected_folder_scan_preserves_other_registered_folders_only(tmp_path):
    board, _, original, _, _ = workspace(tmp_path)
    extra = tmp_path / "Other"
    extra.mkdir()
    file = extra / "Book.epub"
    file.write_bytes(b"book")
    folder = LibraryFolder(extra, 1, ContentKind.EBOOK)
    board.setup.settings.library_folders.append(folder)
    board.library.entries.append(LibraryEntry(folder, scan_item(file), ItemState.ORPHAN))
    board.library.scan(JobStop(), lambda p: None, [str(original.parent)])
    assert file in {e.item.path for e in board.library.entries}
    board.setup.settings.library_folders.remove(folder)
    board.library.scan(JobStop(), lambda p: None)
    assert file not in {e.item.path for e in board.library.entries}


def test_default_client_layout_needs_no_link_folder_and_waits_for_explicit_seed(tmp_path):
    from torrentlinker.reseed import check_verifications

    board, client, original, links, meta = workspace(tmp_path)
    board.setup.settings.profile().reseed_layout = "auto"
    before = original.read_bytes(), original.stat().st_ino
    for action in ["find", "compare", "prepare", "verify"]:
        result = run(board, original, "", action=action)
        assert not result["errors"], result
    record = board.setup.store.reseed_records()[str(original)]
    assert record["layout"] == "client"
    assert record["destination"] == str(original.parent)
    assert not list(links.iterdir())
    assert client.torrent(meta.infohash).files == {original.name: original.stat().st_size}
    assert not client.started
    assert check_verifications(board.library.client(), board.setup.store) == []
    assert not client.started
    assert not run(board, original, "", action="seed")["errors"]
    assert client.started == [meta.infohash]
    assert (original.read_bytes(), original.stat().st_ino) == before


@pytest.mark.parametrize("layout", ["auto", "links"])
def test_local_items_and_board_follow_the_same_client_layout(tmp_path, layout):
    from torrentlinker.reseed import check_verifications

    board, client, original, links, meta = workspace(tmp_path)
    profile = board.setup.settings.profile()
    profile.reseed_layout = layout
    profile.reseed_link_root = str(links)
    before = original.read_bytes(), original.stat().st_ino
    result = board.library.reseed(str(original), meta.infohash, JobStop())
    assert result["status"] == "verifying"
    for _ in range(5):
        client.torrent(meta.infohash)
    check_verifications(board.library.client(), board.setup.store)
    torrent = client.torrent(meta.infohash)
    assert client.started == [meta.infohash]
    if layout == "links":
        assert torrent.files == meta.files
        assert (torrent.save_path / "Release.mkv").is_symlink()
        assert board.setup.store.reseed_link_layout(meta.infohash)["status"] == "seeding"
    else:
        assert torrent.files == {original.name: original.stat().st_size}
        assert not list(links.iterdir())
    assert (original.read_bytes(), original.stat().st_ino) == before


@pytest.mark.parametrize("kind", ["utorrent", "bittorrent", "rtorrent"])
def test_disk_rename_clients_always_use_links_in_both_flows(tmp_path, kind):
    from torrentlinker.domain import TorrentClient

    client = CheckingClient()
    client.requires_disk_renames = True
    board, client, original, links, meta = workspace(tmp_path, client)
    board.setup.settings.client = TorrentClient(kind)
    board.setup.settings.capture_client()
    profile = board.setup.settings.profile()
    profile.reseed_layout = "client"  # Even an old or hand-edited preference cannot move originals.
    profile.reseed_link_root = str(links)
    before = original.read_bytes(), original.stat().st_ino
    result = run(board, original, links)
    assert not result["errors"], result
    assert result["rows"][0]["layout"] == "links"
    client.remove(meta.infohash)
    result = board.library.reseed(str(original), meta.infohash, JobStop())
    assert result["status"] == "verifying"
    assert "torrentlinker:links" in client.torrent(meta.infohash).tags
    assert not any("rename" in call for call in client.calls)
    assert (original.read_bytes(), original.stat().st_ino) == before


def test_prepared_legacy_links_survive_changing_the_default(tmp_path):
    board, client, original, links, _ = workspace(tmp_path)
    for action in ["find", "compare", "prepare"]:
        assert not run(board, original, links, action=action)["errors"]
    record = board.setup.store.reseed_records()[str(original)]
    record.pop("layout")  # Existing installations wrote link manifests without a mode.
    board.setup.store.save_reseed_record(str(original), record)
    board.setup.settings.profile().reseed_layout = "auto"
    result = run(ReseedWorkspace(board.library), original, "")
    assert not result["errors"], result
    assert (Path(record["destination"]) / "Release.mkv").is_symlink()
    assert not any("rename" in call for call in client.calls)


def test_client_layout_refuses_an_occupied_original_torrent_name(tmp_path):
    board, client, original, _, _ = workspace(tmp_path)
    board.setup.settings.profile().reseed_layout = "auto"
    collision = original.parent / "Release.mkv"
    collision.write_bytes(b"unrelated user file")
    before = original.read_bytes(), original.stat().st_ino, collision.read_bytes()
    result = run(board, original, "")
    assert result["errors"]
    assert "move an existing local path" in result["errors"][0]["message"]
    assert not client.by_hash
    assert (original.read_bytes(), original.stat().st_ino, collision.read_bytes()) == before


def test_local_link_verification_refuses_changed_source_identity(tmp_path):
    from torrentlinker.reseed import check_verifications

    board, client, original, links, meta = workspace(tmp_path)
    board.setup.settings.profile().reseed_link_root = str(links)
    board.library.reseed(str(original), meta.infohash, JobStop())
    for _ in range(5):
        client.torrent(meta.infohash)
    original.write_bytes(b"x" * original.stat().st_size)
    outcomes = check_verifications(board.library.client(), board.setup.store)
    assert len(outcomes) == 1 and not outcomes[0].verified
    assert not client.started
    assert client.torrent(meta.infohash) is None
    assert original.exists()


def test_local_links_respect_web_mounted_roots(tmp_path):
    board, client, original, _, meta = workspace(tmp_path)
    outside = tmp_path / "not-mounted"
    outside.mkdir()
    board.setup.settings.profile().reseed_link_root = str(outside)
    with pytest.raises(ValueError, match="mounted|allowed|outside"):
        board.library.reseed(str(original), meta.infohash, JobStop())
    assert not list(outside.iterdir())
    assert not client.by_hash


def test_refresh_detects_changed_client_file_layout(tmp_path):
    board, client, original, links, meta = workspace(tmp_path)
    board.setup.settings.profile().reseed_layout = "auto"
    assert run(board, original, "")["seeded"] == 1
    client.by_hash[meta.infohash].files.clear()
    client.by_hash[meta.infohash].files["other.mkv"] = original.stat().st_size
    row = board.refresh_client()["rows"][0]
    assert row["status"] == "prepared"
    assert "file layout changed" in row["error"]


def test_prepared_client_layout_accepts_only_proven_unicode_aliases(tmp_path, monkeypatch):
    import unicodedata

    from torrentlinker.reseed_layout import validate_client_files
    from torrentlinker.reseed_links import source_identity

    source = tmp_path / "Héros.mkv"
    source.write_bytes(b"original")
    alias = unicodedata.normalize("NFD", source.name)
    record = {
        "layout": "client",
        "destination": str(tmp_path),
        "files": [{"local": alias, "name": source.name, "identity": source_identity(source)}],
    }
    with pytest.raises(ValueError, match="file layout changed"):
        validate_client_files(record, {source.name: 8})
    original_stat, original_lstat = Path.stat, Path.lstat

    def lookup(path):
        return path.with_name(unicodedata.normalize("NFC", path.name))

    monkeypatch.setattr(Path, "stat", lambda path, **kw: original_stat(lookup(path), **kw))
    monkeypatch.setattr(Path, "lstat", lambda path: original_lstat(lookup(path)))
    validate_client_files(record, {source.name: 8})
    with pytest.raises(ValueError, match="file layout changed"):
        validate_client_files(record, {source.name: 9})


def test_multiple_local_link_matches_preserve_each_other_and_board_progress(tmp_path):
    from torrentlinker.reseed import check_verifications, start_reseed

    board, client, original, links, meta = workspace(tmp_path)
    profile = board.setup.settings.profile()
    profile.reseed_link_root = str(links)
    for action in ("find", "compare", "prepare"):
        assert not run(board, original, links, action)["errors"]
    saved_board = board.setup.store.reseed_record(str(original))
    second = tmp_path / "Another-release.mkv"
    second.write_bytes(original.read_bytes())
    alternate = read_torrent(make_torrent(second))
    second.unlink()
    mapped = board.library.client()
    item = scan_item(original)
    for candidate in (meta, alternate):
        found = match(item, candidate.files)
        assert found is not None
        start_reseed(mapped, board.setup.store, item, candidate, found, candidate.infohash)
    for candidate in (meta, alternate):
        client.finish_check(candidate.infohash, 1.0)
    outcomes = check_verifications(mapped, board.setup.store)
    assert len(outcomes) == 2 and all(result.started for result in outcomes)
    assert set(client.started) == {meta.infohash, alternate.infohash}
    assert board.setup.store.reseed_record(str(original)) == saved_board
    for candidate in (meta, alternate):
        assert board.setup.store.reseed_link_layout(candidate.infohash)["status"] == "seeding"
        assert not board.setup.store.for_client("other").reseed_link_layout(candidate.infohash)
