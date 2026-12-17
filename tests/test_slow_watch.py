"""A slow page logs one snapshot of what each thread does, while it still runs (ADR-0038)."""

import json
import logging
import threading
import time

from fastapi.testclient import TestClient

from tests.test_web_jobs import login
from torrentlinker.journal import Journal
from torrentlinker.slow_watch import PREFIX, SlowWatch, snapshot_threads
from torrentlinker.web.app import create_app


class Blocked:
    """Hold a thread inside Journal.listing -> Journal._entries until released."""

    def __init__(self, journal):
        self.inside, self.release = threading.Event(), threading.Event()
        journal.jobs = self.wait

    def wait(self):
        self.inside.set()
        self.release.wait(10)
        return []


def test_the_snapshot_names_threads_and_own_functions_never_values(tmp_path):
    journal = Journal(tmp_path)
    blocked = Blocked(journal)
    secret = "SECRET-QUERY-TEXT-1234"
    worker = threading.Thread(
        target=lambda: journal.listing("", secret), name="torrentlinker-films", daemon=True
    )
    worker.start()
    assert blocked.inside.wait(5)
    try:
        threads = snapshot_threads()
    finally:
        blocked.release.set()
        worker.join()
    mine = next(t for t in threads if t["thread"] == "torrentlinker-films")
    assert mine["frames"][-2:] == ["Journal.listing", "Journal._entries"]
    assert mine["file"] == "journal.py" and mine["waiting"] is False
    assert secret not in json.dumps(threads)
    assert all(set(t) == {"thread", "frames", "file", "waiting"} for t in threads)
    # Only the app's own functions: nothing of the standard library or a dependency.
    assert not any("threading" in f or "Thread." in f for t in threads for f in t["frames"])


def test_a_late_request_gets_one_line_and_at_most_one_snapshot_per_gap(caplog):
    now = [100.0]
    taken = []
    watch = SlowWatch(
        2.0, gap=10.0, clock=lambda: now[0], take=lambda skip: taken.append(1) or [{"thread": "t"}]
    )
    watch.worker = threading.current_thread()  # no background thread: the test calls check()
    with caplog.at_level(logging.WARNING, "torrentlinker.slow"):
        first = watch.begin("GET", "/api/requests")
        now[0] = 101.0
        watch.check()
        assert not taken  # not slow yet
        now[0] = 102.5
        second = watch.begin("GET", "/api/media")
        watch.check()
        assert len(taken) == 1
        lines = [r.getMessage() for r in caplog.records]
        assert len(lines) == 1 and lines[0].startswith(PREFIX)
        body = json.loads(lines[0][len(PREFIX) :])
        assert body["requests"] == [
            {"id": first, "method": "GET", "route": "/api/requests", "after": 2.5}
        ]
        assert watch.end(first) is True
        now[0] = 105.0  # the second is slow too, but the last snapshot is under 10 s old
        watch.check()
        assert len(taken) == 1
        now[0] = 112.6  # the gap passed and it still runs: it gets its snapshot now
        watch.check()
        assert len(taken) == 2
        assert watch.end(second) is True
        # A request that ended before it was slow, or found no free snapshot, has none.
        quick = watch.begin("GET", "/api/x")
        assert watch.end(quick) is False


def test_a_snapshot_is_taken_while_the_page_still_runs_and_names_the_culprit(
    tmp_path, caplog, monkeypatch
):
    from torrentlinker.web import app as web_app

    monkeypatch.setattr(web_app, "SLOW_REQUEST", 0.3)
    app = create_app(tmp_path, password="test-password-long", monitor_verifications=False)
    blocked = Blocked(app.state.journal)

    @app.get("/api/journal-test-slow")
    def slow() -> dict:
        return app.state.journal.listing("", "secret-in-the-query")

    with TestClient(app) as browser, caplog.at_level(logging.WARNING):
        login(browser)
        answer = []
        worker = threading.Thread(
            target=lambda: answer.append(browser.get("/api/journal-test-slow?apikey=abcdef123456")),
            daemon=True,
        )
        worker.start()
        assert blocked.inside.wait(5)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and not any(
            PREFIX in r.getMessage() for r in caplog.records
        ):
            time.sleep(0.05)
        snapshots = [r.getMessage() for r in caplog.records if PREFIX in r.getMessage()]
        assert len(snapshots) == 1, "the snapshot is logged before the request ends"
        assert not worker.join(0) and not answer
        blocked.release.set()
        worker.join(5)
    body = json.loads(snapshots[0][len(PREFIX) :])
    assert body["requests"][0]["route"] == "/api/journal-test-slow"
    frames = [f for t in body["threads"] for f in t["frames"]]
    assert "Journal.listing" in frames and "Journal._entries" in frames
    done = [r.getMessage() for r in caplog.records if "answered in" in r.getMessage()]
    assert done and done[-1].endswith(f"[{body['requests'][0]['id']}]")
    everything = " ".join(r.getMessage() for r in caplog.records)
    assert "secret-in-the-query" not in everything and "abcdef123456" not in everything
