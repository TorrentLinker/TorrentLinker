"""The scheduled Plan follows the current Plan limits, and a locked settings file says so (#57)."""

import json
import logging
import sqlite3
import threading
from contextlib import closing
from dataclasses import replace
from datetime import datetime

import httpx
import pytest
from fastapi.testclient import TestClient

from tests.test_web_jobs import finished, login
from tests.test_web_plan_execution import prepared, run
from torrentlinker.agent.service import AgentRequest
from torrentlinker.indexer import Indexer
from torrentlinker.plan import PlanOptions
from torrentlinker.web.app import create_app


def old_schedule(directory, **options):
    """A schedule as beta.52 stored it, with its own copy of the limits."""
    body = {"enabled": True, "at": "08:30", "daily_limit": 5}
    body["options"] = {"client_id": "default", **options}
    with closing(sqlite3.connect(directory / "daily-plan.sqlite")) as db, db:
        db.execute(
            "CREATE TABLE schedule (id INTEGER PRIMARY KEY CHECK(id=1), definition TEXT NOT NULL,"
            " revision INTEGER NOT NULL, last_day TEXT NOT NULL)"
        )
        db.execute("INSERT INTO schedule VALUES(1,?,1,'')", (json.dumps(body),))


def lock_settings(monkeypatch, setup):
    kind = type(setup.path)
    real = kind.replace

    def locked(self, target):
        if str(target) == str(setup.path):
            raise PermissionError(1, "Operation not permitted", str(target))
        return real(self, target)

    monkeypatch.setattr(kind, "replace", locked)


def served(tmp_path, before=lambda directory, setup: None):
    directory, setup, client, rows = prepared(tmp_path)
    before(directory, setup)
    setup.store.save_catalogue([replace(row, leechers=i * 3) for i, row in enumerate(rows)])
    setup.settings.indexer.url = "https://tracker.example/api"
    setup._indexer = Indexer(
        setup.settings.indexer.url,
        "test-key",
        cache=setup.store,
        http=httpx.Client(
            transport=httpx.MockTransport(
                lambda request: httpx.Response(200, text="<rss><channel></channel></rss>")
            )
        ),
    )
    app = create_app(
        directory, password="test-password-long", service_override=setup,
        monitor_verifications=False,
    )  # fmt: skip
    return app, setup, client, rows


@pytest.mark.usefixtures("roomy_test_disk")
def test_the_schedule_uses_the_limits_of_the_latest_plan(tmp_path):
    app, setup, client, rows = served(tmp_path)
    clock = [datetime(2026, 12, 10, 8, 0)]
    app.state.plan_schedule.now = lambda: clock[0]
    with TestClient(app) as browser:
        login(browser)
        body = {
            "enabled": True, "at": "08:30", "daily_limit": 5,
            "options": {"client_id": "default", "categories": [7000]},
        }  # fmt: skip
        assert browser.post("/api/zen/plan/schedule", json=body).is_success
        # The owner tightens the limits afterwards, with an ordinary Plan.
        run(browser, {"kind": "plan", "cached_only": True, "min_leechers": 6, "categories": [7000]})
        clock[0] = datetime(2026, 12, 10, 8, 30)
        job = finished(browser, app.state.plan_schedule.tick())
        assert job["status"] == "completed", job
    assert set(client.downloads) == {rows[2].infohash}


@pytest.mark.usefixtures("roomy_test_disk")
def test_a_locked_settings_file_does_not_fail_an_unchanged_plan_and_is_named_otherwise(
    tmp_path, monkeypatch
):
    app, setup, _, _ = served(tmp_path)
    plan = {"kind": "plan", "cached_only": True, "min_leechers": 3, "categories": [7000]}
    with TestClient(app) as browser:
        login(browser)
        run(browser, plan)
        lock_settings(monkeypatch, setup)
        assert (
            finished(browser, browser.post("/api/jobs", json=plan).json()["id"])["status"]
            == "completed"
        )
        ticket = browser.post("/api/jobs", json=plan | {"min_leechers": 4}).json()["id"]
        job = finished(browser, ticket)
        assert job["status"] == "failed"
        assert "settings.json" in job["error"]
        assert setup.settings.plan_options.min_leechers == 3  # what is saved is what is used


@pytest.mark.usefixtures("roomy_test_disk")
@pytest.mark.parametrize("chosen, expected", [(None, 6), (3, 3)])
def test_a_schedule_from_beta_52_follows_the_current_limits_or_hands_over_its_own(
    tmp_path, chosen, expected
):
    def before(directory, setup):
        old_schedule(directory, min_leechers=6, categories=[7000])
        if chosen is not None:
            setup.settings.plan_options = PlanOptions(min_leechers=chosen)

    app, setup, client, rows = served(tmp_path, before)
    app.state.plan_schedule.now = lambda: datetime(2026, 12, 10, 8, 30)
    with TestClient(app) as browser:
        login(browser)
        assert setup.settings.plan_options.min_leechers == expected
        shown = browser.get("/api/zen/plan/schedule").json()
        assert shown["enabled"] and shown["options"]["min_leechers"] == expected
        job = finished(browser, app.state.plan_schedule.tick())
        assert job["status"] == "completed", job
    assert set(client.downloads) == {r.infohash for r in rows if rows.index(r) * 3 >= expected}


@pytest.mark.usefixtures("roomy_test_disk")
def test_an_old_schedule_sends_nothing_while_its_limits_cannot_be_saved(tmp_path, monkeypatch):
    def before(directory, setup):
        old_schedule(directory, min_leechers=6, categories=[7000])
        lock_settings(monkeypatch, setup)

    app, _, client, _ = served(tmp_path, before)
    app.state.plan_schedule.now = lambda: datetime(2026, 12, 10, 8, 30)
    with TestClient(app) as browser:
        login(browser)
        job = finished(browser, app.state.plan_schedule.tick())
        assert job["status"] == "failed" and "settings.json" in job["error"]
    assert not client.downloads


def test_a_minimum_count_above_the_daily_number_does_not_stop_the_schedule(tmp_path):
    app, setup, _, _ = served(tmp_path)
    schedule = app.state.plan_schedule
    setup.settings.plan_options = PlanOptions(min_torrents=10)
    body = schedule.saved(tmp_path).model_copy(update={"options": {"client_id": "default"}})
    request = schedule.request(body)
    assert (request.minimum_torrents, request.maximum_torrents) == (5, 5)


def test_a_failed_job_logs_its_place_in_the_code_and_never_its_text(tmp_path, caplog):
    from torrentlinker.web.jobs import Jobs

    def work(stop, progress):
        from torrentlinker.audio_tags import image_size

        image_size(None)  # fails inside the app's own code
        raise AssertionError

    def refused(stop, progress):
        raise PermissionError(1, "Operation not permitted", "/private/passkey-123")

    jobs = Jobs(tmp_path)
    with caplog.at_level(logging.WARNING, logger="torrentlinker.web.jobs"):
        for task in (work, refused):
            jobs.submit("plan", task, deduplicate=False)
        jobs.executor.shutdown(wait=True)
        jobs.interactive_executor.shutdown(wait=True)
    first, second = sorted(caplog.messages, key=lambda m: "PermissionError" in m)
    assert first.startswith("Job plan failed: ") and "audio_tags.py:" in first
    assert "PermissionError (EPERM)" in second and "passkey" not in second


@pytest.mark.usefixtures("roomy_test_disk")
def test_a_plan_built_by_an_assistant_leaves_the_owners_limits_alone(tmp_path):
    app, setup, _, _ = served(tmp_path)
    setup.keep_plan_limits(PlanOptions(min_leechers=6), [7000])
    built = app.state.plan_schedule.operations().run(
        AgentRequest(kind="plan", client_id="default", cached_only=True),
        threading.Event(),
        lambda value: None,
    )
    assert built["plan_id"]
    assert setup.settings.plan_options == PlanOptions(min_leechers=6)
    assert setup.settings.plan_categories == [7000]
