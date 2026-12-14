"""The cleanup rules' routes are the Owner's, and Médias stamps when it was last watched (#273)."""

from __future__ import annotations

import json
import time
from pathlib import Path

from fastapi.testclient import TestClient

from tests.file_features import FILES_ON
from tests.test_web_jobs import login
from torrentlinker.config import Settings
from torrentlinker.domain import LibraryFolder
from torrentlinker.web.app import create_app


def app_with_film(tmp_path: Path):
    films = tmp_path / "lib"
    films.mkdir()
    (films / "Old.mkv").write_bytes(b"x")
    config = tmp_path / "app"
    config.mkdir()
    settings = Settings(feature_choices=FILES_ON)
    settings.library_folders = [LibraryFolder(films)]
    settings.save(config / "settings.json")
    app = create_app(
        config, password="test-password-long", roots=(films,), monitor_verifications=False
    )
    media = app.state.agent_service.media
    long_ago = time.time() - 400 * 86400
    with media.lock, media.db:
        media.db.execute(
            "INSERT INTO media_items VALUES ('i','default',?,?,1000,1,?,?)",
            (str(films / "Old.mkv"), str(films.absolute()), long_ago,
             json.dumps({"kind": "video", "title": "Old"})),
        )  # fmt: skip
    return app, media, films


def test_media_stamps_when_a_watched_mark_was_saved(tmp_path):
    app, media, _ = app_with_film(tmp_path)
    with TestClient(app):
        before = time.time()
        with media.lock, media.db:
            media.save_progress("default", "i", 0, 0, True, account="owner", viewer="")
        [row] = media.db.execute("SELECT updated FROM media_progress").fetchall()
        assert row[0] >= before


def test_the_owner_adds_a_rule_lists_a_film_and_keeps_it(tmp_path):
    app, media, films = app_with_film(tmp_path)
    with TestClient(app) as browser:
        assert browser.get("/api/media/cleanup").status_code == 401
        login(browser)
        assert browser.get("/api/media/cleanup").json() == {
            "rules": [], "candidates": [], "kept": [], "trashed": [], "unreadable": [],
        }  # fmt: skip
        with media.lock, media.db:
            media.save_progress("default", "i", 0, 0, True, account="owner", viewer="")
        made = browser.post(
            "/api/media/cleanup/rules",
            json={"client_id": "default", "folder": str(films.absolute()), "older_days": 60},
        )
        assert made.status_code == 201, made.text
        assert browser.post("/api/media/cleanup/evaluate").json() == {"trashed": 0}
        state = browser.get("/api/media/cleanup").json()
        [found] = state["candidates"]
        assert found["label"] == "Old" and found["state"] == "listed"
        assert browser.post(f"/api/media/cleanup/candidates/{found['id']}/keep").status_code == 200
        state = browser.get("/api/media/cleanup").json()
        assert state["candidates"] == [] and [k["label"] for k in state["kept"]] == ["Old"]
        bad = browser.post(
            "/api/media/cleanup/rules", json={"client_id": "default", "older_days": -3}
        )
        assert bad.status_code in {400, 422}
        assert browser.delete(f"/api/media/cleanup/rules/{made.json()['id']}").status_code == 200
