"""The c411 replacements list over the Web API and MCP (#322): the same items, in the same order.

c411 and the browser companion are stubbed; the clients are fakes."""

from pathlib import Path

from fastapi.testclient import TestClient

from tests.fake_qbit import FakeQbit
from tests.test_agent_access import call, rpc
from tests.test_c411_replacements import FULL_DELETED, FULL_SUPERSEDED, Session, deleted, h
from tests.test_web_jobs import login
from torrentlinker.domain import Torrent
from torrentlinker.web.app import create_app


class Client(FakeQbit):
    def check(self):
        return "fake"

    def folder_settings(self):
        return []


def served(tmp_path, notifications, members=False):
    fake = Client(
        by_hash={
            h("a"): Torrent(h("a"), "Dune.Part.Two.2024.2160p.VFF.WEB-DL.x265-LIB", Path("/data")),
            h("c"): Torrent(h("c"), "Old name", Path("/data")),
            h("z"): Torrent(h("z"), "Untouched", Path("/data")),
        }
    )
    app = create_app(
        tmp_path,
        password="test-password-long",
        connector=lambda *args: fake,
        members_enabled=members,
    )
    workspace = app.state.agent_service.torrents_workspace
    workspace.session = Session([notifications])
    return app, workspace


def post(browser, action, **body):
    return browser.post("/api/torrents/workspace", json={"action": action, "body": body})


def test_the_web_api_reads_on_refresh_only_and_lists_the_items_in_order(tmp_path):
    app, workspace = served(tmp_path, [FULL_SUPERSEDED, FULL_DELETED, deleted(103, h("9"))])
    with TestClient(app) as browser:
        login(browser)
        browser.post(
            "/api/setup/client", json={"client": "qbittorrent", "host": "https://b.example"}
        )
        first = post(browser, "replacements", client_id="default").json()
        assert first["items"] == [] and first["read_at"] == 0 and workspace.session.reads == []
        refreshed = post(browser, "replacement-refresh", client_id="default").json()
        assert [i["infohash"] for i in refreshed["items"]] == [h("a"), h("c")]
        assert refreshed["count"] == 2 and refreshed["unmatched"] == 1
        assert refreshed["new"] == 3  # the toast says how many were new
        assert (
            post(browser, "replacements", client_id="default").json()["items"] == refreshed["items"]
        )
        assert post(browser, "replacements", client_id="nowhere").json()["items"] == []
        assert len(workspace.session.reads) == 1
        assert all(p.startswith("/api/notifications?") for p in workspace.session.reads)


def test_an_agent_lists_the_same_items_and_cannot_change_anything(tmp_path):
    app, workspace = served(tmp_path, [FULL_DELETED, FULL_SUPERSEDED])
    with TestClient(app) as browser:
        login(browser)
        browser.post(
            "/api/setup/client", json={"client": "qbittorrent", "host": "https://b.example"}
        )
        grant = browser.post("/api/agents", json={"name": "Helper", "clients": ["default"]}).json()
        token = grant["token"]
        browser.put("/api/agents", json={"enabled": True})
        names = {t["name"]: t for t in rpc(browser, token, "tools/list").json()["result"]["tools"]}
        assert names["list_c411_replacements"]["annotations"]["readOnlyHint"] is True
        refreshed = post(browser, "replacement-refresh", client_id="default").json()
        seen = call(browser, token, "list_c411_replacements")["structuredContent"]
        assert seen["items"] == refreshed["items"]
        assert seen["count"] == 2
        assert seen["read_at"] == refreshed["read_at"] and seen["companion"] is True
        assert (
            "error"
            in call(browser, token, "list_c411_replacements", {"client_id": "other"})[
                "structuredContent"
            ]
        )
        assert len(workspace.session.reads) == 1  # reading the list never called c411


def test_with_members_on_the_replacements_need_the_profile_grant(tmp_path):
    app, _ = served(tmp_path, [FULL_DELETED, FULL_SUPERSEDED], members=True)
    with TestClient(app) as browser:
        login(browser)
        browser.post(
            "/api/setup/client", json={"client": "qbittorrent", "host": "https://b.example"}
        )
        browser.put("/api/agents", json={"enabled": True})
        body = {"name": "Helper", "clients": ["default"]}
        token = browser.post("/api/agents", json=body).json()["token"]
        post(browser, "replacement-refresh", client_id="default")
        refused = call(browser, token, "list_c411_replacements")["structuredContent"]
        assert "Profile" in refused["error"] and "items" not in refused
        token = browser.post("/api/agents", json={**body, "read_profile": True}).json()["token"]
        assert call(browser, token, "list_c411_replacements")["structuredContent"]["count"] == 2
