"""One scheduled Plan can send at most its daily quota across hosts and restarts."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime

import httpx
import pytest
from fastapi.testclient import TestClient

from tests.test_web_jobs import finished, login
from tests.test_web_plan_execution import prepared, run
from torrentlinker.indexer import Indexer
from torrentlinker.web.app import create_app


@pytest.mark.usefixtures("roomy_test_disk")
def test_daily_plan_rebuilds_filtered_downloads_once_and_preserves_owner_plan(tmp_path):
    directory, setup, client, rows = prepared(tmp_path)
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
    options = {"client_id": "default", "min_leechers": 3, "categories": [7000]}
    body = {"enabled": True, "at": "08:30", "daily_limit": 1, "options": options}
    clock = [datetime(2026, 12, 10, 8, 29)]
    for day in (10, 11):
        app = create_app(
            directory,
            password="test-password-long",
            service_override=setup,
            monitor_verifications=False,
        )
        schedule = app.state.plan_schedule
        schedule.now = lambda: clock[0]
        with TestClient(app) as browser:
            assert browser.get("/api/zen/plan/schedule").status_code == 401
            login(browser)
            if day == 10:
                owner_plan = run(browser, {"kind": "plan", "cached_only": True})
                assert not browser.get("/api/zen/plan/schedule").json()["enabled"]
                assert browser.post("/api/zen/plan/schedule", json=body).is_success
                assert not schedule.tick()
            else:
                assert not schedule.tick()
                saved = browser.get("/api/zen/plan/schedule").json()["options"]
                assert {key: saved[key] for key in options} == options
            clock[0] = datetime(2026, 12, day, 8, 30)
            with ThreadPoolExecutor(2) as workers:
                futures = [workers.submit(schedule.tick) for _ in range(2)]
                tickets = [future.result() for future in futures]
            issued = [ticket for ticket in tickets if ticket]
            assert len(issued) == 1
            job = finished(browser, issued[0])
            assert job["status"] == "completed", job
            assert len(job["result"]["added"]) == 1
            assert not schedule.tick()
            assert browser.get("/api/zen/plan").json()["plan_id"] == owner_plan["plan_id"]
            # The schedule and the Plan screen share one set of limits (#57).
            assert browser.get("/api/zen/preferences").json()["plan_options"]["min_leechers"] == 3
    assert set(client.downloads) == {row.infohash for row in rows[1:]}


def test_schedule_rejects_nonplan_actions_invalid_options_and_unknown_destinations(tmp_path):
    directory, setup, _, _ = prepared(tmp_path)
    with TestClient(
        create_app(
            directory,
            password="test-password-long",
            service_override=setup,
            monitor_verifications=False,
        )
    ) as browser:
        login(browser)
        url = "/api/zen/plan/schedule"
        valid = {
            "enabled": True,
            "at": "21:45",
            "daily_limit": 2,
            "options": {"client_id": "default"},
        }
        for change in (
            {"at": "25:00"},
            {"daily_limit": 0},
            {"options": {"client_id": "default", "kind": "manage"}},
            {"options": {"client_id": "default", "min_leechers": 4, "max_leechers": 2}},
            {"options": {"client_id": "missing"}},
        ):
            assert 400 <= browser.post(url, json=valid | change).status_code < 500
        assert not browser.get(url).json()["enabled"]


def test_saving_a_schedule_never_sends_for_a_time_that_has_already_passed(tmp_path):
    directory, setup, _, _ = prepared(tmp_path)
    app = create_app(
        directory,
        password="test-password-long",
        service_override=setup,
        monitor_verifications=False,
    )
    schedule = app.state.plan_schedule
    clock = [datetime(2026, 12, 10, 14, 0)]
    schedule.now = lambda: clock[0]
    body = {"enabled": True, "at": "08:30", "daily_limit": 1, "options": {"client_id": "default"}}
    with TestClient(app) as browser:
        login(browser)
        assert browser.post("/api/zen/plan/schedule", json=body).is_success
        assert schedule.tick() is None  # Today's 08:30 passed before the owner saved it.
        assert browser.get("/api/zen/plan/schedule").json()["next"] == "2026-12-11"
        clock[0] = datetime(2026, 12, 11, 8, 29)
        assert schedule.tick() is None
        off = browser.post("/api/zen/plan/schedule", json=body | {"enabled": False})
        assert off.is_success and not off.json()["enabled"]
        clock[0] = datetime(2026, 12, 11, 9, 0)
        assert schedule.tick() is None  # A disabled schedule sends nothing.


def test_saved_plan_limits_are_read_back_safely():
    from torrentlinker.config import _plan_options_from_json

    options = _plan_options_from_json(
        {"min_leechers": 5, "max_leechers": 2, "max_age_hours": "soon"}
    )
    assert (options.min_leechers, options.max_leechers, options.max_age_hours) == (5, None, None)
    assert _plan_options_from_json({}).max_age_hours is None
