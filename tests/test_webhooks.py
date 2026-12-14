"""Webhook notifications (#265). Posts only go to a stub HTTP server on 127.0.0.1."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from torrentlinker.member_notifications import Notifications
from torrentlinker.webhooks import Webhooks, category_of, masked


class Stub:
    """A local receiver: it records each request and answers with the next scripted status."""

    def __init__(self, statuses=()):
        self.requests: list[dict] = []
        self.statuses = list(statuses)
        stub = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
                stub.requests.append(
                    {"path": self.path, "body": body, "headers": dict(self.headers.items())}
                )
                self.send_response(stub.statuses.pop(0) if stub.statuses else 200)
                self.end_headers()

            def log_message(self, *args):
                pass

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}/hook/SECRET-TOKEN?token=abc123"

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class Secrets:
    def __init__(self):
        self.values: dict[str, str] = {}

    def get(self, name):
        return self.values.get(name, "")

    def update(self, values):
        self.values.update(values)


@pytest.fixture
def stub():
    s = Stub()
    yield s
    s.close()


@pytest.fixture
def hooks(tmp_path: Path):
    h = Webhooks(tmp_path, Secrets(), backoff=0.0)
    yield h
    h.close()


def test_a_test_notice_reaches_the_url_in_each_format(hooks, stub):
    seen = {}
    for fmt in ("json", "discord", "ntfy", "gotify"):
        hook = hooks.add(fmt, stub.url, fmt, ["failures"])
        assert hooks.test(hook["id"]) == {"ok": True, "error": ""}
        seen[fmt] = stub.requests[-1]
    assert all(r["path"].startswith("/hook/SECRET-TOKEN") for r in seen.values())
    assert json.loads(seen["json"]["body"])["title"] == "TorrentLinker"
    assert "content" in json.loads(seen["discord"]["body"])
    assert json.loads(seen["gotify"]["body"])["message"]
    assert seen["ntfy"]["body"] == b"Notification de test."
    assert seen["ntfy"]["headers"]["Title"].startswith("=?UTF-8?B?")


def test_the_url_is_stored_with_the_credentials_and_never_shown_in_full(hooks, stub):
    hook = hooks.add("Discord", stub.url, "discord", ["downloads"])
    assert hooks.secrets.get(f"webhook:{hook['id']}") == stub.url
    shown = json.dumps(hooks.listing())
    assert "SECRET-TOKEN" not in shown and "abc123" not in shown
    assert hooks.listing()[0]["url"] == masked(stub.url) == "http://127.0.0.1/…"
    assert "SECRET-TOKEN" not in (hooks._file.read_text())  # nor in the configuration file
    hooks.update(hook["id"], "Renamed", "", "discord", ["downloads"])  # no URL: it is kept
    assert hooks.secrets.get(f"webhook:{hook['id']}") == stub.url


def test_a_hook_receives_only_the_categories_it_chose(hooks, stub):
    hooks.add("a", stub.url, "json", ["downloads"])
    assert hooks.notify("requests", "Demande", "") == 0
    assert hooks.notify("downloads", "Film", "fini") == 1
    hooks.deliver()
    assert [json.loads(r["body"])["title"] for r in stub.requests] == ["Film"]


def test_a_failed_delivery_is_retried_then_reported_never_dropped(tmp_path):
    stub = Stub(statuses=[500, 500, 500, 500, 500])
    hooks = Webhooks(tmp_path, Secrets(), backoff=0.0)
    try:
        hooks.add("a", stub.url, "json", ["failures"])
        hooks.notify("failures", "Disque plein", "")
        for _ in range(6):
            hooks.deliver()
        assert len(stub.requests) == 4  # the first try and three retries, then it stops
        (failure,) = hooks.failures()
        assert failure["title"] == "Disque plein" and failure["attempts"] == 4
        assert "500" in failure["error"] and "SECRET-TOKEN" not in failure["error"]
        assert hooks.listing()[0]["failed"] == 1
    finally:
        hooks.close()
        stub.close()


def test_a_delivery_that_succeeds_on_a_retry_is_not_reported(tmp_path):
    stub = Stub(statuses=[503])
    hooks = Webhooks(tmp_path, Secrets(), backoff=0.0)
    try:
        hooks.add("a", stub.url, "json", ["downloads"])
        hooks.notify("downloads", "Film", "")
        hooks.deliver()
        hooks.deliver()
        assert len(stub.requests) == 2 and hooks.failures() == []
    finally:
        hooks.close()
        stub.close()


def test_a_retry_waits_for_its_backoff(tmp_path):
    stub = Stub(statuses=[500])
    hooks = Webhooks(tmp_path, Secrets(), backoff=3600.0)
    try:
        hooks.add("a", stub.url, "json", ["downloads"])
        hooks.notify("downloads", "Film", "")
        assert hooks.deliver() == 1 and hooks.deliver() == 0
    finally:
        hooks.close()
        stub.close()


def test_a_dead_receiver_is_reported_by_the_test_without_the_url(hooks):
    hook = hooks.add("a", "http://127.0.0.1:9/secret-path", "json", ["failures"])
    result = hooks.test(hook["id"])
    assert result["ok"] is False and "secret-path" not in result["error"]


def test_an_address_must_be_http_or_https(hooks):
    for bad in ("", "ftp://host/x", "not a url", "http://"):
        with pytest.raises(ValueError):
            hooks.add("a", bad, "json", [])
    with pytest.raises(ValueError):
        hooks.add("a", "http://host/x", "slack", [])
    with pytest.raises(ValueError):
        hooks.add("a", "http://host/x", "json", ["everything"])


def test_app_notices_map_to_categories():
    assert category_of("available") == "requests" and category_of("cross-added") == "cross-seed"
    assert category_of("cross-failed") == "failures" and category_of("screen") == ""


def test_only_the_owners_notices_reach_the_webhooks_and_members_keep_their_channels(tmp_path, stub):
    from types import SimpleNamespace

    from torrentlinker.accounts import OWNER, Accounts, Permission
    from torrentlinker.member_requests import Requests

    accounts = Accounts(tmp_path)
    hooks = Webhooks(tmp_path, Secrets(), backoff=0.0)
    try:
        hooks.add("a", stub.url, "json", ["requests", "cross-seed", "failures"])
        approval = SimpleNamespace(refresh=lambda r: None, margin=lambda p: {})
        notices = Notifications(accounts, Secrets(), Requests(accounts), approval)
        notices.owner_hook = hooks.notice
        anna = accounts.create("Anna", "anna", {Permission.REQUEST}, password="a-long-password-1")
        notices.emit(anna, "available", "Dune", "Disponible")
        notices.emit(OWNER, "cross-added", "Alien", "Ajouté", dedup="x1")
        hooks.deliver()
        assert [json.loads(r["body"])["title"] for r in stub.requests] == ["Alien"]
        assert notices.listing(anna)["notices"][0]["title"] == "Dune"  # her own channel
    finally:
        hooks.close()
        accounts.close()


def test_the_api_adds_lists_tests_and_removes_a_webhook(tmp_path, stub):
    from torrentlinker.web.app import create_app

    app = create_app(
        tmp_path / "config", password="test-password-long", monitor_verifications=False
    )
    with TestClient(app) as browser:
        browser.headers["X-TorrentLinker"] = "1"
        assert browser.post("/api/login", json={"password": "test-password-long"}).is_success
        made = browser.post(
            "/api/webhooks",
            json={"name": "ntfy", "url": stub.url, "format": "ntfy", "categories": ["failures"]},
        )
        legacy = browser.post("/api/webhooks", json={"url": stub.url}).json()
        defaults = ["downloads", "requests", "cross-seed", "failures"]
        assert legacy["categories"] == defaults
        subscribed = browser.put(
            f"/api/webhooks/{made.json()['id']}",
            json={"format": "ntfy", "categories": ["failures", "c411-replacements"]},
        )
        assert subscribed.json()["categories"] == ["failures", "c411-replacements"]
        hooks = browser.get("/api/webhooks").json()["webhooks"]
        assert next(hook for hook in hooks if hook["id"] == legacy["id"])["categories"] == defaults
        assert browser.delete(f"/api/webhooks/{legacy['id']}").is_success
        assert made.status_code == 201 and "SECRET-TOKEN" not in made.text
        hook_id = made.json()["id"]
        assert "SECRET-TOKEN" not in browser.get("/api/webhooks").text
        assert browser.post(f"/api/webhooks/{hook_id}/test").json()["ok"] is True
        assert len(stub.requests) == 1
        assert browser.post("/api/webhooks", json={"url": "nope"}).status_code == 400
        assert browser.get("/api/webhooks/failures").json() == {"failures": []}
        assert browser.delete(f"/api/webhooks/{hook_id}").json() == {"ok": True}
        assert browser.get("/api/webhooks").json()["webhooks"] == []


def test_replacement_hook_starts_at_opt_in_and_resumes_once_per_batch(tmp_path, stub):
    from tests.test_c411_replacements import FULL_DELETED, FULL_SUPERSEDED
    from torrentlinker.c411_replacements import parse
    from torrentlinker.store import Store

    store = Store(tmp_path / "catalogue.sqlite")
    secrets = Secrets()
    removed = parse(FULL_DELETED)
    superseded = parse(FULL_SUPERSEDED)
    assert removed is not None and superseded is not None
    hooks = Webhooks(tmp_path, secrets, replacement_store=store)
    try:
        # A newly configured receiver must never get the owner's historical notifications.
        store.save_c411_notifications("42", 1, [removed])
        entry = hooks.add("Owners", stub.url, "json", ["downloads"])
        hooks.update(entry["id"], "Owners", "", "json", ["c411-replacements"])
        store.save_c411_notifications("42", 2, [{**removed, "id": "fresh"}, superseded])
        hooks.close()
        hooks = Webhooks(tmp_path, secrets, replacement_store=store)
        assert hooks.deliver() == 1
        assert hooks.deliver() == 0
        body = json.loads(stub.requests[0]["body"])
        assert body["category"] == "c411-replacements"
        assert body["message"] == "1 torrent retiré · 1 nouvelle version"
        assert set(body) == {"category", "time", "title", "message"}
        assert "infohash" not in str(body) and str(removed["infohash"]) not in str(body)
        hooks.update(entry["id"], "Owners", "", "json", ["downloads"])
        store.save_c411_notifications("42", 3, [{**superseded, "id": "while-off"}])
        hooks.update(entry["id"], "Owners", "", "json", ["c411-replacements"])
        assert hooks.deliver() == 0
    finally:
        hooks.close()
        store._db.close()
