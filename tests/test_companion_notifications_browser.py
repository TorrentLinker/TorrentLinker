"""The companion's read of c411 notifications in a real browser page, with a fake c411 (#322).

`readPages` runs as the extension runs it: serialized into the c411 tab. The notifications are
read and never touched: nothing but GET reaches c411."""

import json
import os
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(os.getenv("TL_WEB_BROWSER") != "1", reason="opt-in browser test")

EXTENSION = Path(__file__).parents[1] / "src/torrentlinker/companion_extension"
ACCOUNT = "42"
ROUTE = "/api/notifications?offset=0&perPage=50&types=torrent_deleted,slot_seeder_superseded"
DELETED = {
    "id": 101,
    "type": "torrent_deleted",
    "read": False,
    "data": {"torrentId": 7, "infoHash": "a" * 40, "torrentName": "Name"},
}


def source(name):
    return (EXTENSION / name).read_text().replace("export async function", "async function")


class Tracker:
    def __init__(self, profile=42):
        self.calls: list[tuple[str, str]] = []
        self.profile = {"id": profile}
        self.unread = 3

    def handle(self, route):
        request = route.request
        path = request.url.removeprefix("https://c411.org")
        self.calls.append((request.method, path))
        if path == "/":
            return route.fulfill(content_type="text/html", body="<h1>c411</h1>")
        if path == "/api/user/profile":
            return route.fulfill(json=self.profile)
        if path.startswith("/api/notifications?") and request.method == "GET":
            return route.fulfill(
                json={
                    "data": [DELETED],
                    "meta": {
                        "offset": 0,
                        "perPage": 50,
                        "hasMore": False,
                        "unreadCount": self.unread,
                    },
                }
            )
        return route.fulfill(status=500, body="unexpected")


@pytest.fixture
def page():
    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="chromium", headless=True)
        yield browser.new_context()
        browser.close()


def read(context, tracker, *paths, account=ACCOUNT):
    commands = [{"id": f"r{i}", "accountId": account, "path": p} for i, p in enumerate(paths)]
    context.route("https://c411.org/**", tracker.handle)
    tab = context.new_page()
    tab.goto("https://c411.org/")
    return tab.evaluate(
        "(async () => {"
        + source("read.js")
        + f";return await readPages({json.dumps(commands)});}})()"
    )


def test_a_page_of_notifications_is_read_after_the_account_check_and_only_with_get(page):
    tracker = Tracker()
    (result,) = read(page, tracker, ROUTE)
    assert result["status"] == 200
    assert json.loads(result["data"])["data"][0]["id"] == 101
    calls = [c for c in tracker.calls if c[1] != "/"]
    assert [c[1] for c in calls] == ["/api/user/profile", ROUTE]
    assert {c[0] for c in calls} == {"GET"}
    assert tracker.unread == 3  # nothing was marked read


def test_another_account_reads_nothing(page):
    tracker = Tracker(profile=7)
    (result,) = read(page, tracker, ROUTE)
    assert (result["status"], result["reason"]) == (403, "account")
    assert [c[1] for c in tracker.calls if c[1] != "/"] == ["/api/user/profile"]


@pytest.mark.parametrize(
    "path",
    [
        "/api/notifications/101",  # the route that marks one read
        "/api/notifications?offset=0&perPage=50&types=torrent_deleted",
        "/api/notifications?offset=0&perPage=50&types=torrent_deleted,slot_seeder_superseded,message",
        "/api/notifications?offset=0&perPage=500&types=torrent_deleted,slot_seeder_superseded",
        "/api/notifications?offset=-1&perPage=50&types=torrent_deleted,slot_seeder_superseded",
        "/api/notifications/unread-count",
    ],
)
def test_no_other_notification_route_is_read(page, path):
    tracker = Tracker()
    (result,) = read(page, tracker, path)
    assert (result["status"], result["reason"]) == (0, "origin")
    assert {(c[0], c[1]) for c in tracker.calls} == {("GET", "/")}  # not even the profile


def test_the_companion_code_that_reads_never_names_a_write_method():
    for name in ("read.js",):
        text = (EXTENSION / name).read_text()
        for method in ("PATCH", "POST", "PUT", "DELETE"):
            assert method not in text
        assert "method:" not in text
