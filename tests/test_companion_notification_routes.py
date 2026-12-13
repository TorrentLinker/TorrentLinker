"""The fixed c411 notification route the companion may read (#322)."""

import pytest

from torrentlinker.c411_replacements import ROUTE
from torrentlinker.companion_downloads import READ_ROUTES

TYPES = "types=torrent_deleted,slot_seeder_superseded"
GOOD = [
    f"/api/notifications?offset=0&perPage=50&{TYPES}",
    f"/api/notifications?offset=150&perPage=50&{TYPES}",
    ROUTE.format(offset=1950),
]
BAD = [
    "/api/notifications",
    "/api/notifications/101",
    "/api/notifications/101/read",
    f"/api/notifications?offset=0&perPage=51&{TYPES}",
    f"/api/notifications?offset=007&perPage=50&{TYPES}",
    f"/api/notifications?offset=-5&perPage=50&{TYPES}",
    "/api/notifications?offset=0&perPage=50&types=torrent_deleted",
    "/api/notifications?offset=0&perPage=50&types=message,torrent_deleted",
    f"/api/notifications?offset=0&perPage=50&{TYPES}&unread=true",
    f"/api/notifications?offset=1234567&perPage=50&{TYPES}",
    f"https://c411.org/api/notifications?offset=0&perPage=50&{TYPES}",
]


@pytest.mark.parametrize("path", GOOD)
def test_only_the_two_types_can_be_read_a_page_at_a_time(path):
    assert any(r.fullmatch(path) for r in READ_ROUTES)


@pytest.mark.parametrize("path", BAD)
def test_no_other_notification_route_can_be_read_through_the_session(path):
    assert not any(r.fullmatch(path) for r in READ_ROUTES)
