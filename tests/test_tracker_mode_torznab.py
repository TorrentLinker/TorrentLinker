"""A Torznab Indexer marked as a Tracker tells expired keys, bans and maintenance apart."""

import httpx
import pytest

from torrentlinker.indexer import RateLimited, SearchQuery
from torrentlinker.torznab import (
    IndexerBanned,
    IndexerKeyRefused,
    IndexerMaintenance,
    TorznabIndexer,
)


def indexer(response: httpx.Response, tracker: str = "site") -> TorznabIndexer:
    return TorznabIndexer(
        "https://site.example/api",
        "K",
        "Site",
        http=httpx.Client(transport=httpx.MockTransport(lambda _: response)),
        tracker=tracker,
        sleep=lambda _: None,
    )


def test_expired_banned_and_maintenance_are_told_apart_and_a_plain_503_is_transient():
    query = SearchQuery(q="x")
    with pytest.raises(IndexerKeyRefused):
        indexer(httpx.Response(401)).search(query)
    with pytest.raises(IndexerBanned):
        indexer(httpx.Response(403)).search(query)
    with pytest.raises(IndexerMaintenance):
        indexer(httpx.Response(503, text="Down for maintenance")).search(query)
    with pytest.raises(httpx.HTTPStatusError):
        indexer(httpx.Response(503, text="oops")).search(query)
    with pytest.raises(IndexerKeyRefused):  # no Tracker: a 403 is an ordinary refused key
        indexer(httpx.Response(403), tracker="").search(query)


def test_a_429_rests_the_pacer_and_raises_when_the_wait_is_too_long():
    with pytest.raises(RateLimited):
        indexer(httpx.Response(429, headers={"Retry-After": "3600"})).search(SearchQuery(q="x"))
