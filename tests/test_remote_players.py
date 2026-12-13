"""Account holders control only their own reporting players over the public media API."""

import time

from fastapi.testclient import TestClient

from tests.test_media_api import login, media_app, scan
from tests.test_members_signin import member, sign_in
from tests.test_members_viewers import screen_sign_in
from torrentlinker.accounts import Permission


def test_a_holder_controls_the_shared_screens_viewer_but_other_actors_cannot(tmp_path, monkeypatch):
    app, _ = media_app(tmp_path, members_enabled=True)
    with TestClient(app) as browser:
        login(browser)
        scan(browser)
        item = browser.get("/api/media?kind=music").json()["rows"][0]
        lea = member(app, "lea", Permission.MUSIC)
        member(app, "max", Permission.MUSIC)
        viewer = app.state.accounts.add_viewer(lea, "Lou", {Permission.MUSIC}, None)
        assert screen_sign_in(browser).is_success
        assert browser.post("/api/screen/choose", json={"viewer": viewer}).is_success
        opened = browser.post("/api/media/sessions", json={"client_id": "default"}).json()
        player = "/api/media/sessions/" + opened["id"]
        remote = "/api/media/players/" + opened["id"] + "/command"
        report = {
            "queue": [item["id"]],
            "current_id": item["id"],
            "index": 0,
            "position": 20,
            "duration": 100,
            "paused": False,
            "volume": 0.6,
            "repeat": "all",
        }
        assert browser.post(player, json={"token": opened["token"], "report": report}).is_success
        screen_cookies = dict(browser.cookies)

        assert browser.get("/api/media/players").status_code == 403
        assert browser.post(remote, json={"action": "pause"}).status_code == 403
        assert sign_in(browser, "max").is_success
        assert browser.get("/api/media/players").json()["players"] == []
        assert browser.post(remote, json={"action": "pause"}).status_code == 404
        browser.cookies.clear()
        login(browser)
        assert browser.get("/api/media/players").json()["players"] == []
        assert browser.post(remote, json={"action": "pause"}).status_code == 404

        assert sign_in(browser, "lea").is_success
        listed = browser.get("/api/media/players")
        assert opened["token"] not in listed.text
        [live] = listed.json()["players"]
        assert live["id"] == opened["id"]
        assert (live["screen"], live["viewer"], live["title"]) == (
            "Télé du salon",
            "Lou",
            item["title"],
        )
        assert (live["position"], live["duration"], live["volume"], live["paused"]) == (
            20,
            100,
            0.6,
            False,
        )
        for invalid in (
            {"action": "volume", "volume": 1.1},
            {"action": "seek", "position": -1},
            {"action": "seek", "position": 101},
            {"action": "seek"},
            {"action": "volume", "volume": True},
            {"action": "pause", "position": 5},
            {"action": "queue", "media_ids": [item["id"]]},
            {"action": "play", "account": "max"},
        ):
            assert browser.post(remote, json=invalid).status_code == 422, invalid
        for action in (
            {"action": "pause"},
            {"action": "back"},
            {"action": "forward"},
            {"action": "seek", "position": 55},
            {"action": "volume", "volume": 0.25},
            {"action": "play"},
            {"action": "next"},
            {"action": "stop"},
        ):
            result = browser.post(remote, json=action)
            assert result.is_success, result.text
        browser.cookies.clear()
        browser.cookies.update(screen_cookies)
        queued = browser.post(player, json={"token": opened["token"]}).json()["commands"]
        assert [c["action"] for c in queued] == [
            "pause",
            "seek",
            "seek",
            "seek",
            "volume",
            "play",
            "next",
            "queue",
        ]
        assert [c["position"] for c in queued if c["action"] == "seek"] == [10, 20, 55]
        assert queued[4]["volume"] == 0.25 and queued[-1]["media_ids"] == []
        assert [c["sequence"] for c in queued] == list(range(1, 9))

        assert sign_in(browser, "lea").is_success
        later = time.time() + 90
        monkeypatch.setattr(time, "time", lambda: later)
        assert browser.get("/api/media/players").json()["players"] == []
        assert browser.post(remote, json={"action": "pause"}).status_code == 404


def test_a_player_only_appears_while_reporting_a_current_item(tmp_path):
    app, _ = media_app(tmp_path)
    with TestClient(app) as browser:
        login(browser)
        scan(browser)
        item = browser.get("/api/media?kind=music").json()["rows"][0]
        session = browser.post("/api/media/sessions", json={}).json()
        path = "/api/media/sessions/" + session["id"]
        assert browser.get("/api/media/players").json()["players"] == []
        report = {"current_id": item["id"], "queue": [item["id"]], "paused": True}
        assert browser.post(path, json={"token": session["token"], "report": report}).is_success
        [row] = browser.get("/api/media/players").json()["players"]
        assert row["id"] == session["id"] and row["paused"] and not row["screen"]
        assert row["platform"] == "web"
        command = "/api/media/players/" + session["id"] + "/command"
        assert not row["has_next"]
        assert browser.post(command, json={"action": "next"}).status_code == 409
        for ended in ({"ended": True, "position": 98}, {"position": 100}):
            state = {**report, "duration": 100, **ended}
            assert browser.post(path, json={"token": session["token"], "report": state}).is_success
            assert browser.get("/api/media/players").json()["players"] == []
            assert browser.post(command, json={"action": "play"}).status_code == 404
        assert browser.post(
            path,
            json={
                "token": session["token"],
                "report": {**report, "ended": False, "position": 10, "repeat": "all"},
            },
        ).is_success
        assert browser.get("/api/media/players").json()["players"][0]["has_next"]
        assert browser.post(
            path, json={"token": session["token"], "report": {"current_id": "", "queue": []}}
        ).is_success
        assert browser.get("/api/media/players").json()["players"] == []


def test_a_concurrent_desktop_heartbeat_keeps_a_web_command(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor, TimeoutError
    from pathlib import Path
    from threading import Event

    from torrentlinker.web.app import create_app

    desktop, library = media_app(tmp_path)
    server = create_app(
        tmp_path / "config",
        password="test-password-long",
        roots=(library,),
        monitor_verifications=False,
    )
    with TestClient(desktop) as playing, TestClient(server) as phone:
        login(playing)
        login(phone)
        scan(playing)
        item = playing.get("/api/media?kind=music").json()["rows"][0]["id"]
        session = playing.post("/api/media/sessions", json={"platform": "desktop"}).json()
        path = "/api/media/sessions/" + session["id"]
        payload = {
            "token": session["token"],
            "report": {
                "current_id": item,
                "queue": [item],
                "duration": 100,
                "position": 10,
                "paused": False,
            },
        }
        assert playing.post(path, json=payload).is_success
        filesystem_check, resume = Event(), Event()
        regular = Path.is_file

        def slow_disk(path):
            if path == library / "track.flac":
                filesystem_check.set()
                assert resume.wait(5)
            return regular(path)

        monkeypatch.setattr(Path, "is_file", slow_disk)
        payload["report"]["position"] = (
            96  # the player checks the real file before marking it watched
        )
        with ThreadPoolExecutor(max_workers=2) as jobs:
            heartbeat = jobs.submit(playing.post, path, json=payload)
            assert filesystem_check.wait(3)
            try:
                command = jobs.submit(
                    phone.post,
                    "/api/media/players/" + session["id"] + "/command",
                    json={"action": "pause"},
                )
                try:
                    command.result(timeout=0.6)
                except TimeoutError:
                    pass  # the web writer may wait for the desktop's update
            finally:
                resume.set()
            assert heartbeat.result(timeout=5).is_success
            assert command.result(timeout=5).is_success
        observed = playing.post(path, json={"token": session["token"]}).json()
        assert observed["state"]["position"] == 96
        assert [c["action"] for c in observed["commands"]] == ["pause"]
