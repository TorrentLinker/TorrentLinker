"""c411's inventory: the whole list of a category, read by id, off unless asked for."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from tests.test_catalogue_sync import native_indexer
from torrentlinker.catalogue_sync import (
    INVENTORY_FEED,
    ROOT_FEED,
    fetch_root,
    prune_above_site,
    read_inventory,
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
    store.save_catalogue([kept(1), kept(90), kept(91, root=1, category=2030)])
    store.merge_catalogue_metadata(f"{1:040x}", {"media": {"title": "Work"}})
    site = Site([1, 2, 5, 8, 9])

    assert fetch_root(native_indexer(site), store, 2, clock=lambda: 50.0)

    assert site.after == [0, 2, 8] and not site.listed
    assert site.checked == [90]  # only what the inventory lacks, only in this category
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
    assert site.checked == [90]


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


def test_a_refresh_reads_a_category_whole_once_a_week(store: Store, on: None) -> None:
    """c411 deletes torrents every day: a count that moved must not cost the whole list
    again at each refresh."""
    store.save_catalogue([kept(1)])
    site = Site([1, 2, 95])
    now = 1000.0

    def refresh() -> int:
        site.after.clear()
        assert prune_above_site(native_indexer(site), store, clock=lambda: now)
        return len(site.after)

    assert refresh() == 2 and numbers(store) == {1, 2, 95}
    site.torrents = [torrent(1), torrent(2)]  # c411 deleted one: more held than it lists
    site.count = 2
    for _ in range(3):
        now += 4 * 3600
        assert refresh() == 0 and numbers(store) == {1, 2, 95}
    now += 7 * 24 * 3600
    assert refresh() == 1 and numbers(store) == {1, 2} and site.checked == [95]
    site.torrents.append(torrent(7))
    site.count = 3
    assert refresh() == 0  # short again, but read this week
    now += 8 * 24 * 3600
    assert refresh() == 2 and numbers(store) == {1, 2, 7}
    assert not site.listed


def test_a_gap_a_whole_reading_leaves_is_not_read_again(store: Store, on: None) -> None:
    """A torrent marked unavailable here stays out, though c411 still counts it."""
    store.drop_unavailable_torrent(f"{2:040x}")
    site = Site([1, 2, 5])
    now = 1000.0
    for _ in range(3):
        assert prune_above_site(native_indexer(site), store, clock=lambda now=now: now)
        now += 8 * 24 * 3600
    assert site.after == [0, 2] and numbers(store) == {1, 5}
    site.torrents.append(torrent(7))
    site.count = 4
    assert prune_above_site(native_indexer(site), store, clock=lambda: now)
    assert numbers(store) == {1, 5, 7}


def test_a_refresh_reads_a_share_and_the_next_one_goes_on(
    store: Store, on: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("torrentlinker.catalogue_sync.INVENTORY_REFRESH_PAGES", 2)
    site = Site([1, 2, 5, 8, 9, 11])
    assert prune_above_site(native_indexer(site), store, clock=lambda: 50.0)
    assert site.after == [0, 2] and numbers(store) == {1, 2, 5, 8}
    assert prune_above_site(native_indexer(site), store, clock=lambda: 60.0)
    assert site.after == [0, 2, 8] and numbers(store) == {1, 2, 5, 8, 9, 11}
    assert site.checked == []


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
