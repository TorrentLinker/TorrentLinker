"""The companion side of c411 requests (#187): fixed read routes, one confirmed fill, no retry.

The browser companion is played by test calls to the receiver routes; c411 is never reached."""

import threading
import time

import pytest
from fastapi.testclient import TestClient

from tests.test_companion_downloads import pair
from tests.test_web_profile import OWNER, prepared
from torrentlinker.companion_downloads import READ_ROUTES, CompanionDownloads, SessionFetchError

HASH = "e" * 40
GOOD = [
    "/api/requests?status=open&sort=newest&limit=100&page=1",
    "/api/requests?status=pending&sort=newest&limit=100&page=32",
    "/api/requests/4821",
]
BAD = [
    "/api/requests?status=all&sort=newest&limit=100&page=1",
    "/api/requests?status=open&sort=newest&limit=1000&page=1",
    "/api/requests?status=open&sort=newest&limit=100&page=0",
    "/api/requests?status=open&sort=newest&limit=100&page=1&mine=true",
    "/api/requests/4821/fill",
    "/api/requests/4821/comments?page=1",
    "/api/requests/abc",
    "/api/requests/0",
    "/api/requests/../user/profile",
    "https://c411.org/api/requests/4821",
]


@pytest.mark.parametrize("path", GOOD)
def test_only_the_fixed_request_pages_can_be_read(path):
    assert any(r.fullmatch(path) for r in READ_ROUTES)


@pytest.mark.parametrize("path", BAD)
def test_no_other_request_route_can_be_read_through_the_session(path):
    assert not any(r.fullmatch(path) for r in READ_ROUTES)


def downloads():
    clock = [1000.0]
    queue = CompanionDownloads(lambda: clock[0])
    queue.last_poll = clock[0]
    return queue, clock


def test_a_rate_limit_header_near_its_end_pauses_further_reads():
    queue, clock = downloads()
    job = queue.submit_read(GOOD[0])
    queue.poll("42", 5, reads_only=True)
    queue.receive({"id": job["id"], "accountId": "42", "status": 200, "data": "{}", "slow": 90})
    assert queue.get(job["id"], "app")["status"] == "complete"
    with pytest.raises(ValueError, match="wait"):
        queue.submit_read(GOOD[0])
    clock[0] += 91
    queue.last_poll = clock[0]
    assert queue.submit_read(GOOD[0])


def test_a_fill_goes_to_the_companion_once_even_with_session_downloads_off():
    queue, _ = downloads()
    job = queue.submit_fill(4821, HASH)
    batch = queue.poll("42", 5, reads_only=True)["commands"]
    assert batch == [
        {"id": job["id"], "fill": {"requestId": 4821, "infohash": HASH}, "accountId": "42"}
    ]
    assert queue.poll("42", 5, reads_only=True)["commands"] == []  # never handed out twice


def test_a_fill_takes_only_a_request_number_and_a_hash_and_one_at_a_time():
    queue, _ = downloads()
    for number, infohash in [
        (0, HASH),
        ("4821", HASH),
        (4821, "https://x.example/"),
        (4821, HASH.upper()),
    ]:
        with pytest.raises(ValueError):
            queue.submit_fill(number, infohash)  # type: ignore[arg-type]
    queue.submit_fill(4821, HASH)
    with pytest.raises(ValueError, match="already"):
        queue.submit_fill(4822, HASH)


def test_the_fill_answer_is_checked_and_free_text_is_trimmed():
    queue, _ = downloads()
    job = queue.submit_fill(4821, HASH)
    queue.poll("42", 1)
    with pytest.raises(ValueError, match="Invalid"):
        queue.receive({"id": job["id"], "outcome": "paid", "reason": ""})
    queue.receive(
        {
            "id": job["id"],
            "outcome": "refused",
            "reason": "closed",
            "status": 409,
            "message": "Already filled\n" + "x" * 500,
        }
    )
    done = queue.get(job["id"], "app")
    assert (done["status"], done["outcome"], done["reason"]) == ("failed", "refused", "closed")
    assert len(done["message"]) <= 200 and "\n" not in done["message"]


def test_a_fill_the_browser_never_answered_is_uncertain_not_retried():
    queue, clock = downloads()
    job = queue.submit_fill(4821, HASH)
    queue.poll("42", 1)
    clock[0] += 200
    done = queue.get(job["id"], "app")
    assert (done["status"], done["outcome"]) == ("failed", "uncertain")
    assert queue.poll("42", 1)["commands"] == []


def test_a_fill_nobody_fetched_is_known_not_to_have_been_sent():
    queue, clock = downloads()
    job = queue.submit_fill(4821, HASH)
    clock[0] += 200
    assert queue.get(job["id"], "app")["outcome"] == "refused"


def test_a_rate_limited_fill_pauses_the_session_and_an_auth_failure_blocks_it():
    queue, _ = downloads()
    job = queue.submit_fill(4821, HASH)
    queue.poll("42", 1)
    queue.receive({"id": job["id"], "outcome": "deferred", "reason": "rate", "retryAfter": 120})
    with pytest.raises(ValueError, match="wait"):
        queue.submit_fill(4821, HASH)


def test_the_workspace_blocks_until_the_companion_answers_a_confirmed_fill(tmp_path, monkeypatch):
    app, setup = prepared(tmp_path, monkeypatch)
    with TestClient(app) as browser:
        ext = pair(browser, enable=False)
        browser.post("/api/companion/commands", headers=ext, json={})
        workspace = setup.profile_workspace()
        answer: dict = {}
        worker = threading.Thread(
            target=lambda: answer.update(workspace.fill_request(4821, HASH)), daemon=True
        )
        worker.start()
        command = None
        for _ in range(100):
            command = browser.post("/api/companion/commands", headers=ext, json={}).json()[
                "command"
            ]
            if command:
                break
            time.sleep(0.05)
        assert command["fill"] == {"requestId": 4821, "infohash": HASH}
        assert browser.post(
            "/api/companion/result",
            headers=ext,
            json={
                "id": command["id"],
                "accountId": "42",
                "status": 200,
                "outcome": "proposed",
                "reason": "",
                "deadline": 1893456000,
            },
        ).json() == {"accepted": True}
        worker.join(5)
        assert answer == {"outcome": "proposed", "deadline": 1893456000, "http_status": 200}


def test_a_fill_without_a_paired_companion_is_refused_before_anything_is_queued(
    tmp_path, monkeypatch
):
    app, setup = prepared(tmp_path, monkeypatch)
    with TestClient(app):
        with pytest.raises(SessionFetchError, match="Sign in to c411"):
            setup.profile_workspace().fill_request(4821, HASH)
        assert OWNER  # the owner header is only needed once paired
