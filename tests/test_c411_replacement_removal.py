"""Removing a torrent c411 deleted, once the owner confirms (#299, #323).

c411 and the companion are stubbed; the clients are fakes. Library files are never touched: the
removal keeps the data, and an agent can only propose it."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from tests.fake_qbit import FakeQbit
from tests.test_agent_access import call
from tests.test_c411_replacements import FULL_DELETED, Session, deleted, h
from tests.test_web_jobs import finished, login
from torrentlinker.domain import Torrent
from torrentlinker.web.app import create_app

KEY = "201:default"
SLOW = "Slow.Horses.S05.1080p.MULTI.WEB-DL.x265-LIB"


class Client(FakeQbit):
    refuse: str = ""  # a client that refuses to remove, with this message
    vanish: bool = False  # the client does not answer
    vanish_after_remove: bool = False  # ... from the moment it removed a torrent

    def check(self):
        return "fake"

    def folder_settings(self):
        return []

    def torrents(self, tag=None, with_files=True):
        if self.vanish:
            raise ConnectionError("The client went away")
        return super().torrents(tag, with_files)

    def torrent(self, hash, with_files=True):
        if self.vanish:
            raise ConnectionError("The client went away")
        return super().torrent(hash, with_files)

    def remove(self, hash, *, delete_files=False):
        if self.refuse:
            raise RuntimeError(self.refuse)
        super().remove(hash, delete_files=delete_files)
        if self.vanish_after_remove:
            self.vanish = True
            raise ConnectionError("The client went away")


@pytest.fixture
def opened(tmp_path):
    fake = Client(
        by_hash={
            h("e"): Torrent(h("e"), SLOW, Path("/data")),
            h("a"): Torrent(h("a"), "Dune.Part.Two.2024.2160p.VFF.WEB-DL.x265-LIB", Path("/data")),
        }
    )
    app = create_app(tmp_path, password="test-password-long", connector=lambda *args: fake)
    app.state.agent_service.torrents_workspace.session = Session(
        [[deleted(201, h("e"), torrentName=SLOW), FULL_DELETED]]
    )
    with TestClient(app) as browser:
        login(browser)
        browser.post(
            "/api/setup/client", json={"client": "qbittorrent", "host": "https://b.example"}
        )
        post(browser, "replacement-refresh", client_id="default")
        yield fake, browser


def post(browser, action, **body):
    return browser.post("/api/torrents/workspace", json={"action": action, "body": body})


def remove(browser, key=KEY, **body):
    return post(browser, "replacement-remove", id=key, client_id="default", **body)


def listed(browser):
    return post(browser, "replacements", client_id="default").json()


def by_key(state, key=KEY):
    return next(i for i in state["items"] if i["key"] == key)


def test_nothing_is_removed_until_the_owner_confirms(opened):
    fake, browser = opened
    assert not remove(browser).is_success
    assert fake.removed == [] and h("e") in fake.by_hash
    assert by_key(listed(browser))["state"] == "open"


def test_a_confirmed_removal_keeps_the_data_and_moves_the_row_to_done(opened):
    fake, browser = opened
    state = remove(browser, confirmed=True).json()
    assert fake.removed == [(h("e"), False)]  # the torrent only, never its files
    assert h("e") not in fake.by_hash and h("a") in fake.by_hash
    assert state["result"]["outcome"] == "removed"
    done = by_key(state)
    assert done["state"] == "removed" and done["done_at"]
    assert state["count"] == 1  # the one with a replacement is still to handle
    again = by_key(listed(browser))
    assert again["state"] == "removed" and again["title"] == done["title"]
    # Asking again removes nothing more.
    assert not remove(browser, confirmed=True).is_success
    assert fake.removed == [(h("e"), False)]


def test_only_a_removal_without_replacement_can_be_removed_here(opened):
    fake, browser = opened
    assert not remove(browser, "101:default", confirmed=True).is_success
    assert not remove(browser, "nope:default", confirmed=True).is_success
    assert fake.removed == [] and set(fake.by_hash) == {h("e"), h("a")}


def test_a_refused_removal_is_shown_on_the_row_and_never_retried(opened):
    fake, browser = opened
    fake.refuse = "client said no"
    state = remove(browser, confirmed=True).json()
    assert state["result"]["outcome"] == "failed"
    row = by_key(state)
    assert row["state"] == "open" and "client said no" in row["error"]
    assert row["uncertain"] is False and state["count"] == 2
    # Reading the list again, and refreshing, never sends another removal.
    fake.refuse = ""
    post(browser, "replacement-refresh", client_id="default")
    assert "client said no" in by_key(listed(browser))["error"]
    assert fake.removed == [] and h("e") in fake.by_hash


def test_an_outcome_nobody_can_confirm_is_kept_uncertain_and_not_retried(opened):
    fake, browser = opened
    fake.vanish_after_remove = True
    state = remove(browser, confirmed=True).json()
    assert state["result"]["outcome"] == "uncertain"
    row = by_key(state)
    assert row["state"] == "open" and row["uncertain"] is True and row["error"]
    # The client answers again and no longer holds it: done, without another removal.
    fake.vanish = False
    assert by_key(listed(browser))["state"] == "removed"
    assert fake.removed == [(h("e"), False)]


def tool(browser, token, name, **arguments):
    return call(browser, token, name, arguments)["structuredContent"]


def test_an_agent_only_proposes_the_removal_and_the_owner_decides(opened):
    fake, browser = opened
    grant = browser.post(
        "/api/agents",
        json={
            "name": "Helper",
            "clients": ["default"],
            "mode": "execute",
            "permissions": ["controls"],
        },
    ).json()
    browser.put("/api/agents", json={"enabled": True})
    token = grant["token"]
    proposal = tool(browser, token, "propose_c411_removal", request_id="r1", key=KEY)
    assert proposal["requires_owner_approval"] is True
    assert fake.removed == [] and h("e") in fake.by_hash
    same = tool(browser, token, "propose_c411_removal", request_id="r1", key=KEY)
    assert same["id"] == proposal["id"]
    # One with a replacement, or unknown, is not removable here.
    for number, key in enumerate(("101:default", "x:default")):
        assert "error" in tool(
            browser, token, "propose_c411_removal", request_id=f"e{number}", key=key
        )
    assert fake.removed == []
    approved = browser.post(f"/api/agents/proposals/{proposal['id']}/approve")
    assert approved.is_success, approved.text
    assert finished(browser, approved.json()["job_id"])["status"] == "completed"
    assert fake.removed == [(h("e"), False)]


def test_an_agent_outside_the_client_grant_cannot_propose_the_removal(opened):
    fake, browser = opened
    grant = browser.post("/api/agents", json={"name": "Other", "clients": ["default"]}).json()
    browser.put("/api/agents", json={"enabled": True})
    result = tool(browser, grant["token"], "propose_c411_removal", request_id="r1", key="201:other")
    assert "error" in result and fake.removed == []
