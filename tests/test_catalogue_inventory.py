"""c411's inventory: the whole list of a category, read by id, off unless asked for."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from tests.test_catalogue_sync import native_indexer
from torrentlinker.catalogue_sync import (
    INVENTORY_FEED,
    LISTED_ROOTS,
    ROOT_FEED,
    fetch_root,
    keep_whole_list,
    prune_above_site,
    read_inventory,
    read_whole_list,
    whole_list_due,
)
from torrentlinker.store import CatalogueRow, Store


def torrent(number: int, root: int = 2) -> dict:
    return {
        "id": number,
        "infoHash": f"{number:040x}",
        "title": f"Book.{number}-GROUP",
        "name": f"file {number}.epub",
        "size": 1000 + number,
        "seeders": 3,
        "leechers": 1,
        "category": {"id": root},
        "subcategory": {"id": 14},
        "createdAt": "2026-01-13T00:59:02.000Z",
        "status": "approved",
    }


class Site:
    """A c411 of one category; `page` torrents per page of the inventory."""

    def __init__(self, numbers: list[int], *, count: int | None = None, page: int = 2):
        self.torrents = [torrent(n) for n in numbers]
        self.count = len(numbers) if count is None else count
        self.page = page
        self.after: list[int] = []
        self.checked: list[int] = []
        self.listed = 0
        self.answer = None

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path, q = request.url.path, dict(request.url.params)
        if path == "/api/torrents/inventory":
            assert request.headers["authorization"] == "Bearer SECRET"
            assert q["category"] == "2" and q["limit"] == "500"
            after = int(q.get("after", 0))
            self.after.append(after)
            if self.answer is not None:
                return self.answer(after)
            rest = [t for t in self.torrents if t["id"] > after]
            rows, more = rest[: self.page], len(rest) > self.page
            return httpx.Response(
                200,
                json={
                    "data": rows,
                    "meta": {"hasMore": more, "nextCursor": rows[-1]["id"] if more else None},
                },
            )
        if path.startswith("/api/torrents/"):
            number = int(path.rsplit("/", 1)[1], 16)
            self.checked.append(number)
            return httpx.Response(404 if number >= 90 else 200, json={})
        meta = {"page": 1, "perPage": 100, "total": 0, "totalPages": 1}
        if "category" not in q:
            meta["categories"] = [{"id": 2, "count": self.count}]  # type: ignore[assignment]
        else:
            self.listed += 1
        return httpx.Response(200, json={"data": [], "meta": meta})


def kept(number: int, root: int | None = 2, category: int = 7020) -> CatalogueRow:
    return CatalogueRow(f"{number:040x}", "old", 1, 1, category, "u", "d", 5.0, root=root)


def numbers(store: Store) -> set[int]:
    return {int(r.infohash, 16) for r in store.catalogue()}


@pytest.fixture
def store(tmp_path: Path) -> Store:
    return Store(tmp_path / "s.db")


@pytest.fixture
def on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TL_C411_INVENTORY", "1")


def test_it_is_off_unless_asked_for(store: Store, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("TL_C411_INVENTORY", raising=False)
    site = Site([1, 2, 3])
    fetch_root(native_indexer(site), store, 2, clock=lambda: 50.0, this_year=1900)
    assert prune_above_site(native_indexer(site), store, clock=lambda: 50.0)
    assert site.after == [] and site.listed


def test_a_category_is_read_by_id_and_its_deleted_torrents_leave(store: Store, on: None) -> None:
    store.save_catalogue([kept(1), kept(89), kept(90, root=None), kept(91, root=1, category=2030)])
    store.merge_catalogue_metadata(f"{1:040x}", {"media": {"title": "Work"}})
    site = Site([1, 2, 5, 8, 9])

    assert fetch_root(native_indexer(site), store, 2, clock=lambda: 50.0)

    assert site.after == [0, 2, 8] and not site.listed
    assert site.checked == [90]  # only one of unknown category, maybe another one's
    assert numbers(store) == {1, 2, 5, 8, 9, 91}
    row = store.catalogue([f"{1:040x}"])[0]
    assert (row.title, row.size, row.leechers, row.root) == ("Book.1-GROUP", 1001, 1, 2)
    assert store.catalogue_metadata([row.infohash])[row.infohash]["media"] == {"title": "Work"}
    assert store.feed_state(f"{ROOT_FEED}2").updated_at == 50.0
    assert store.crawl_state(7020).complete


def test_a_pause_resumes_at_the_same_torrent(store: Store, on: None) -> None:
    site = Site([1, 2, 5, 8, 9])
    pages: list = []
    assert not fetch_root(
        native_indexer(site),
        store,
        2,
        stop=lambda: len(pages) >= 1,
        progress=pages.append,
        clock=lambda: 50.0,
    )
    store.save_catalogue([kept(90)])
    assert fetch_root(native_indexer(site), store, 2, clock=lambda: 60.0)
    assert site.after == [0, 2, 8]
    assert numbers(store) == {1, 2, 5, 8, 9}  # those read before the pause count as seen
    assert site.checked == []


@pytest.mark.parametrize(
    "answer",
    [
        lambda after: httpx.Response(404, json={}),
        lambda after: httpx.Response(401, json={}),
        lambda after: httpx.Response(200, json={"data": "?"}),
        # The category filter ignored: XXX must never come in this way.
        lambda after: httpx.Response(
            200, json={"data": [torrent(1, root=8)], "meta": {"hasMore": False}}
        ),
        # A cursor c411 ignores would read the first page for ever.
        lambda after: httpx.Response(
            200, json={"data": [torrent(1)], "meta": {"hasMore": True, "nextCursor": 1}}
        ),
        # A list far shorter than the category would send every torrent to be checked.
        lambda after: httpx.Response(200, json={"data": [torrent(1)], "meta": {"hasMore": False}}),
    ],
    ids=["gone", "refused", "malformed", "other category", "stuck", "short"],
)
def test_an_unusable_inventory_falls_back_to_the_listing(store: Store, on: None, answer) -> None:
    site = Site([], count=10)
    site.answer = answer
    assert fetch_root(native_indexer(site), store, 2, clock=lambda: 50.0, this_year=1900)
    assert site.listed
    assert len(site.after) <= 2
    assert all(r.root == 2 for r in store.catalogue())
    assert store.feed_state(f"{INVENTORY_FEED}2").started_at is None


class Whole(Site):
    """Every category of c411, some empty; torrents by root."""

    def __init__(self, held: dict[int, list[int]]):
        super().__init__([])
        self.held = held
        self.read: list[tuple[int, int]] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path, q = request.url.path, dict(request.url.params)
        if path != "/api/torrents/inventory":
            if path == "/api/torrents" and "category" not in q:
                counts = [{"id": r, "count": len(self.held.get(r, []))} for r in LISTED_ROOTS]
                meta = {"page": 1, "perPage": 100, "total": 0, "totalPages": 1}
                return httpx.Response(
                    200, json={"data": [], "meta": {**meta, "categories": counts}}
                )
            return super().__call__(request)
        root, after = int(q["category"]), int(q.get("after", 0))
        self.read.append((root, after))
        rest = [n for n in self.held.get(root, []) if n > after]
        rows, more = rest[: self.page], len(rest) > self.page
        meta = {"hasMore": more, "nextCursor": rows[-1] if more else None}
        return httpx.Response(200, json={"data": [torrent(n, root) for n in rows], "meta": meta})


def test_the_whole_list_is_read_in_one_go_and_nothing_is_asked_one_by_one(
    store: Store, on: None
) -> None:
    held = {root: [root * 10 + i for i in range(1, 6)] for root in LISTED_ROOTS}
    # Deleted from c411, one of them of unknown category; XXX is not of this list.
    store.save_catalogue([kept(95), kept(96, None), kept(97, 8, 6000), kept(98, None, 6000)])
    site = Whole(held)
    assert whole_list_due(store, 50.0)
    assert read_whole_list(native_indexer(site), store, clock=lambda: 50.0)
    assert len(site.read) == 3 * len(LISTED_ROOTS)
    assert site.checked == [] and not site.listed
    assert numbers(store) == {n for v in held.values() for n in v} | {97, 98}
    assert not whole_list_due(store, 50.0 + 23 * 3600)
    assert whole_list_due(store, 50.0 + 24 * 3600)
    assert not store.crawl_paused()

    held[2].remove(23)  # deleted there since, and another one published
    held[2].append(29)
    assert read_whole_list(native_indexer(site), store, clock=lambda: 90_000.0)
    assert {23, 29} & numbers(store) == {29}


def test_a_whole_reading_cut_short_goes_on_where_it_was(store: Store, on: None) -> None:
    store.save_catalogue([kept(95)])
    site = Whole({1: [11, 12, 13], 2: [21, 22, 23]})
    indexer = native_indexer(site)
    assert (
        read_whole_list(indexer, store, stop=lambda: len(site.read) >= 3, clock=lambda: 50.0)
        is False
    )
    assert 95 in numbers(store)  # nothing leaves before the end
    assert whole_list_due(store, 60.0) and not store.crawl_paused()
    assert read_whole_list(indexer, store, clock=lambda: 60.0)
    assert site.read[:4] == [(1, 0), (1, 12), (2, 0), (2, 22)]
    assert numbers(store) == {11, 12, 13, 21, 22, 23}


def test_the_server_reads_the_list_when_due_and_survives_a_dead_connection(
    store: Store, on: None
) -> None:
    site = Whole({2: [21]})
    answers = [httpx.ConnectError("down")]

    def c411(request: httpx.Request) -> httpx.Response:
        if answers:
            raise answers.pop()
        return site(request)

    class Rounds:
        """Three rounds, then the shutdown."""

        left = 3

        def wait(self, seconds: float) -> bool:
            self.left -= 1
            return self.left < 0

        def is_set(self) -> bool:
            return False

    service = SimpleNamespace(
        configured=True,
        store=store,
        secrets={"indexer-api-key": "SECRET"},
        indexer=lambda: native_indexer(c411),
    )
    keep_whole_list(service, Rounds())  # type: ignore[arg-type]
    assert numbers(store) == {21}
    assert len(site.read) == len(LISTED_ROOTS)  # once: the third round has nothing to do


def test_a_torrent_c411_lists_again_comes_back(
    store: Store, on: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """c411 answered "not found" for approved torrents it had withdrawn for a while: they
    stayed out for ever, 482 of them on 2026-12-26."""
    day = 24 * 3600.0
    monkeypatch.setattr("torrentlinker.store.time.time", lambda: 10 * day)
    store.save_catalogue([kept(21), kept(22), kept(23), kept(24)])
    store.drop_unavailable_torrent(f"{21:040x}")
    store.drop_unavailable_torrent(f"{22:040x}", denied=True)  # its download was refused
    store.drop_unavailable_torrent(f"{24:040x}")
    site = Whole({2: [21, 22, 23]})

    assert read_whole_list(native_indexer(site), store, clock=lambda: 11 * day)
    assert numbers(store) == {21, 23}
    store.save_catalogue([kept(24)])
    assert 24 not in numbers(store)  # c411 does not list it: an old copy cannot restore it
    assert read_whole_list(native_indexer(site), store, clock=lambda: 18 * day)
    assert numbers(store) == {21, 22, 23}


def test_a_listed_torrent_not_approved_stays_out(store: Store, on: None) -> None:
    store.drop_unavailable_torrent(f"{1:040x}")
    site = Site([1, 2])
    site.torrents[0]["status"] = "pending"
    assert read_inventory(native_indexer(site), store, 2, 2)
    assert numbers(store) == {2}


def test_a_list_shorter_than_c411_s_count_removes_nothing(store: Store, on: None) -> None:
    store.save_catalogue([kept(95)])
    site = Whole({2: list(range(1000, 1400))})
    site.page = 500
    real = site.__call__

    def short(request: httpx.Request) -> httpx.Response:
        answer = real(request)
        if request.url.path == "/api/torrents/inventory":
            body = answer.json()
            return httpx.Response(200, json={**body, "data": body["data"][:370]})
        return answer

    assert read_whole_list(native_indexer(short), store, clock=lambda: 50.0)
    assert 95 in numbers(store) and len(numbers(store)) == 371


def test_a_list_c411_no_longer_serves_waits_for_the_next_day(store: Store, on: None) -> None:
    store.save_catalogue([kept(1)])

    def gone(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/torrents/inventory":
            return httpx.Response(404, json={})
        return Site([])(request)

    assert read_whole_list(native_indexer(gone), store, clock=lambda: 50.0) is None
    assert numbers(store) == {1}
    assert not whole_list_due(store, 60.0) and whole_list_due(store, 50.0 + 24 * 3600)


def test_the_4_hour_refresh_leaves_the_list_to_the_daily_reading(store: Store, on: None) -> None:
    store.save_catalogue([kept(1), kept(2), kept(3)])
    site = Site([1])  # c411 lists fewer: this used to start the long fetch
    assert prune_above_site(native_indexer(site), store, clock=lambda: 50.0)
    assert site.after == [] and not site.listed and site.checked == []


def test_pages_are_spaced_under_c411_s_limit() -> None:
    """The 61st page of a minute is refused, and the refusal rests every other request."""
    site = Site(list(range(1, 200)))
    indexer = native_indexer(site)
    begun = indexer._clock()
    for page in range(30):
        indexer.inventory_json(2, page)
    assert indexer._clock() - begun >= 29 * 1.5


def test_a_refresh_never_starts_the_long_fetch_when_the_inventory_fails(
    store: Store, on: None
) -> None:
    store.save_catalogue([kept(1)])
    site = Site([], count=4)
    site.answer = lambda after: httpx.Response(404, json={})
    assert prune_above_site(native_indexer(site), store, clock=lambda: 50.0)
    assert not site.listed and numbers(store) == {1}


def test_without_c411_s_count_the_listing_is_read(store: Store, on: None) -> None:
    site = Site([1, 2], count=0)
    assert fetch_root(native_indexer(site), store, 2, clock=lambda: 50.0, this_year=1900)
    assert site.after == [] and site.listed


def test_a_dead_connection_is_not_a_missing_inventory(store: Store, on: None) -> None:
    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down")

    with pytest.raises(httpx.ConnectError):
        read_inventory(native_indexer(down), store, 2, 1)
