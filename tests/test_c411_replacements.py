"""c411 removed and superseded torrents, read from notifications (#299, #322).

c411 and the browser companion are stubbed: nothing here reaches a real c411, tracker or client."""

import os
from datetime import UTC
from pathlib import Path

import pytest

from tests.fake_qbit import FakeQbit
from tests.test_torrent_audit import Indexer, finish
from torrentlinker import c411_replacements as cr
from torrentlinker.companion_downloads import READ_ROUTES, SessionFetchError
from torrentlinker.domain import ItemState, LibraryFolder, LocalItem, Torrent
from torrentlinker.library import LibraryEntry, build_library
from torrentlinker.store import Store
from torrentlinker.torrent_audit import TorrentAudit
from torrentlinker.torrents_workspace import TorrentWorkspace

pytest_plugins = ["tests.test_enqueue_destinations"]

NOW = 1_800_000_000.0  # 15 January 2027
DAY = 86400


def iso(seconds):
    from datetime import datetime

    return datetime.fromtimestamp(seconds, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def h(letter):
    return letter * 40


def deleted(identifier, infohash, **data):
    """A `torrent_deleted` notification with only the fields given beyond the required ones."""
    return {
        "id": identifier,
        "type": "torrent_deleted",
        "createdAt": iso(NOW - DAY),
        "data": {"torrentId": 7, "infoHash": infohash, "torrentName": "Name", **data},
    }


def superseded(identifier, old, new, **data):
    return {
        "id": identifier,
        "type": "slot_seeder_superseded",
        "data": {
            "type": "seeder_superseded",
            "audience": "seeder",
            "supersededTorrent": {"name": "Old name", "infoHash": old},
            "alternativeTorrent": {"name": "New name", "infoHash": new},
            **data,
        },
    }


FULL_DELETED = deleted(
    101,
    h("a"),
    torrentName="Dune.Part.Two.2024.2160p.VFF.WEB-DL.x265-LIB",
    deletedAt=iso(NOW - 3600),
    reasonCode="uploader_request",
    publicNote="Subtitles are out of sync",
    replacement={
        "infoHash": h("b"),
        "name": "Dune.Part.Two.2024.2160p.MULTI.WEB-DL.x265-LIB",
    },
    freeDownloadUntil=iso(NOW + 2 * DAY),
)
FULL_SUPERSEDED = superseded(
    "s-202",
    h("c"),
    h("d"),
    cause="validated",
    reason="Remplacement : meilleure langue",
    slotId="slot-9",
    reasonCode="better_release",
    deletedAt=iso(NOW - 60),
    freeDownloadUntil=iso(NOW + 5 * DAY),
)


# Parsing ---------------------------------------------------------------------------------------


def test_a_deleted_notification_with_every_optional_field_keeps_them_all():
    kept = cr.parse(FULL_DELETED)
    assert kept is not None
    assert (kept["id"], kept["type"], kept["infohash"]) == ("101", "torrent_deleted", h("a"))
    assert kept["name"].startswith("Dune.Part.Two")
    assert kept["torrent_id"] == 7
    assert kept["deleted_at"] == NOW - 3600
    assert (kept["reason_code"], kept["note"]) == ("uploader_request", "Subtitles are out of sync")
    assert kept["replacement"] == {
        "infohash": h("b"),
        "name": "Dune.Part.Two.2024.2160p.MULTI.WEB-DL.x265-LIB",
    }
    assert kept["free_until"] == NOW + 2 * DAY


def test_a_deleted_notification_with_only_the_required_fields_has_none_of_the_rest():
    kept = cr.parse({"id": 5, "type": "torrent_deleted", "data": {"infoHash": h("a").upper()}})
    assert kept is not None
    assert kept["infohash"] == h("a")  # normalised
    assert kept["name"] == "" and kept["torrent_id"] is None
    assert kept["deleted_at"] is None and kept["free_until"] is None
    assert kept["replacement"] is None and kept["note"] == "" and kept["reason_code"] == ""


def test_a_superseded_notification_with_every_optional_field_keeps_them_all():
    kept = cr.parse(FULL_SUPERSEDED)
    assert kept is not None
    assert (kept["id"], kept["type"], kept["infohash"]) == (
        "s-202",
        "slot_seeder_superseded",
        h("c"),
    )
    assert kept["name"] == "Old name"
    assert kept["replacement"] == {"infohash": h("d"), "name": "New name"}
    assert (kept["audience"], kept["cause"], kept["slot_id"]) == ("seeder", "validated", "slot-9")
    assert kept["reason"] == "Remplacement : meilleure langue"
    assert kept["reason_code"] == "better_release"
    assert kept["deleted_at"] == NOW - 60 and kept["free_until"] == NOW + 5 * DAY


def test_a_superseded_notification_without_its_optional_fields_or_alternative():
    minimal = {
        "id": 9,
        "type": "slot_seeder_superseded",
        "data": {"audience": "elsewhere", "supersededTorrent": {"infoHash": h("c")}},
    }
    kept = cr.parse(minimal)
    assert kept is not None
    assert kept["replacement"] is None and kept["audience"] == ""
    assert kept["free_until"] is None and kept["deleted_at"] is None and kept["reason"] == ""


@pytest.mark.parametrize(
    "row",
    [
        None,
        "text",
        {"id": 1, "type": "message", "data": {"infoHash": h("a")}},  # another type
        {"id": 1, "type": "torrent_deleted", "data": {"infoHash": "short"}},
        {"id": 1, "type": "torrent_deleted", "data": {"infoHash": "g" * 40}},
        {"id": 1, "type": "torrent_deleted", "data": "x"},
        {"type": "torrent_deleted", "data": {"infoHash": h("a")}},  # no id
        {"id": 1, "type": "slot_seeder_superseded", "data": {"alternativeTorrent": {}}},
    ],
)
def test_what_is_not_one_of_the_two_notifications_is_dropped(row):
    assert cr.parse(row) is None


def test_a_malformed_replacement_or_date_is_absent_not_an_error():
    kept = cr.parse(
        deleted(
            1,
            h("a"),
            replacement={"infoHash": "nope", "name": "x"},
            freeDownloadUntil="soon",
            deletedAt=12,
        )
    )
    assert kept is not None
    assert kept["replacement"] is None and kept["free_until"] is None
    assert kept["deleted_at"] is None


# Reading -----------------------------------------------------------------------------------------


class Session:
    """The browser companion as ProfileWorkspace presents it: pages are scripted per offset."""

    def __init__(self, pages=None, paired=True, account="42"):
        self.pages = pages if pages is not None else [[]]
        self.paired = paired
        self.account = account
        self.reads: list[str] = []
        self.fail: Exception | None = None

    def community_account(self):
        return self.account

    def read_json(self, path):
        self.reads.append(path)
        if self.fail:
            raise self.fail
        offset = int(path.split("offset=")[1].split("&")[0])
        index = offset // cr.PER_PAGE
        page = self.pages[index]
        return {
            "data": page,
            "meta": {
                "offset": offset,
                "perPage": cr.PER_PAGE,
                "hasMore": index + 1 < len(self.pages),
                "unreadCount": 3,
            },
        }


def test_only_the_two_types_are_asked_for_through_a_fixed_route():
    session = Session([[FULL_DELETED]])
    cr.read_new(session, set())
    assert session.reads == [
        "/api/notifications?offset=0&perPage=50&types=torrent_deleted,slot_seeder_superseded"
    ]
    assert all(any(r.fullmatch(p) for r in READ_ROUTES) for p in session.reads)


def test_every_page_is_read_newest_first_until_there_are_no_more():
    pages = [[deleted(300 - n, f"{n:040x}") for n in range(50)], [FULL_SUPERSEDED]]
    session = Session(pages)
    found = cr.read_new(session, set())
    assert len(found) == 51 and found[0]["id"] == "300" and found[-1]["id"] == "s-202"
    assert [p.split("&")[0] for p in session.reads] == [
        "/api/notifications?offset=0",
        "/api/notifications?offset=50",
    ]


def test_the_whole_stream_is_read_and_only_unheld_notifications_are_kept():
    pages = [
        [deleted(12, h("1")), deleted(11, h("2")), deleted(10, h("3")), deleted(9, h("4"))],
        [deleted(8, h("5"))],
    ]
    session = Session(pages)
    found = cr.read_new(session, {"12", "10", "9"})
    assert [r["id"] for r in found] == ["11", "8"]  # one an earlier read missed is still found
    assert len(session.reads) == 2


def test_notifications_of_a_wrong_shape_stop_the_read_and_keep_nothing():
    for broken in ({"data": "no", "meta": {}}, {"data": [], "meta": None}, {}):
        session = Session()
        session.read_json = lambda path, b=broken: b  # type: ignore[method-assign]
        with pytest.raises(SessionFetchError, match="Nothing kept"):
            cr.read_new(session, set())
    session = Session([[deleted(1, h("a")), {"type": "torrent_deleted"}]])
    with pytest.raises(SessionFetchError, match="Nothing kept"):
        cr.read_new(session, set())


def test_a_failed_page_returns_nothing_partial():
    pages = [[deleted(n, f"{n:040x}") for n in range(50)], []]
    session = Session(pages)
    original = session.read_json
    calls = []

    def flaky(path):
        calls.append(path)
        if len(calls) == 2:
            raise SessionFetchError("The browser did not answer in time.")
        return original(path)

    session.read_json = flaky  # type: ignore[method-assign]
    with pytest.raises(SessionFetchError):
        cr.read_new(session, set())


def test_reading_is_incremental_and_keeps_the_account_and_the_read_time(tmp_path):
    store = Store(tmp_path / "state.db")
    clock = [NOW]
    session = Session([[FULL_DELETED, deleted(100, h("e"))]])
    reader = cr.Replacements(store, session, lambda: clock[0])
    assert reader.read() == {"new": 2, "read_at": NOW}
    assert {r["id"] for r in store.c411_notifications("42")} == {"101", "100"}
    assert store.c411_notifications_read("42") == ("42", NOW)
    assert store.c411_notifications("other") == []
    clock[0] = NOW + 600
    session.pages = [[deleted(102, h("f")), FULL_DELETED, deleted(100, h("e"))]]
    assert reader.read()["new"] == 1  # stopped at 101
    assert store.c411_notifications_read("42") == ("42", NOW + 600)
    stored = {r["id"]: r for r in store.c411_notifications("42")}
    assert stored["101"]["read_at"] == NOW and stored["102"]["read_at"] == NOW + 600


def test_a_read_needs_the_companion_and_a_failed_one_keeps_what_was_held(tmp_path):
    store = Store(tmp_path / "state.db")
    reader = cr.Replacements(store, Session(paired=False), lambda: NOW)
    with pytest.raises(ValueError, match="companion"):
        reader.read()
    session = Session([[FULL_DELETED]])
    reader = cr.Replacements(store, session, lambda: NOW)
    reader.read()
    session.fail = SessionFetchError("c411 requested a wait.")
    with pytest.raises(ValueError, match="wait"):
        reader.read()
    assert [r["id"] for r in store.c411_notifications("42")] == ["101"]


# Matching and order ------------------------------------------------------------------------------


def records(*rows):
    return [r for r in (cr.parse(x) for x in rows) if r]


def holding(client_id, name, torrents, library=None):
    return cr.Holding(client_id, name, torrents, library or {})


def test_each_notification_is_matched_with_the_torrents_of_every_client():
    held = records(FULL_DELETED, FULL_SUPERSEDED, deleted(103, h("9")))
    salon = holding("salon", "Salon", {h("a"): "Dune.Part.Two.2024.2160p.VFF.WEB-DL.x265-LIB"})
    bureau = holding(
        "bureau", "Bureau", {h("a"): "Dune.Part.Two.2024.2160p.VFF.WEB-DL.x265-LIB", h("c"): "Old"}
    )
    items, unmatched = cr.view(held, [salon, bureau], "all", NOW)
    assert sorted((i["client_id"], i["infohash"]) for i in items) == [
        ("bureau", h("a")),
        ("bureau", h("c")),
        ("salon", h("a")),
    ]
    assert unmatched == 1  # h("9") is held by nobody: kept, not work


def test_the_selected_client_filters_the_list_but_not_the_unmatched_count():
    held = records(FULL_DELETED, deleted(103, h("9")))
    salon = holding("salon", "Salon", {h("a"): "x"})
    bureau = holding("bureau", "Bureau", {h("a"): "x"})
    items, unmatched = cr.view(held, [salon, bureau], "bureau", NOW)
    assert [i["client_id"] for i in items] == ["bureau"] and unmatched == 1
    assert cr.view(held, [salon, bureau], "missing", NOW)[0] == []


def test_a_row_says_what_removed_and_what_replaces_it():
    held = records(FULL_DELETED, FULL_SUPERSEDED)
    clients = [holding("salon", "Salon", {h("a"): "x", h("c"): "y"})]
    items, _ = cr.view(held, clients, "salon", NOW)
    by_hash = {i["infohash"]: i for i in items}
    removed, swapped = by_hash[h("a")], by_hash[h("c")]
    assert (removed["kind"], swapped["kind"]) == ("removed", "superseded")
    assert (removed["title"], removed["part"], removed["year"]) == ("Dune", 2, 2024)
    assert removed["quality"] == "2160p · VFF · WEB-DL"
    assert removed["replacement"]["quality"] == "2160p · MULTI · WEB-DL"
    assert (removed["reason_code"], removed["note"]) == (
        "uploader_request",
        "Subtitles are out of sync",
    )
    assert swapped["reason"] == "Remplacement : meilleure langue"
    assert removed["state"] == "open" and removed["key"] == "101:salon"


def test_a_torrent_notified_twice_is_one_row_with_the_notification_that_names_a_replacement():
    plain = deleted(110, h("a"), deletedAt=iso(NOW))  # newer, no replacement
    items, _ = cr.view(
        records(plain, FULL_DELETED), [holding("salon", "Salon", {h("a"): "x"})], "all", NOW
    )
    assert len(items) == 1 and items[0]["replacement"] is not None


def test_rows_are_ordered_by_deadline_then_passed_deadlines_then_none():
    rows = [
        deleted(1, h("1"), freeDownloadUntil=iso(NOW + 5 * DAY)),
        deleted(2, h("2")),  # no deadline
        deleted(3, h("3"), freeDownloadUntil=iso(NOW - 3 * DAY)),  # passed
        deleted(4, h("4"), freeDownloadUntil=iso(NOW + 2 * DAY)),
        deleted(5, h("5"), freeDownloadUntil=iso(NOW - 1 * DAY)),  # passed, more recent
        deleted(6, h("6"), deletedAt=iso(NOW - 10)),  # no deadline, removed last
    ]
    clients = [holding("salon", "Salon", {h(str(n)): f"n{n}" for n in range(1, 7)})]
    items, _ = cr.view(records(*rows), clients, "all", NOW)
    assert [i["id"] for i in items] == ["4", "1", "3", "5", "6", "2"]
    assert [i["passed"] for i in items] == [False, False, True, True, False, False]


def test_a_hardlinked_library_item_is_matched_through_the_usual_seeded_reconciliation(tmp_path):
    downloads, films = tmp_path / "complete", tmp_path / "Films"
    downloads.mkdir()
    films.mkdir()
    source = downloads / "Scene.Release.mkv"
    source.write_bytes(b"film")
    os.link(source, films / "My Film.mkv")
    (films / "Independent.mkv").write_bytes(b"film")  # a copy: not the torrent's
    torrent = Torrent(h("a"), source.name, downloads, {source.name: 4})
    entries = build_library([LibraryFolder(films)], [torrent])
    covered = cr.library_by_hash(entries)
    assert list(covered) == [h("a")]
    (item,) = covered[h("a")]
    assert item["name"] == "My Film.mkv" and item["hardlinked"] is True
    held = records(deleted(1, h("a")))
    rows, _ = cr.view(held, [holding("salon", "Salon", {h("a"): "x"}, covered)], "all", NOW)
    assert rows[0]["library"] is True and rows[0]["library_items"] == [item]
    plain, _ = cr.view(held, [holding("salon", "Salon", {h("a"): "x"})], "all", NOW)
    assert plain[0]["library"] is False


def test_a_library_item_at_the_torrents_own_path_is_matched_too():
    item = LocalItem(Path("/media/Film"), {"Film.mkv": 4})
    entry = LibraryEntry(
        LibraryFolder(Path("/media")), item, ItemState.SEEDED, frozenset({h("a")}), False
    )
    assert cr.library_by_hash([entry])[h("a")][0]["hardlinked"] is False


# Through the workspace ----------------


def workspace(operations, notifications=None, **session):
    operations.setup.settings.indexer.url = "https://c411.org"
    operations.setup._client = FakeQbit(
        by_hash={
            h("a"): Torrent(h("a"), "Dune.Part.Two.2024.2160p.VFF.WEB-DL.x265-LIB", Path("/data")),
            h("c"): Torrent(h("c"), "Old name", Path("/data")),
            h("z"): Torrent(h("z"), "Untouched", Path("/data")),
        }
    )
    service = TorrentWorkspace(operations.setup, lambda _: operations)
    service.session = Session(
        [notifications if notifications is not None else [FULL_DELETED, FULL_SUPERSEDED]],
        **session,
    )
    return service


def test_refresh_reads_the_notifications_and_the_list_follows_the_clients(operations):
    service = workspace(operations)
    before = service.request("replacements", {"client_id": "all"})
    assert before["items"] == [] and before["read_at"] == 0 and before["companion"] is True
    assert service.session.reads == []  # opening the list never calls c411
    state = service.request("replacement-refresh", {"client_id": "all"})
    assert [i["infohash"] for i in state["items"]] == [h("a"), h("c")]  # 2 days, then 5
    assert state["count"] == 2 and state["unmatched"] == 0 and state["read_at"] > 0
    again = service.request("replacements", {"client_id": "all"})
    assert again["items"] == state["items"]
    assert len(service.session.reads) == 1


def test_a_client_that_holds_nothing_notified_shows_nothing(operations):
    service = workspace(operations, [deleted(1, h("9"))])
    state = service.request("replacement-refresh", {})
    assert state["items"] == [] and state["count"] == 0 and state["unmatched"] == 1


def test_without_a_paired_companion_the_list_says_so_and_a_refresh_is_refused(operations):
    service = workspace(operations, paired=False)
    state = service.request("replacements", {})
    assert state["companion"] is False and state["items"] == []
    with pytest.raises(ValueError, match="companion"):
        service.request("replacement-refresh", {})


def test_the_library_scan_of_the_host_marks_the_items_it_also_holds(operations):
    service = workspace(operations)
    item = LocalItem(Path("/media/Dune"), {"Dune.mkv": 4})
    entry = LibraryEntry(
        LibraryFolder(Path("/media")), item, ItemState.SEEDED, frozenset({h("a")}), True
    )
    service.library_entries = lambda client_id: [entry]
    state = service.request("replacement-refresh", {})
    flags = {i["infohash"]: i["library"] for i in state["items"]}
    assert flags == {h("a"): True, h("c"): False}


def test_nothing_but_reads_ever_reaches_the_companion(operations):
    service = workspace(operations)
    service.request("replacement-refresh", {})
    assert all(p.startswith("/api/notifications?") for p in service.session.reads)
    assert not hasattr(service.session, "patch")


# The #121 audit ----------------


def test_a_notified_deletion_confirms_the_audit_without_a_lookup(tmp_path):
    store = Store(tmp_path / "state.db")
    reader = cr.Replacements(store, Session([[FULL_DELETED, FULL_SUPERSEDED]]), lambda: NOW)
    reader.read()
    assert cr.notified_deleted(store) == {h("a"), h("c")}
    gone, ordinary = (
        Torrent(h("a"), "Gone", Path("/data"), tracker="https://tk.c411.tw/key/announce"),
        Torrent(h("e"), "Fine", Path("/data"), tracker="https://tk.c411.tw/key/announce"),
    )
    indexer = Indexer({h("e"): [200]})
    service = TorrentAudit(
        tmp_path / "audits",
        lambda _: ("Client", [gone, ordinary]),
        lambda: indexer,
        notified=lambda: cr.notified_deleted(store),
    )
    report = finish(service, service.start(["a"])["id"])
    rows = {r["hash"]: r for r in report["rows"]}
    assert (rows[h("a")]["classification"], rows[h("a")]["reason"]) == ("deleted", "notified")
    assert rows[h("e")]["classification"] == "present"
    assert [key for key, _ in indexer.calls] == [h("e")]  # the notified one was never looked up
    assert report["counts"]["deleted"] == 1 and report["checked_hashes"] == 2


def test_a_supersession_without_a_deletion_date_does_not_confirm_a_deletion(tmp_path):
    store = Store(tmp_path / "state.db")
    undated = superseded("s-1", h("c"), h("d"), freeDownloadUntil=iso(NOW + DAY))
    cr.Replacements(store, Session([[undated]]), lambda: NOW).read()
    assert cr.notified_deleted(store) == set()


def test_an_audit_whose_notifications_cannot_be_read_falls_back_to_the_lookup(tmp_path):
    item = Torrent(h("a"), "Gone", Path("/data"), tracker="https://tk.c411.tw/key/announce")
    indexer = Indexer({h("a"): [200]})

    def broken():
        raise RuntimeError("no database")

    service = TorrentAudit(tmp_path, lambda _: ("Client", [item]), lambda: indexer, notified=broken)
    report = finish(service, service.start(["a"])["id"])
    assert report["rows"][0]["classification"] == "present"


def test_the_workspace_audit_uses_the_stored_notifications(operations):
    service = workspace(operations)
    service.request("replacement-refresh", {})
    assert service.audit.notified() == {h("a"), h("c")}


# The desktop host --------------------------------------------------------------------------------


def test_the_desktop_host_serves_every_script_of_the_torrents_view():
    import re

    from torrentlinker.gui import community_view

    root = Path(community_view.__file__).parents[1] / "web/static/torrents"
    scripts = re.findall(r'<script defer src="([^"/]+\.js)"', (root / "view.html").read_text())
    allowed = Path(community_view.__file__).read_text()
    assert "replacements.js" in scripts
    assert [name for name in scripts if f'"{name}"' not in allowed] == []


def test_the_desktop_workspace_reads_through_the_window_s_companion_and_library(operations):
    from types import SimpleNamespace

    from torrentlinker.gui.torrents_view import TorrentsTab

    service = TorrentWorkspace(operations.setup, lambda _: operations)
    entry = SimpleNamespace(marker="entry")
    owner = SimpleNamespace(
        assistant_service=lambda: SimpleNamespace(
            agent=SimpleNamespace(torrents_workspace=service)
        ),
        account_workspace="its companion",
        library_model=SimpleNamespace(entries=[entry]),
        settings=SimpleNamespace(active_client_id="default"),
    )
    tab = SimpleNamespace(owner=owner)
    assert TorrentsTab.workspace(tab) is service  # type: ignore[arg-type]
    assert service.session == "its companion"
    assert service.library_entries is not None
    assert service.library_entries("default") == [entry]
    assert service.library_entries("elsewhere") is None  # matched again by the workspace


def test_the_desktop_marks_library_items_a_client_that_is_not_active_holds(operations, tmp_path):
    """The window scans its Library against the active client only; a notified torrent held by
    another client still finds the Library file it is hardlinked to."""
    from types import SimpleNamespace

    downloads, films = tmp_path / "second" / "downloads", tmp_path / "second" / "films"
    downloads.mkdir(parents=True)
    films.mkdir()
    source = downloads / "My.Film.2020.mkv"
    source.write_bytes(b"film")
    os.link(source, films / "My Film.mkv")
    scanned = build_library([LibraryFolder(films)], [])  # the active client holds nothing
    held = Torrent(h("a"), source.name, downloads, {source.name: 4})
    other = FakeQbit(by_hash={h("a"): held, h("z"): Torrent(h("z"), "Untouched", downloads)})
    profiles = [
        SimpleNamespace(id="default", name="Salon", enabled=True),
        SimpleNamespace(id="second", name="Bureau", enabled=True),
    ]
    clients = {"default": FakeQbit(), "second": other}
    read: list[str] = []
    other.torrent = lambda hash, with_files=True: read.append(hash) or held  # type: ignore[method-assign]

    def target(client_id):
        client = clients[client_id]
        return SimpleNamespace(
            observed=client.torrents(with_files=False),
            setup=SimpleNamespace(client=lambda: client),
            library=SimpleNamespace(entries=[], client=lambda: client),
        )

    settings = SimpleNamespace(
        client_profiles=profiles,
        active_client_id="default",
        profile=lambda i: next(p for p in profiles if p.id == i),
    )
    service = TorrentWorkspace(operations.setup, target)
    service.setup = SimpleNamespace(settings=settings)  # two clients, the second not active
    service.library_entries = lambda client_id: scanned if client_id == "default" else None
    store = Store(tmp_path / "state.db")
    cr.Replacements(store, Session([[deleted(1, h("a"))]]), lambda: NOW).read()
    service.replacements = lambda: cr.Replacements(store, Session([]), lambda: NOW)
    holdings = {x.client_id: x for x in service.replacement_holdings()}
    assert holdings["default"].library == {}
    (item,) = holdings["second"].library[h("a")]
    assert item["name"] == "My Film.mkv" and item["hardlinked"] is True
    assert read == [h("a")]  # only the notified torrent's files are read


def test_replaying_a_batch_does_not_duplicate_the_card_or_reset_its_local_seen_state(tmp_path):
    path = tmp_path / "catalogue.sqlite"
    first = Store(path)
    second = Store(path)
    record = cr.parse(FULL_SUPERSEDED)
    assert record is not None
    try:
        first.save_c411_notifications("42", NOW, [record, record])
        first.see_c411_notice_batches("42")
        second.save_c411_notifications("42", NOW + 60, [record])
        result = second.c411_notice_inbox("42")
        assert result["unread"] == 0
        assert [(n["created"], n["removed"], n["superseded"]) for n in result["notices"]] == [
            (NOW, 0, 1)
        ]
        assert second.c411_notifications("42")[0]["read_at"] == NOW
    finally:
        first._db.close()
        second._db.close()


def test_a_deletion_notice_drops_the_torrent_from_the_catalogue_at_once(tmp_path):
    """#54: a torrent c411 says it deleted leaves the Catalogue as soon as the notice is read,
    and a refresh never brings it back. A superseded torrent may still be listed: it stays."""
    from torrentlinker.store import CatalogueRow

    store = Store(tmp_path / "state.db")
    rows = [CatalogueRow(h(c), c, 1, 1, 2010, "u", "d", 5.0, root=1) for c in "dsk"]
    store.save_catalogue(rows)
    session = Session([[deleted(100, h("d")), superseded(101, h("s"), h("n"))]])

    cr.Replacements(store, session, lambda: NOW).read()

    assert {r.infohash[0] for r in store.catalogue()} == {"s", "k"}
    store.save_catalogue(rows[:1])
    assert "d" not in {r.infohash[0] for r in store.catalogue()}
