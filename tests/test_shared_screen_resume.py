"""Restart a Shared Screen from its own authenticated player's latest report."""

from contextlib import closing

from fastapi.testclient import TestClient

from tests.test_media_api import login, media_app, scan
from torrentlinker.accounts import OWNER, Permission


def test_resume_on_the_same_screen_respects_profile_changes_and_last_report(tmp_path, monkeypatch):
    app, root = media_app(tmp_path, members_enabled=True)
    (root / "Night Walk.2024.mp4").write_bytes(b"fixture")
    accounts = app.state.accounts
    accounts.set_pin(OWNER, "", "1357")
    viewer = accounts.add_viewer(OWNER, "Family", {Permission.FILMS, Permission.MEDIA_CENTER}, None)
    accounts.set_pin(OWNER, viewer, "2468")
    with TestClient(app) as tv:
        login(tv)
        scan(tv)
        [film] = tv.get("/api/media", params={"client_id": "default", "kind": "video"}).json()[
            "rows"
        ]
        tv.cookies.clear()
        assert tv.post(
            "/api/login", json={"password": "test-password-long", "screen": "TV"}
        ).is_success
        assert tv.post("/api/screen/choose", json={"viewer": viewer, "pin": "2468"}).is_success
        player = tv.post(
            "/api/media/sessions", json={"client_id": "default", "platform": "web"}
        ).json()
        key = "/api/media/sessions/" + player["id"]
        report = {
            "queue": [film["id"]],
            "current_id": film["id"],
            "position": 42.5,
            "duration": 120,
            "paused": False,
            "ended": False,
        }

        def publish():
            tv.post(key, json={"token": player["token"], "report": report}).raise_for_status()

        def resume():
            response = tv.get("/api/media/screen-resume")
            response.raise_for_status()
            return response.json()["playback"]

        report["track_state"] = {
            "media_id": film["id"],
            "source_token": "fixture",
            "ready": True,
            "audio_supported": True,
            "subtitle_supported": True,
            "audio": [{"id": "audio:1", "label": "French", "language": "fr", "selected": True}],
            "subtitles": [
                {"id": "subtitle:0", "label": "English", "language": "en", "selected": True}
            ],
        }
        publish()
        snapshot = resume()
        assert snapshot["current_id"] == film["id"]
        assert snapshot["position"] == 42.5
        assert snapshot["paused"] is False
        assert snapshot["tracks"]["audio"]["id"] == "audio:1"
        assert snapshot["tracks"]["subtitles"]["id"] == "subtitle:0"
        assert "token" not in snapshot

        # A second shared screen with the very same Viewer has its own player.
        with closing(TestClient(app)) as second:
            second.headers["X-TorrentLinker"] = "1"
            second.post(
                "/api/login", json={"password": "test-password-long", "screen": "Tablet"}
            ).raise_for_status()
            second.post(
                "/api/screen/choose", json={"viewer": viewer, "pin": "2468"}
            ).raise_for_status()
            assert second.get("/api/media/screen-resume").json()["playback"] is None
            assert (
                second.post(key, json={"token": player["token"], "report": report}).status_code
                == 400
            )
        accounts.update_viewer(
            OWNER, viewer, "Family", {Permission.MUSIC, Permission.MEDIA_CENTER}, None
        )
        assert resume() is None
        accounts.update_viewer(
            OWNER, viewer, "Family", {Permission.FILMS, Permission.MEDIA_CENTER}, None
        )

        report.update(paused=True, position=50)
        publish()
        assert resume()["paused"] is True
        assert resume()["position"] == 50
        import time

        with monkeypatch.context() as clock:
            now = time.time()
            clock.setattr(time, "time", lambda: now + 601)
            assert resume() is None
        report.update(ended=True)
        publish()
        assert resume() is None
        report.update(ended=False)
        publish()
        accounts.set_pin(OWNER, viewer, "0123")
        assert tv.get("/api/media/screen-resume").status_code in {200, 403}
        assert not tv.get("/api/media/screen-resume").json().get("playback")
