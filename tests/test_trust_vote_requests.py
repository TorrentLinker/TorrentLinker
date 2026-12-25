"""Owner approves the named c411 decisions in an MCP proposal, even with an execute grant."""

from pathlib import Path
from types import SimpleNamespace

from fastapi.testclient import TestClient

from tests.test_agent_access import call
from tests.test_web_jobs import finished, login
from tests.test_web_profile import prepared_setup
from torrentlinker.domain import Torrent
from torrentlinker.web.app import create_app
from torrentlinker.web.setup import Setup


def test_mcp_lists_only_seeding_c411_and_binds_an_owner_review(tmp_path, monkeypatch):
    setup = prepared_setup(tmp_path, monkeypatch)
    workspace = setup.profile_workspace()
    workspace.refresh(setup.settings.indexer.url, "fake-key")

    def torrent(c, title, state="uploading", tracker="https://c411.org/announce"):
        return Torrent(
            c * 40, title, Path("/local"), state=state, tracker=tracker, seeding_time=30 * 86400
        )

    found = [
        torrent("a", "One"),
        torrent("b", "Two"),
        torrent("c", "Stopped", "pausedUP"),
        torrent("d", "Foreign", tracker="https://example.net/announce"),
    ]
    monkeypatch.setattr(Setup, "client", lambda self: SimpleNamespace(torrents=lambda **kw: found))
    app = create_app(
        tmp_path,
        password="test-password-long",
        service_override=setup,
        members_enabled=True,
        monitor_verifications=False,
    )
    with TestClient(app) as browser:
        login(browser)
        grant = browser.post(
            "/api/agents",
            json={
                "name": "Helper",
                "clients": ["default"],
                "mode": "execute",
                "permissions": ["queue"],
                "read_profile": True,
            },
        ).json()
        token = grant["token"]
        browser.put("/api/agents", json={"enabled": True})

        def tool(name, args=None):
            return call(browser, token, name, args)["structuredContent"]

        def items():
            return workspace.community.state("42")["items"]

        before = workspace.community.demand("42")
        candidates = tool("list_trust_vote_candidates")
        assert [(row["title"], row["state"]) for row in candidates["rows"]] == [
            ("One", "new"),
            ("Two", "new"),
        ]
        assert workspace.community.demand("42") == before and not items()
        decision = {
            "request_id": "choose-books",
            "hashes": ["b" * 40, "a" * 40],
            "vote": "disapprove",
            "reason": "Playback freezes midway.",
        }
        proposal = tool("request_trust_votes", decision)
        assert proposal["status"] == "pending" and not items()
        assert tool("request_trust_votes", decision)["id"] == proposal["id"]
        url = "/api/agents/proposals/" + proposal["id"]
        review = browser.get(url + "/review").json()
        assert [row["title"] for row in review["torrents"]] == ["Two", "One"]
        assert review["vote"] == "disapprove" and review["reason"] == decision["reason"]
        assert not items()
        assert browser.post(url + "/reject").is_success and not items()
        proposal = tool("request_trust_votes", {**decision, "request_id": "confirmed"})
        result = browser.post("/api/agents/proposals/" + proposal["id"] + "/approve")
        assert result.is_success, result.text
        assert finished(browser, result.json()["job_id"])["status"] == "completed"
        assert [(row["title"], row["vote"], row["state"]) for row in items()] == [
            ("Two", "disapprove", "queued"),
            ("One", "disapprove", "queued"),
        ]
        duplicate = tool(
            "request_trust_votes", {**decision, "hashes": ["f" * 40], "request_id": "unknown"}
        )
        assert "error" in duplicate


def test_owner_reviews_selected_discovered_torrents_and_members_cannot_queue(tmp_path, monkeypatch):
    from tests.test_community import H, observation
    from tests.test_members_signin import PASSWORD, member
    from torrentlinker.accounts import Permission

    setup = prepared_setup(tmp_path, monkeypatch)
    workspace = setup.profile_workspace()
    workspace.refresh(setup.settings.indexer.url, "fake-key")
    workspace.community.observe("42", observation())
    monkeypatch.setattr(Setup, "client", lambda self: SimpleNamespace(torrents=lambda **kw: []))
    app = create_app(
        tmp_path,
        password="test-password-long",
        service_override=setup,
        members_enabled=True,
        monitor_verifications=False,
    )
    member(app, "pat", Permission.MUSIC)
    with TestClient(app) as browser:
        login(browser)
        selection = {"hashes": [H], "vote": "approve"}
        preview = browser.post("/api/community/review-votes", json=selection).json()
        assert preview["rows"][0]["title"] == "Sample" and not preview["rows"][0]["seeding"]
        assert not workspace.community.state("42")["items"]
        browser.cookies.clear()
        assert browser.post("/api/login", json={"login": "pat", "password": PASSWORD}).is_success
        assert browser.post("/api/community/queue-votes", json=preview).status_code == 403
        assert browser.get("/api/community/vote-candidates").status_code == 403
        assert not workspace.community.state("42")["items"]
        login(browser)
        altered = {**preview, "account": "a-different-profile"}
        assert browser.post("/api/community/queue-votes", json=altered).status_code == 409
        assert not workspace.community.state("42")["items"]
        response = browser.post("/api/community/queue-votes", json=preview)
        assert response.is_success and response.json()["queued"] == 1
        again = browser.post("/api/community/queue-votes", json=preview).json()
        assert (again["queued"], again["not_queued"][0]["reason"]) == (0, "already_queued")


def test_with_members_on_the_candidates_need_the_profile_grant_and_a_client(tmp_path, monkeypatch):
    setup = prepared_setup(tmp_path, monkeypatch)
    app = create_app(
        tmp_path,
        password="test-password-long",
        service_override=setup,
        members_enabled=True,
        monitor_verifications=False,
    )
    with TestClient(app) as browser:
        login(browser)
        browser.put("/api/agents", json={"enabled": True})
        body = {"name": "Helper", "clients": ["default"]}
        token = browser.post("/api/agents", json=body).json()["token"]
        refused = call(browser, token, "list_trust_vote_candidates")["structuredContent"]
        assert "Profile" in refused["error"] and "rows" not in refused
        token = browser.post("/api/agents", json={**body, "read_profile": True}).json()["token"]
        access = app.state.agent_service.access
        grant = access.grant
        monkeypatch.setattr(
            access, "grant", lambda actor: grant(actor).model_copy(update={"clients": []})
        )
        asked = call(
            browser,
            token,
            "request_trust_votes",
            {"request_id": "x", "hashes": ["a" * 40], "vote": "approve"},
        )["structuredContent"]
        assert "client" in asked["error"].lower()
