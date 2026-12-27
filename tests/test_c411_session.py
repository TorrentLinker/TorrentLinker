"""The c411 session TorrentLinker holds itself, against a fake c411: nothing leaves the machine."""

import json
import re
import secrets
import time
from copy import deepcopy

import httpx
import pytest
from fastapi.testclient import TestClient

from tests.test_companion_downloads import pair
from tests.test_web_jobs import login
from tests.test_web_profile import OWNER, prepared, snapshot
from tests.torrents import make_torrent
from torrentlinker import c411_session as module
from torrentlinker.c411_session import C411Session, Site, SiteError
from torrentlinker.community import DEFAULTS
from torrentlinker.companion_downloads import SessionFetchError
from torrentlinker.torrent_meta import read_torrent

H = "a" * 40
COOKIE = "sess-0123456789"


class FakeSite:
    """The pages the session uses. `answers` replaces one: a response or an exception."""

    def __init__(self):
        self.account, self.token, self.session = 42, "tok&en", COOKIE
        self.requests: list[httpx.Request] = []
        self.answers: dict[str, object] = {}
        self.sent: list[tuple[str, dict]] = []
        self.proposal = None
        self.torrents: dict[str, bytes] = {}
        rule = {"audience": "all", "today": 0, "dailyLimit": 5, "cooldownSec": 30}
        self.pages = {
            "/api/profile/detailed-stats": {
                "stats": {**snapshot()["details"], "email": "private@example.org"}
            },
            "/api/profile/active-seeds": {
                "data": [{"infoHash": H, "name": "Sample", "path": "/private"}],
                "meta": {"total": 30, "totalPages": 2},
            },
            "/api/tokens/history": {
                "history": [{"createdAt": "2026-12-01T00:00:00Z", "delta": 5, "reason": "private"}],
                "total": 1,
            },
            "/api/ic/actions-catalog": {
                "entries": [
                    {**rule, "actionType": t}
                    for t in ("comment_post", "trust_vote", "shout_message")
                ]
            },
            "/api/ic/recent-actions": {"actions": [], "nextCursor": None},
            "/api/messages/channels": {
                "data": [
                    {"id": 1, "name": "Général", "isDefault": True, "canWrite": True},
                    {"id": 7, "name": "Autre classe", "classSlug": "reuploader", "canWrite": True},
                ]
            },
            "/api/messages/channels/1/slow-mode-status": {"canSend": True},
            "/api/messages/channels/1": {"messages": []},
            f"/api/torrents/{H}": {
                "infoHash": H,
                "trust": {"canVote": True},
                "commentAccess": {"canComment": True},
            },
            f"/api/torrents/{H}/comments": {"data": [], "meta": {"totalPages": 1}},
        }

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path = request.url.path
        assert request.url.host == "c411.org" and request.url.scheme == "https"
        if path in self.answers:
            answer = self.answers[path]
            if callable(answer):
                answer = answer(request)
            if isinstance(answer, Exception):
                raise answer
            if answer is not None:
                return answer
        if f"__Host-c411_session={self.session}" not in request.headers.get("cookie", ""):
            return httpx.Response(401, json={"error": True})
        if request.method == "POST":
            assert request.headers["csrf-token"] == self.token
            self.sent.append((path, json.loads(request.content)))
            if path.endswith("/fill"):
                self.proposal = {
                    "status": "pending",
                    "torrentHash": H,
                    "validationDeadline": "2027-01-01T00:00:00Z",
                }
                return httpx.Response(200, json={"success": True})
            if path.endswith("trust-vote"):
                return httpx.Response(200, json={"trust": {"score": 1, "status": "ok"}})
            return httpx.Response(200, json={"comment": {"id": 99}, "messageId": 98})
        if path == "/":
            page = '<html><meta charset="utf-8"><meta name="csrf-token" content="tok&amp;en">'
            return httpx.Response(200, text=page)
        if path == "/api/user/profile":
            return httpx.Response(
                200,
                json={
                    "id": self.account,
                    "username": "Demo account",
                    "zen": {"balance": 5},
                    "class": {"slug": "tanker"},
                    "level": {"level": 3},
                },
            )
        if path == "/api/requests/5":
            request_ = {"id": 5, "status": "open"}
            return httpx.Response(200, json={"request": request_, "proposal": self.proposal})
        found = re.fullmatch(r"/api/torrents/([a-f0-9]{40})/download", path)
        if found:
            raw = self.torrents.get(found[1])
            if raw is None:
                return httpx.Response(404)
            kind = {"content-type": "application/x-bittorrent"}
            return httpx.Response(200, content=raw, headers=kind)
        if path in self.pages:
            return httpx.Response(200, json=self.pages[path])
        return httpx.Response(404)


@pytest.fixture
def site():
    return FakeSite()


@pytest.fixture
def ready(tmp_path, monkeypatch, site):
    """An app whose API profile is read, not signed in to c411 yet."""
    app, setup = prepared(tmp_path, monkeypatch)
    workspace = setup.profile_workspace()
    workspace.refresh(setup.settings.indexer.url, "fake-key")
    workspace.session = C411Session(workspace, setup.secrets, httpx.MockTransport(site))
    return app, setup, workspace


@pytest.fixture
def signed(ready):
    _, _, workspace = ready
    workspace.session.sign_in(COOKIE, "csrf-1")
    return workspace


def quiet(session):
    """Leave only queued work: the two-minute reads are tested on their own."""
    session._due = dict.fromkeys(session._due, float("inf"))


def test_sign_in_keeps_the_cookies_encrypted_and_never_shows_them(ready, tmp_path):
    app, setup, workspace = ready
    assert workspace.session.state()["state"] == "off" and not workspace.linked
    state = workspace.session.sign_in(COOKIE, "csrf-1", time.time() + 3 * 86400)
    assert state["state"] == "on" and state["username"] == "Demo account"
    assert state["ends"] == pytest.approx(time.time() + 3 * 86400, abs=5)
    for file in tmp_path.iterdir():
        if file.is_file():
            assert COOKIE.encode() not in file.read_bytes(), file.name
    assert COOKIE not in json.dumps(workspace.state())
    assert setup.secrets.redact("sent " + COOKIE) == "sent [secret]"
    # The next start finds it again.
    again = C411Session(workspace, setup.secrets)
    assert again.active


def test_another_account_or_an_unconfirmed_session_is_not_kept(ready, site):
    _, setup, workspace = ready
    site.account = 43
    with pytest.raises(ValueError, match="Different c411 account"):
        workspace.session.sign_in(COOKIE)
    with pytest.raises(ValueError, match="not complete yet"):
        workspace.session.sign_in("another-session")
    with pytest.raises(ValueError, match="did not open"):
        workspace.session.sign_in("a; __csrf=injected")
    assert not workspace.linked and not setup.secrets.get("c411-session")


def test_the_lifetime_never_exceeds_seven_days(ready):
    state = ready[2].session.sign_in(COOKIE, "", time.time() + 90 * 86400)
    assert state["ends"] <= time.time() + 7 * 86400


@pytest.mark.parametrize("status", [401, 403])
def test_a_session_waiting_for_its_2fa_code_is_told_apart_and_can_be_tried_again(
    ready, site, status
):
    _, _, workspace = ready
    site.answers["/api/user/profile"] = httpx.Response(status, json={"message": "2FA"})
    with pytest.raises(module.NotSignedIn, match="not complete yet"):
        workspace.session.sign_in(COOKIE)
    assert not workspace.session.active
    site.answers["/api/user/profile"] = httpx.Response(500)
    with pytest.raises(module.NotConfirmed) as failed:
        workspace.session.sign_in(COOKIE)
    assert not isinstance(failed.value, module.NotSignedIn)
    del site.answers["/api/user/profile"]
    assert workspace.session.sign_in(COOKIE)["state"] == "on"


def test_figures_arrive_as_the_extension_sent_them(signed):
    signed.session.step()
    sent = signed.state()["companion"]
    assert sent["details"] == snapshot()["details"]
    assert sent["activeSeeds"] == {"total": 30} and sent["profile"]["level"] == 3
    assert "private" not in json.dumps(signed.data)
    assert signed.state()["paired"] is True and signed.state()["extension_paired"] is False


def test_only_fixed_routes_are_ever_asked(signed, site):
    with Site({}, httpx.MockTransport(site)) as page:
        for path in (
            "https://evil.example/",
            "//evil.example/",
            "/api/user/settings",
            "/api/torrents/../user/keys",
            f"/api/torrents/{H}/download?x=1",
        ):
            with pytest.raises(SiteError, match="origin"):
                page.get(path)
        for path in ("/api/user/profile", "/logout", f"/api/torrents/{H}/download"):
            with pytest.raises(SiteError, match="origin"):
                page.post(path, {}, "t")
    assert len(site.requests) == 1  # the sign-in's


def test_a_redirect_never_carries_the_cookies_away(signed, site):
    away = {"location": "https://evil.example/"}
    site.answers["/api/user/profile"] = httpx.Response(302, headers=away)
    signed.session.step()  # FakeSite refuses any other host
    assert signed.session.active


def test_descriptors_reach_their_caller(signed, site, tmp_path):
    (tmp_path / "one").write_text("a test file")
    raw = make_torrent(tmp_path / "one")
    infohash = read_torrent(raw).infohash
    site.torrents[infohash] = raw
    quiet(signed.session)
    signed.session.step()
    signed.set_session_downloads(True)
    kept = signed.downloads.submit(infohash, "one", "app", keep=True)
    gone = signed.downloads.submit("b" * 40, "two", "app", keep=True)
    signed.session.step()
    assert signed.downloads.get(kept["id"], "app")["status"] == "complete"
    assert signed.downloads.take(kept["id"]) == raw
    missing = signed.downloads.get(gone["id"], "app")
    assert missing["status"] == "failed" and missing["http_status"] == 404
    assert not signed.downloads.blocked


def test_three_stalled_downloads_stop_the_batch(signed, site):
    hashes = [f"{n:040x}" for n in range(1, 8)]
    for h in hashes:
        site.answers[f"/api/torrents/{h}/download"] = httpx.ReadTimeout("slow")
    with signed.session._site() as page:
        commands = [{"id": h, "infohash": h} for h in hashes]
        results = module.descriptors(page, "42", commands, 1)
    assert [r["reason"] for r in results] == ["timeout"] * 3 + ["stopped"] * 4


def test_a_page_is_read_through_the_session(signed, site):
    path = "/api/requests?status=open&sort=newest&limit=100&page=1"
    headers = {"x-ratelimit-remaining": "3", "x-ratelimit-reset": str(time.time() + 40)}
    site.answers["/api/requests"] = httpx.Response(200, json={"data": []}, headers=headers)
    quiet(signed.session)
    signed.session.step()
    job = signed.downloads.submit_read(path)
    signed.session.step()
    assert signed.downloads.take_json(job["id"]) == {"data": []}
    assert 30 < signed.downloads.state()["retry_after"] <= 41  # c411's own window
    with pytest.raises(SessionFetchError):
        signed.read_json("/api/user/settings")


def fill(workspace):
    quiet(workspace.session)
    workspace.session.step()
    job = workspace.downloads.submit_fill(5, H)
    workspace.session.step()
    return workspace.downloads.get(job["id"], "app")


def test_a_proposal_is_sent_once_and_confirmed_by_c411(signed, site):
    done = fill(signed)
    assert done["outcome"] == "proposed" and done["deadline"] == 1798761600
    assert site.sent == [("/api/requests/5/fill", {"torrentHash": H})]
    # c411 now holds a proposal: a second one is refused before anything is sent.
    assert fill(signed)["reason"] == "closed"
    assert len(site.sent) == 1


def test_a_proposal_without_an_answer_is_uncertain_and_not_repeated(signed, site):
    site.answers["/api/requests/5/fill"] = httpx.ReadTimeout("lost")
    done = fill(signed)
    assert done["outcome"] == "uncertain"
    signed.session.step()
    assert sum(r.method == "POST" for r in site.requests) == 1


def queue_action(workspace, kind="comment", subject=H, content="Merci pour ce partage très utile"):
    community = workspace.community
    community.settings("42", {**deepcopy(DEFAULTS), "enabled": True})
    draft = {"kind": kind, "subject": subject, "content": content, "vote": "approve"}
    if kind == "chat":
        workspace.session.step()  # the channels must be known first
        workspace.session._due["community"] = 0
    identifier = community.save("42", draft)
    item = next(i for i in community.state("42")["items"] if i["id"] == identifier)
    community.control("42", identifier, "queue", item["revision"])
    return lambda: next(i for i in community.state("42")["items"] if i["id"] == identifier)


@pytest.mark.parametrize(
    "kind,subject,path,body",
    [
        ("comment", H, f"/api/torrents/{H}/comments", {"content": "Merci pour ce partage"}),
        ("vote", H, f"/api/torrents/{H}/trust-vote", {"vote": "approve", "reason": "Merci"}),
        ("chat", "1", "/api/messages/channels/1/messages", {"content": "Bonne soirée à tous ici"}),
    ],
)  # fmt: skip
def test_comments_votes_and_messages_leave_once(signed, site, kind, subject, path, body):
    item = queue_action(signed, kind, subject, body.get("content") or body["reason"])
    signed.session.step()
    assert item()["state"] == "posted"
    signed.session._due["community"] = 0
    signed.session.step()
    assert site.sent == [(path, body)]


def test_an_action_without_an_answer_is_uncertain_and_not_repeated(signed, site):
    site.answers[f"/api/torrents/{H}/comments"] = lambda r: (
        httpx.ReadTimeout("lost") if r.method == "POST" else None
    )
    item = queue_action(signed)
    for _ in range(3):
        signed.session._due["community"] = 0
        signed.session.step()
    assert item()["state"] == "uncertain"
    assert sum(r.method == "POST" for r in site.requests) == 1


def test_checks_that_forbid_an_action(signed, site):
    command = {
        "accountId": "42", "kind": "comment", "subject": H, "content": "Merci beaucoup",
        "limit": 5, "expires": time.time() + 60,
    }  # fmt: skip

    def tried(**changes):
        with signed.session._site() as page:
            return module.act(page, "42", {**command, **changes}, time.time)["reason"]

    comments = site.pages[f"/api/torrents/{H}/comments"]
    comments["data"] = [{"author": {"id": 1}, "replies": [{"author": {"id": 42}}]}]
    assert tried() == "duplicate"
    comments["data"] = []
    torrent = site.pages[f"/api/torrents/{H}"]
    torrent["trust"] = {"canVote": True, "userVote": "approve"}
    assert tried(kind="vote", vote="approve") == "duplicate"
    torrent["trust"] = {"canVote": False}
    assert tried() == "permission"
    torrent["trust"] = {"canVote": True}
    assert tried(expires=time.time() - 1) == "expired"
    assert tried(kind="chat", subject="7", content="un deux trois quatre cinq") == "channel"
    site.pages["/api/messages/channels/1"] = {
        "messages": [{"sender": {"id": 42}, "content": "<p>Bonne SOIREE, à tous ici !</p>"}]
    }
    assert tried(kind="chat", subject="1", content="Bonne soirée à tous ici") == "duplicate"
    site.pages["/api/ic/actions-catalog"]["entries"][0]["today"] = 5
    assert tried() == "quota"
    site.account = 43
    assert tried() == "account"
    assert site.sent == []


def test_a_refused_session_is_over_and_actions_wait(signed, site):
    item = queue_action(signed)
    site.session = "revoked-elsewhere"
    signed.session.step()
    assert signed.session.state()["state"] == "ended" and not signed.linked
    assert not signed.session.secrets.get("c411-session")
    seen = len(site.requests)
    assert signed.session.step() is None and len(site.requests) == seen
    assert item()["state"] == "queued"
    # Signing in again sends what waited.
    site.session = COOKIE
    signed.session.sign_in(COOKIE)
    signed.session.step()
    assert item()["state"] == "posted"


def test_the_written_end_stops_the_session(signed):
    ends = signed.session.state()["ends"]
    signed.clock = lambda: ends + 1
    assert signed.session.state()["state"] == "ended" and signed.session.step() is None


def test_a_cloudflare_check_or_a_rate_limit_does_not_end_the_session(signed, site):
    check = {"cf-mitigated": "challenge"}
    site.answers["/api/user/profile"] = httpx.Response(403, headers=check)
    signed.session.step()
    assert signed.session.active and not signed.downloads.blocked
    site.answers["/api/user/profile"] = httpx.Response(429, headers={"retry-after": "900"})
    signed.session._due = dict.fromkeys(signed.session._due, 0.0)
    signed.session.step()
    assert (
        min(signed.session._due["snapshot"], signed.session._due["community"]) > time.time() + 800
    )
    assert signed.session.active


def test_a_cookie_c411_replaces_is_kept(signed, site):
    new = {"set-cookie": "__csrf=csrf-2; Path=/; Secure"}
    site.answers["/api/profile/detailed-stats"] = httpx.Response(
        200, json=site.pages["/api/profile/detailed-stats"], headers=new
    )
    signed.session.step()
    assert signed.session.secrets.get("c411-session-csrf") == "csrf-2"
    assert signed.session.secrets.get("c411-session") == COOKIE


def test_signing_out_forgets_the_cookies_but_not_the_actions(signed):
    item = queue_action(signed)
    signed.session.sign_out()
    assert signed.session.state()["state"] == "off" and not signed.session.state()["username"]
    assert not signed.session.secrets.get("c411-session")
    assert item()["state"] == "queued" and signed.session.step() is None


def test_the_extension_gets_no_work_while_the_app_is_signed_in(ready, site):
    app, _, workspace = ready
    with TestClient(app) as browser:
        ext = pair(browser)
        browser.post("/api/companion/commands", headers=ext, json={})
        workspace.downloads.submit(H, "one", "app")
        queue_action(workspace)
        workspace.session.sign_in(COOKIE)

        def ask(route, **body):
            body = {"accountId": "42", **body}
            answer = browser.post(f"/api/companion/{route}", headers=ext, json=body)
            assert answer.status_code == 200, answer.text
            return answer.json()

        assert ask("commands", limit=25)["commands"] == []
        assert ask("actions-demand")["collect"] is False
        assert ask("actions-claim")["command"] is None
        # Its old figures never replace the session's.
        old = browser.post("/api/companion/snapshot", headers=ext, json=snapshot())
        assert old.status_code == 200 and workspace.state()["companion"] is None
        # Unpairing it leaves the app's own session at work.
        browser.post("/api/zen/profile/disconnect", headers=OWNER)
        assert workspace.linked and workspace.session_downloads
        # Signed out with the extension still there, it takes over again.
        ext = pair(browser)
        workspace.session.sign_out()
        assert ask("actions-demand")["collect"] is True


def test_the_card_leads_away_from_the_extension(ready, monkeypatch):
    from torrentlinker.web import c411_session as routes

    app, _, workspace = ready
    monkeypatch.setattr(routes, "missing", lambda: "")
    with TestClient(app) as browser:

        def card(action="", **body):
            path = "/api/c411-session" + (f"/{action}" if action else "")
            answer = browser.post(path, headers=OWNER, json=body) if action else browser.get(path)
            assert answer.status_code == 200, answer.text
            return {k: answer.json()[k] for k in ("extension", "extension_tab", "downloads")}

        def demand():
            path = "/api/companion/actions-demand"
            return browser.post(path, headers=ext, json={"accountId": "42"}).json()

        login(browser)
        # Nobody has ever paired it: its tab is not offered, unless the window cannot run.
        assert card() == {"extension": False, "extension_tab": False, "downloads": False}
        refused = browser.post("/api/c411-session/downloads", headers=OWNER, json={"enabled": True})
        assert refused.status_code == 409 and "Sign in to c411" in refused.json()["detail"]
        monkeypatch.setattr(routes, "missing", lambda: "kernel")
        assert card()["extension_tab"] is True
        monkeypatch.setattr(routes, "missing", lambda: "")

        ext = pair(browser)
        assert card()["extension"] and card()["extension_tab"]
        assert demand()["replaced"] is False and "companion_version" not in demand()
        browser.post("/api/companion/commands", headers=ext, json={})
        workspace.session.sign_in(COOKIE)
        assert card()["extension"] and not card()["extension_tab"]
        # It learns it on the one call it always makes, with the version that can say so.
        assert demand()["replaced"] is True and demand()["companion_version"]
        # Unpairing takes nothing from the session, not even a download under way.
        job = workspace.downloads.submit(H, "kept", "app")
        after = card("unpair")
        assert after == {"extension": False, "extension_tab": False, "downloads": True}
        assert workspace.session.active and workspace.downloads.get(job["id"], "app")
        assert card("downloads", enabled=False)["downloads"] is False
        assert card("downloads", enabled=True)["downloads"] is True


def test_another_c411_account_in_settings_forgets_the_session(signed):
    signed.bind("https://c411.org/api/torznab", "another-key")
    assert not signed.session.active and signed.session.state()["state"] == "off"


def test_the_worker_runs_and_stops_with_the_app(signed, site):
    signed.session.start()
    deadline = time.time() + 5
    while signed.state()["companion"] is None and time.time() < deadline:
        time.sleep(0.02)
    signed.session.close()
    assert signed.state()["companion"]
    seen = len(site.requests)
    time.sleep(0.2)
    assert len(site.requests) == seen


def test_the_login_is_kept_only_when_asked_and_forgotten_on_request(signed, tmp_path):
    session = signed.session
    assert session.saved_login() == b"" and session.state()["saved"] == ""
    session.keep_login("Demo", b"a made-up password")
    assert session.saved_login() == b"a made-up password"
    assert session.state()["saved"] == "Demo" and "made-up" not in json.dumps(signed.state())
    for file in tmp_path.iterdir():
        if file.is_file():
            assert b"made-up" not in file.read_bytes(), file.name
    session.forget_login()
    assert session.saved_login() == b"" and session.state()["saved"] == ""
    with pytest.raises(ValueError, match="too large"):
        session.keep_login("Demo", secrets.token_bytes(300_000))
    assert session.active  # the open session stays


def test_the_reminder_leaves_once_the_day_before_the_end(signed):
    said = []
    signed.session.on_ending = said.append
    ends = signed.session.state()["ends"]
    signed.session.step()
    assert said == []
    signed.clock = lambda: ends - 80000
    for _ in range(2):
        signed.session.step()
    assert said == [ends]
    signed.data["session"].pop("warned")
    signed.session.set_warn(False)
    signed.session.step()
    assert said == [ends]


def test_the_card_counts_the_actions_that_wait(signed, site):
    queue_action(signed)
    assert signed.session.state()["waiting"] == 0
    site.session = "revoked-elsewhere"
    signed.session.step()
    assert signed.session.state()["waiting"] == 1
