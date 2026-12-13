"""The companion's c411 request code in a real browser page, with a fake c411 (#187).

`fillRequest` and `readPages` run as the extension runs them: serialized into the c411 tab."""

import json
import os
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(os.getenv("TL_WEB_BROWSER") != "1", reason="opt-in browser test")

EXTENSION = Path(__file__).parents[1] / "src/torrentlinker/companion_extension"
HASH = "f" * 40
ACCOUNT = "42"


def source(name):
    return (EXTENSION / name).read_text().replace("export async function", "async function")


class Tracker:
    """A c411 that answers what the script asks and records every call it receives."""

    def __init__(self, **answers):
        self.calls: list[tuple[str, str, dict, str]] = []
        self.request = {"id": 4821, "status": "open", "isAuthor": False}
        self.proposal = None
        self.profile = {"id": 42}
        self.torrent: dict | None = {"infoHash": HASH}
        self.fill: tuple[int, dict, dict] = (200, {"success": True}, {})
        self.headers: dict = {}
        self.__dict__.update(answers)

    def handle(self, route):
        request = route.request
        path = request.url.removeprefix("https://c411.org")
        self.calls.append((request.method, path, request.headers, request.post_data or ""))
        if path == "/":
            return route.fulfill(
                content_type="text/html",
                body='<meta name="csrf-token" content="token-1"><h1>c411</h1>',
            )
        if path == "/api/user/profile":
            return route.fulfill(json=self.profile)
        if path == "/api/requests/4821" and request.method == "GET":
            return route.fulfill(
                json={"request": self.request, "proposal": self.proposal}, headers=self.headers
            )
        if path.startswith("/api/requests?"):
            return route.fulfill(json={"requests": [], "pagination": {}}, headers=self.headers)
        if path == f"/api/torrents/{HASH}":
            if self.torrent is None:
                return route.fulfill(status=404, json={"error": "not found"})
            return route.fulfill(json=self.torrent)
        if path == "/api/requests/4821/fill" and request.method == "POST":
            status, body, headers = self.fill
            if status == 200:
                self.proposal = {"torrentHash": HASH, "validationDeadline": "2031-01-04T00:00:00Z"}
            return route.fulfill(status=status, json=body, headers=headers)
        return route.fulfill(status=500, body="unexpected")

    @property
    def writes(self):
        return [c for c in self.calls if c[0] != "GET"]


@pytest.fixture
def page():
    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="chromium", headless=True)
        context = browser.new_context()
        yield context
        browser.close()


def run(context, tracker, script):
    context.route("https://c411.org/**", tracker.handle)
    tab = context.new_page()
    tab.goto("https://c411.org/")
    return tab.evaluate(script)


def fill(context, tracker, **command):
    command = {
        "id": "job",
        "accountId": ACCOUNT,
        "fill": {"requestId": 4821, "infohash": HASH},
        **command,
    }
    return run(
        context,
        tracker,
        "(async () => {"
        + source("requests.js")
        + f";return await fillRequest({json.dumps(command)});}})()",
    )


def test_a_fill_checks_the_account_the_request_and_the_torrent_before_one_post(page):
    tracker = Tracker()
    result = fill(page, tracker)
    assert result["outcome"] == "proposed" and result["deadline"] == 1925251200
    (write,) = tracker.writes
    assert write[1] == "/api/requests/4821/fill"
    assert write[2]["csrf-token"] == "token-1"
    assert json.loads(write[3]) == {"torrentHash": HASH}
    paths = [c[1] for c in tracker.calls if c[1] != "/"]
    assert paths.index("/api/user/profile") < paths.index("/api/requests/4821")
    assert paths.index(f"/api/torrents/{HASH}") < paths.index("/api/requests/4821/fill")


@pytest.mark.parametrize(
    ("answers", "reason"),
    [
        ({"profile": {"id": 7}}, "account"),
        ({"request": {"id": 4821, "status": "filled"}}, "closed"),
        ({"request": {"id": 4821, "status": "pending"}}, "closed"),
        ({"request": {"id": 4821, "status": "open", "isAuthor": True}}, "own"),
        (
            {"proposal": {"status": "pending", "torrentHash": "1" * 40}},
            "closed",
        ),
        ({"torrent": None}, "unpublished"),
        ({"torrent": {"infoHash": "1" * 40}}, "unpublished"),
    ],
)
def test_a_fill_that_c411_would_not_take_is_refused_without_writing(page, answers, reason):
    tracker = Tracker(**answers)
    result = fill(page, tracker)
    assert (result["outcome"], result["reason"]) == ("refused", reason)
    assert tracker.writes == []


def test_a_fill_takes_only_a_request_number_and_a_hash(page):
    tracker = Tracker()
    for bad in [
        {"requestId": "4821/comments", "infohash": HASH},
        {"requestId": 4821, "infohash": "https://evil.example/"},
        {"requestId": 4821, "infohash": HASH.upper()},
        {"requestId": 0, "infohash": HASH},
    ]:
        assert fill(page, tracker, fill=bad)["reason"] == "schema"
    assert {(c[0], c[1]) for c in tracker.calls} == {("GET", "/")}  # only the page itself


def test_c411_refusing_the_fill_is_reported_with_its_message_and_not_repeated(page):
    tracker = Tracker(fill=(409, {"message": "Request already has a proposal"}, {}))
    result = fill(page, tracker)
    assert (result["outcome"], result["status"], result["message"]) == (
        "refused",
        409,
        "Request already has a proposal",
    )
    assert len(tracker.writes) == 1


def test_a_server_error_on_the_fill_is_uncertain_and_not_repeated(page):
    tracker = Tracker(fill=(502, {}, {}))
    result = fill(page, tracker)
    assert (result["outcome"], result["reason"]) == ("uncertain", "network")
    assert len(tracker.writes) == 1


def test_a_rate_limited_fill_is_deferred(page):
    tracker = Tracker(fill=(429, {}, {"retry-after": "120"}))
    result = fill(page, tracker)
    assert (result["outcome"], result["retryAfter"]) == ("deferred", 120)


def test_a_fill_c411_did_not_record_is_uncertain(page):
    class Forgetful(Tracker):
        def handle(self, route):
            if route.request.method == "POST":
                self.calls.append(("POST", "/fill", {}, ""))
                return route.fulfill(json={"success": True})
            return super().handle(route)

    result = fill(page, Forgetful())
    assert (result["outcome"], result["reason"]) == ("uncertain", "receipt")


def read(context, tracker, *paths):
    commands = [{"id": f"r{i}", "accountId": ACCOUNT, "path": p} for i, p in enumerate(paths)]
    return run(
        context,
        tracker,
        "(async () => {"
        + source("read.js")
        + f";return await readPages({json.dumps(commands)});}})()",
    )


def test_the_request_pages_are_read_and_nothing_else_under_requests(page):
    ok = "/api/requests?status=open&sort=newest&limit=100&page=1"
    tracker = Tracker()
    results = read(page, tracker, ok, "/api/requests/4821")
    assert [r["status"] for r in results] == [200, 200]
    refused = read(page, Tracker(), "/api/requests/4821/fill")
    assert refused[0]["reason"] == "origin" and refused[0]["status"] == 0
    assert (
        read(page, Tracker(), "/api/requests?status=all&limit=100&page=1&sort=newest")[0]["status"]
        == 0
    )


def test_a_nearly_used_rate_limit_stops_the_batch_and_says_how_long_to_wait(page):
    import time

    tracker = Tracker(
        headers={
            "x-ratelimit-remaining": "10",
            "x-ratelimit-reset": str(int(time.time()) + 45),
        }
    )
    first = "/api/requests?status=open&sort=newest&limit=100&page=1"
    results = read(page, tracker, first, "/api/requests?status=open&sort=newest&limit=100&page=2")
    assert results[0]["status"] == 200 and 40 <= results[0]["slow"] <= 46
    assert results[1]["reason"] == "stopped"
    assert [c[1] for c in tracker.calls if c[1].startswith("/api/requests?")] == [first]
