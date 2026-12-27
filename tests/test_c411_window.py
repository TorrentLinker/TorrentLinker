"""The c411 sign-in window of the Web UI, on stand-ins: no browser, no screen, no c411."""

import io
import sys
import time

import httpx
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from tests.c411_window_support import stand_ins  # noqa: F401
from tests.test_c411_session import ready, site  # noqa: F401
from tests.test_web_profile import OWNER
from torrentlinker import c411_window as module
from torrentlinker.c411_session import NotSignedIn
from torrentlinker.c411_window import LoginWindow

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="Linux only")


def until(check, seconds=10):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if found := check():
            return found
        time.sleep(0.05)
    pytest.fail("nothing happened")


def test_the_window_waits_for_the_2fa_code_then_ends(stand_ins, monkeypatch):  # noqa: F811
    monkeypatch.setattr(module, "AGAIN", 0.1)
    asked = []

    def accept(session, csrf, expires):
        asked.append((session, csrf, expires))
        if len(asked) < 3:
            raise NotSignedIn("not complete yet")

    window = LoginWindow(accept)
    try:
        window.open(400, 500, 2)
        assert window.state()["window"] == "open"
        profile, folder = window.browser.profile, window.screen.folder
        picture = Image.open(io.BytesIO(window.frame()))
        assert picture.size == (800, 1000)
        assert all(
            abs(a - b) < 6 for a, b in zip(picture.getpixel((9, 9)), (200, 60, 30), strict=True)
        )
        until(lambda: window.state()["window"] == "done")
        assert asked == [("sess-0123456789", "", None)] * 3
        assert not profile.exists() and not folder.exists() and window.frame() is None
    finally:
        window.close()
    lines = stand_ins()
    assert "screen 800x1000 -nolisten tcp -nolisten local 0600 None" in lines
    assert "browser None True --app=https://c411.org/login" in lines  # none of the app's secrets


def test_the_persons_pointer_and_keys_are_passed_on(stand_ins):  # noqa: F811
    def refuse(*_):
        raise NotSignedIn("not complete yet")

    window = LoginWindow(refuse)
    try:
        window.open(400, 500, 2)
        for event in (
            {"type": "move", "x": 10, "y": 20.4},
            {"type": "down", "x": 10, "y": 20},
            {"type": "up", "x": 9999, "y": -5},
            {"type": "wheel", "dy": 53},
            {"type": "text", "text": "é€\n"},
            {"type": "key", "key": "Backspace"},
            {"type": "key", "key": "F12"},
            {"type": "other"},
        ):
            window.input(event)
        until(lambda: "key 0xff08" in stand_ins())
        assert [x for x in stand_ins() if x.startswith(("pointer", "key"))] == [
            "pointer 0 20 41",
            "pointer 1 20 40",
            "pointer 0 799 0",
            "pointer 16 799 0",
            "pointer 0 799 0",
            "key 0xe9",
            "key 0x10020ac",
            "key 0xff08",
        ]
        with pytest.raises(ValueError, match="Unknown input"):
            window.input({"type": "down", "x": "here"})
    finally:
        window.close()
    window.input({"type": "key", "key": "Tab"})  # closed: nothing to do, nothing raised


def test_a_window_nobody_looks_at_closes(stand_ins, monkeypatch):  # noqa: F811
    monkeypatch.setattr(module, "UNSEEN", 0.5)

    def refuse(*_):
        raise NotSignedIn("not complete yet")

    window = LoginWindow(refuse)
    window.open(400, 500)
    until(lambda: window.state()["window"] == "closed")
    assert window.screen is None and window.browser is None


def test_the_owner_signs_in_and_out_from_the_settings(ready, stand_ins):  # noqa: F811
    app, _, workspace = ready
    with TestClient(app) as browser:
        assert browser.get("/api/c411-session").status_code == 401
        assert browser.get("/api/c411-session/frame").status_code == 401
        browser.post("/api/login", json={"password": "test-password-long"}, headers=OWNER)
        state = browser.get("/api/c411-session").json()
        assert (state["state"], state["window"], state["missing"]) == ("off", "closed", "")
        assert browser.get("/api/c411-session/frame").status_code == 410
        size = {"width": 400, "height": 500}
        opened = browser.post("/api/c411-session/open", json=size, headers=OWNER)
        assert opened.json()["window"] == "open"
        frame = browser.get("/api/c411-session/frame")
        assert frame.headers["content-type"] == "image/jpeg"
        assert frame.headers["cache-control"] == "no-store"
        typed = {"events": [{"type": "text", "text": "a"}]}
        assert browser.post("/api/c411-session/input", json=typed, headers=OWNER).is_success
        until(lambda: browser.get("/api/c411-session").json()["offer"])
        state = browser.get("/api/c411-session").json()
        assert (state["state"], state["window"], state["saved"]) == ("on", "open", "")
        assert browser.post("/api/c411-session/done", headers=OWNER).is_success
        until(lambda: browser.get("/api/c411-session").json()["window"] == "done")
        state = browser.get("/api/c411-session").json()
        assert state["username"] == "Demo account" and not state["offer"]
        assert "sess-0123456789" not in str(state) and workspace.session.active
        off = {"enabled": False}
        state = browser.post("/api/c411-session/warn", json=off, headers=OWNER).json()
        assert state["warn"] is False
        state = browser.post("/api/c411-session/sign-out", headers=OWNER).json()
        assert state["state"] == "off" and not workspace.session.active


class Kept:
    def __init__(self):
        self.name, self.file = "", b""

    def saved_login(self):
        return self.file

    def keep_login(self, name, file):
        self.name, self.file = name, file


def test_the_login_the_browser_saved_is_filled_in_next_time(stand_ins):  # noqa: F811
    kept = Kept()
    window = LoginWindow(lambda *_: None, logins=lambda: kept)
    try:
        window.open(400, 500, language="fr")
        until(lambda: window.state()["offer"])  # signed in, and the offer waits for an answer
        assert window.state()["window"] == "open" and window.frame()
        stand_ins.answer("save")
        until(lambda: window.state()["window"] == "done")
        assert kept.name == "Demo" and kept.file.startswith(b"SQLite format 3")
        window.open(400, 500)  # served again as it was: the window ends by itself
        until(lambda: window.state()["window"] == "done")
        assert "filled Demo" in stand_ins() and not window.state()["offer"]
    finally:
        window.close()


def test_a_refused_offer_saves_nothing(stand_ins, monkeypatch):  # noqa: F811
    kept = Kept()
    window = LoginWindow(lambda *_: None, logins=lambda: kept)
    try:
        stand_ins.answer("never")
        window.open(400, 500)
        until(lambda: window.state()["window"] == "done")
        assert (kept.name, kept.file) == ("", b"")
        monkeypatch.setattr(module, "OFFER", 0.5)  # no answer at all
        stand_ins.answer("save")
        kept.keep_login = None  # and a login that cannot be kept does not undo the sign-in
        window.open(400, 500)
        until(lambda: window.state()["window"] == "done")
    finally:
        window.close()


def test_what_is_missing_is_said(stand_ins, monkeypatch):  # noqa: F811
    assert module.missing() == ""
    monkeypatch.setattr(module, "walls", lambda: False)
    assert module.missing() == "kernel"
    monkeypatch.setenv("TL_XVNC", "/nowhere")
    assert module.missing() == "programs"


def test_another_account_is_refused_and_said(ready, site, stand_ins):  # noqa: F811
    app, _, workspace = ready
    site.answers["/api/user/profile"] = httpx.Response(200, json={"id": 7, "username": "x"})
    with TestClient(app) as browser:
        browser.post("/api/login", json={"password": "test-password-long"}, headers=OWNER)
        size = {"width": 400, "height": 500}
        browser.post("/api/c411-session/open", json=size, headers=OWNER)
        state = until(
            lambda: (s := browser.get("/api/c411-session").json())["window"] == "failed" and s
        )
    assert "Different c411 account" in state["error"] and not workspace.session.active


def test_the_day_before_the_session_ends_the_owner_is_told_once(ready, monkeypatch):  # noqa: F811
    app, _, workspace = ready
    told = []
    monkeypatch.setattr(
        "torrentlinker.webhooks.Webhooks.notice", lambda self, event, *rest: told.append(event)
    )
    with TestClient(app):
        workspace.session.sign_in("sess-0123456789", "", time.time() + 3600)
        workspace.session._remind()
        workspace.session._remind()
    assert told == ["c411-session"]
