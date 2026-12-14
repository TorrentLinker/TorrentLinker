"""Crash drafts contain code locations, never exception text, source lines or locals."""

import json
import sys
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from fastapi.testclient import TestClient

from tests.test_web_jobs import login
from tests.test_web_plan_execution import prepared
from torrentlinker import crash_reports
from torrentlinker.web.app import create_app
from torrentlinker.web.jobs import Jobs


def test_desktop_profile_retries_report_status_and_recover_without_crash_dialog(
    qtbot, tmp_path, monkeypatch
):
    from torrentlinker.gui.tasks import run_in_background
    from torrentlinker.profile_workspace import ProfileWorkspace

    responses = iter([401, 401, 403, 429, 503, 200])

    def profile(request):
        assert request.url.path == "/api/user/profile"
        return httpx.Response(next(responses), json={"id": "42", "username": "demo"})

    monkeypatch.setattr(
        "torrentlinker.net.client",
        lambda **kw: httpx.Client(transport=httpx.MockTransport(profile)),
    )
    reports = []
    monkeypatch.setattr(
        "torrentlinker.gui.crash_reports.offer_report", lambda error, **kw: reports.append(error)
    )
    workspace = ProfileWorkspace(tmp_path)
    done, errors = [], []

    def refresh():
        return workspace.refresh("https://tracker.test/api/torznab", "K")

    for count, reason in enumerate(
        ["unauthorized", "unauthorized", "missing-scope", "rate-limited", "failed"], 1
    ):
        run_in_background(refresh, done.append, errors.append)
        qtbot.waitUntil(lambda count=count: len(errors) == count)
        assert workspace.state()["error"] == reason

    run_in_background(refresh, done.append, errors.append)
    qtbot.waitUntil(lambda: bool(done))
    assert workspace.state()["api"]["username"] == "demo"
    assert workspace.state()["error"] is None
    assert not reports

    def defect():
        raise RuntimeError("unexpected worker defect")

    run_in_background(defect, done.append, errors.append)
    qtbot.waitUntil(lambda: len(reports) == 1)
    assert reports == [errors[-1]]


def test_trace_drops_private_messages_paths_names_hashes_and_source(monkeypatch):
    secret = (
        "PrivatePerson /home/PrivatePerson/film c411 https://private.test/?key=secret " + "a" * 40
    )
    source = str(crash_reports.ROOT / "web" / "app.py")
    try:
        exec(compile("raise RuntimeError(private)", source, "exec"), {"private": secret})
    except RuntimeError as error:
        draft = crash_reports.exception_draft(error)
    assert "web/app.py:1" in draft["body"]
    assert "PrivatePerson" not in json.dumps(draft)
    for private in ["c411", "private.test", "secret", "a" * 40, "/home/", "raise RuntimeError"]:
        assert private not in json.dumps(draft)
    parsed = urlsplit(draft["url"])
    assert parsed.netloc == "github.com"
    assert parsed.path == "/TorrentLinker/TorrentLinker/issues/new"
    assert parse_qs(parsed.query)["body"] == [draft["body"]]
    assert "OS:" in draft["body"] and "TorrentLinker:" in draft["body"]


def test_packaging_smoke_rejects_a_draft_without_a_shipped_frame(monkeypatch):
    from torrentlinker.app import _check_crash_draft

    _check_crash_draft()
    monkeypatch.setattr(crash_reports, "exception_draft", lambda error: {"body": "No frames."})
    with pytest.raises(AssertionError, match="Missing sanitized application frame"):
        _check_crash_draft()


def test_frozen_trace_uses_only_source_names_listed_in_the_shipped_wheel(monkeypatch, tmp_path):
    dist = tmp_path / "torrentlinker-1.0.dist-info"
    dist.mkdir()
    (dist / "METADATA").write_text("Name: torrentlinker\nVersion: 1.0\n")
    (dist / "RECORD").write_text("torrentlinker/gui/tasks.py,,\ntorrentlinker/c411.py,,\n")
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.setattr(sys, "frozen", True, raising=False)

    def frame(filename):
        try:
            exec(compile("raise RuntimeError('private message')", filename, "exec"), {})
        except RuntimeError as error:
            return crash_reports.exception_draft(error)["body"]

    for filename in ("torrentlinker/gui/tasks.py", r"torrentlinker\gui\tasks.py"):
        body = frame(filename)
        assert "gui/tasks.py:1" in body
        assert "private message" not in body
    assert "[private module]:1" in frame("torrentlinker/c411.py")
    for filename in (
        "torrentlinker/private_movie.py",
        "/home/Private/torrentlinker/gui/tasks.py",
        "torrentlinker/../torrentlinker/gui/tasks.py",
    ):
        assert "No application frames available." in frame(filename)


def test_the_web_app_offers_no_crash_report(tmp_path):
    config, setup, _, _ = prepared(tmp_path)
    app = create_app(
        config, password="test-password-long", service_override=setup, monitor_verifications=False
    )

    @app.get("/api/test-crash")
    def crash():
        raise RuntimeError("private URL and account name")

    with TestClient(app, raise_server_exceptions=False) as browser:
        login(browser)
        response = browser.get("/api/test-crash")
        assert response.status_code == 502
        assert "report" not in response.json()
        assert browser.post("/api/crash-report", json={"stack": "x"}).status_code == 404


def test_a_failed_job_carries_no_crash_report(tmp_path):
    jobs = Jobs(tmp_path)
    try:

        def work(stop, report):
            raise RuntimeError("private-user and password")

        identifier = jobs.submit("refresh", work)
        jobs.executor.shutdown(wait=True)
        jobs.interactive_executor.shutdown(wait=True)
        result = jobs.get(identifier)
        assert result["status"] == "failed"
        assert "report" not in result
        assert not crash_reports.unexpected(ValueError("bad input"))
        assert not crash_reports.unexpected(OSError("network"))
    finally:
        jobs.close()
