"""Médias shows the default client's library: another default client takes it over, whole."""

import json
import threading

import pytest
from fastapi.testclient import TestClient

from torrentlinker.config import ContentKind, LibraryFolder, Settings
from torrentlinker.web.app import create_app


@pytest.fixture
def house(tmp_path):
    folder = tmp_path / "films"
    folder.mkdir()
    for name in ("Alien 1979 1080p.mkv", "Heat 1995 1080p.mkv"):
        (folder / name).write_bytes(b"\0" * 64)
    config = tmp_path / "config"
    config.mkdir()
    settings = Settings()
    settings.library_folders = [LibraryFolder(folder, None, ContentKind.MOVIE)]
    settings.add_client("Second")
    second = settings.client_profiles[-1].id
    settings.save(config / "settings.json")
    app = create_app(
        config, password="test-password-long", roots=(folder,), monitor_verifications=False
    )
    media = app.state.agent_service.media
    media.scan("default", threading.Event(), lambda _p: None)
    with TestClient(app) as browser:
        browser.headers["X-TorrentLinker"] = "1"
        browser.post("/api/login", json={"password": "test-password-long"})
        yield browser, media, second


def names(media, client):
    return sorted(r["title"] for r in media.listing(client, kind="video")["rows"])


def switch(browser, client, route):
    return browser.post(route, json={"client_id": client})


@pytest.mark.parametrize("route", ["/api/settings/clients/default", "/api/clients/default"])
def test_the_library_follows_the_default_client(house, route) -> None:
    browser, media, second = house
    films = names(media, "default")
    assert len(films) == 2 and names(media, second) == []
    item = media.listing("default", kind="video")["rows"][0]["id"]
    with media.lock, media.db:
        media.db.execute(
            "INSERT INTO media_progress (client, item, position, duration, watched)"
            " VALUES ('default', ?, 42, 100, 0)",
            (item,),
        )
        media.db.execute(
            "INSERT INTO media_playlists (id, client, name, items) VALUES ('p','default','Mine',?)",
            (json.dumps([item]),),
        )
    assert switch(browser, second, route).status_code == 200
    assert names(media, second) == films and names(media, "default") == []
    with media.reading() as db:
        assert db.execute("SELECT client, item, position FROM media_progress").fetchall()[0][:] == (
            second,
            item,
            42,
        )
        assert [r[0] for r in db.execute("SELECT client FROM media_playlists")] == [second]
    # And back, as it was.
    assert switch(browser, "default", route).status_code == 200
    assert names(media, "default") == films and names(media, second) == []


def test_a_client_with_its_own_library_keeps_it(house) -> None:
    browser, media, second = house
    media.scan(second, threading.Event(), lambda _p: None)
    assert switch(browser, second, "/api/settings/clients/default").status_code == 200
    assert len(names(media, second)) == len(names(media, "default")) == 2


def test_not_while_medias_reads_the_folders(house) -> None:
    browser, media, second = house
    media.scanning.add("default")
    try:
        answer = switch(browser, second, "/api/settings/clients/default")
    finally:
        media.scanning.discard("default")
    assert answer.status_code >= 400 and "media refresh" in answer.text
    assert media.agent.setup.settings.default_client_id == "default"
    assert len(names(media, "default")) == 2


def test_removing_the_default_client_keeps_the_library(house) -> None:
    browser, media, second = house
    body = {"client_id": "default", "confirmed": True, "owner_client_id": second}
    answer = browser.post("/api/settings/clients/remove", json=body)
    assert answer.status_code == 200, answer.text
    assert len(names(media, second)) == 2
