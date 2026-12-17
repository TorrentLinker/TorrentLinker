"""Médias series pages: watched counts per season, marking a season, OAVs in the timeline, and
the "Marquer comme vu à" threshold."""

import json
import threading

import pytest
from fastapi.testclient import TestClient

from tests.test_members_signin import member, sign_in
from tests.test_web_jobs import login
from torrentlinker.accounts import Permission
from torrentlinker.config import Settings
from torrentlinker.domain import LibraryFolder
from torrentlinker.media import place_oavs
from torrentlinker.web.app import create_app

EPISODES = ["Mob.S01E01", "Mob.S01E02", "Mob.S02E01", "Mob.S02E02", "Mob.S02E03"]
OAVS = ["Mob.OAV.01", "Mob.OAV.02", "Mob.OAV.03"]


@pytest.fixture
def server(tmp_path):
    root = tmp_path / "videos"
    (root / "Show").mkdir(parents=True)
    for name in (*EPISODES, *OAVS):
        (root / "Show" / f"{name}.mkv").write_bytes(b"\0" * 64)
    config = tmp_path / "config"
    config.mkdir()
    settings = Settings()
    settings.library_folders = [LibraryFolder(root)]
    settings.save(config / "settings.json")
    app = create_app(
        config,
        members_enabled=True,
        password="test-password-long",
        roots=(root,),
        monitor_verifications=False,
    )
    media = app.state.agent_service.media
    media.scan("default", threading.Event(), lambda _p: None)
    with media.db:
        media.db.execute("UPDATE media_items SET body=json_set(body, '$.anime', json('true'))")
    with TestClient(app) as browser:
        browser.headers["X-TorrentLinker"] = "1"
        yield app, browser, media


def card(media, **filters):
    return media.listing("default", kind="video", view="series", **filters)["rows"][0]


def test_season_progress_counts_the_episodes_each_viewer_watched(server):
    app, browser, media = server
    series = card(media, oav=False)
    detail = media.detail("default", series["id"])
    assert detail["season_progress"] == {
        "1": {"watched": 0, "total": 2},
        "2": {"watched": 0, "total": 3},
    }
    first = detail["episodes"][0]
    media.watched("default", first["id"], True)
    media.watched("default", detail["episodes"][2]["id"], True)
    counts = media.detail("default", series["id"])["season_progress"]
    assert counts == {"1": {"watched": 1, "total": 2}, "2": {"watched": 1, "total": 3}}
    # Another account's progress is its own: counts are derived per viewer, never stored.
    other = media.detail("default", series["id"], actor=member_actor(app, "lea"))
    assert other["season_progress"]["1"]["watched"] == 0


def member_actor(app, login):
    account = member(app, login, Permission.SERIES, Permission.ANIME)
    return app.state.accounts.actor(account)


def test_marking_a_season_writes_a_row_per_episode_for_the_caller_only(server):
    app, browser, media = server
    series = card(media, oav=False)
    result = media.mark_season("default", series["id"], 2, True)
    assert result == {"season": 2, "watched": True, "marked": 3}
    rows = media.detail("default", series["id"])
    assert rows["season_progress"] == {
        "1": {"watched": 0, "total": 2},
        "2": {"watched": 3, "total": 3},
    }
    with media.reading() as db:
        written = db.execute("SELECT count(*) FROM media_progress WHERE watched").fetchone()[0]
    assert written == 3  # one row per episode, nothing stored for the season
    # A Member marks their own state; the Owner's is untouched.
    lea = member_actor(app, "lea")
    media.mark_season("default", series["id"], 1, True, actor=lea, account=lea.account)
    assert media.detail("default", series["id"])["season_progress"]["1"]["watched"] == 0
    theirs = media.detail("default", series["id"], actor=lea)["season_progress"]
    assert theirs["1"]["watched"] == 2 and theirs["2"]["watched"] == 0
    # Marking it unwatched clears the watched flag and the resume position.
    media.save_progress(
        "default", rows["episodes"][2]["id"], 7, 60, False, account="owner", viewer=""
    )
    media.mark_season("default", series["id"], 2, False)
    after = media.detail("default", series["id"])
    assert after["season_progress"]["2"]["watched"] == 0
    assert all(e["position"] == 0 for e in after["episodes"])
    with pytest.raises(KeyError):
        media.mark_season("default", series["id"], 9, True)


def test_the_season_route_needs_the_same_permission_as_marking_one_item(server):
    app, browser, media = server
    series = card(media, oav=False)
    url = f"/api/media/items/{series['id']}/season-watched"
    assert browser.post(url, json={"season": 1, "watched": True}).status_code == 401
    member(app, "kim", Permission.SERIES, Permission.ANIME)
    assert sign_in(browser, "kim").status_code == 200
    assert browser.post(url, json={"season": 1, "watched": True}).json()["marked"] == 2
    assert browser.post(url, json={"season": 7, "watched": True}).status_code == 404
    assert browser.post(url, json={"season": 1}).status_code == 422
    # Without a Permission to watch, the item is not theirs to mark.
    member(app, "bob", Permission.MUSIC)
    assert sign_in(browser, "bob").status_code == 200
    assert browser.post(url, json={"season": 1, "watched": True}).status_code == 404
    login(browser)
    assert browser.post(url, json={"season": 2, "watched": True}).json()["marked"] == 3
    detail = browser.get(f"/api/media/items/{series['id']}").json()
    assert detail["season_progress"]["2"] == {"watched": 3, "total": 3}


def test_a_series_detail_carries_its_oavs_placed_after_a_season(server):
    app, browser, media = server
    series = card(media, oav=False)
    detail = media.detail("default", series["id"])
    # No year is known: every OAV follows the last season, in OAV order.
    assert [(o["episode"], o["after_season"]) for o in detail["oav_episodes"]] == [
        (1, 2),
        (2, 2),
        (3, 2),
    ]
    assert all(o["oav"] and o["season"] == 0 for o in detail["oav_episodes"])
    # The seasons begin in 2016 and 2019; OAV 1 is from 2017, OAV 2 from 2019, OAV 3 undated.
    years = {(1,): "2016", (2,): "2019"}
    with media.db:
        for row in media.detail("default", series["id"])["episodes"]:
            media.db.execute(
                "UPDATE media_items SET body=json_set(body,'$.year',?) WHERE id=?",
                (years[(row["season"],)], row["id"]),
            )
        for row in detail["oav_episodes"]:
            year = {1: "2017", 2: "2019"}.get(row["episode"], "")
            media.db.execute(
                "UPDATE media_items SET body=json_set(body,'$.year',?) WHERE id=?",
                (year, row["id"]),
            )
    placed = media.detail("default", series["id"])["oav_episodes"]
    assert [(o["episode"], o["after_season"]) for o in placed] == [(1, 1), (2, 2), (3, 2)]
    # An OAV card holds the OAVs themselves and places nothing.
    oav = card(media, oav=True)
    assert media.detail("default", oav["id"])["oav_episodes"] == []
    assert [e["episode"] for e in media.detail("default", oav["id"])["episodes"]] == [1, 2, 3]


def test_oavs_are_placed_after_the_last_season_that_began_in_or_before_their_year():
    def episode(season, year):
        return {"season": season, "year": year}

    seasons = [episode(1, "2016"), episode(1, "2016"), episode(2, "2019"), episode(3, "2022")]

    def oav(number, year):
        return {"id": f"o{number}", "episode": number, "year": year}

    placed = place_oavs(
        [
            oav(5, "2025"),
            oav(1, "2016"),
            oav(2, "2020"),
            oav(4, ""),
            oav(3, "2010"),
            oav(6, "2019"),
        ],
        seasons,
    )
    # By season, then by OAV number.
    assert [(o["episode"], o["after_season"]) for o in placed] == [
        (1, 1),  # 2016: the season of its year
        (3, 1),  # 2010, older than every season: the first
        (2, 2),  # 2020 falls after the 2019 season
        (6, 2),  # 2019
        (4, 3),  # no year: the last season
        (5, 3),  # 2025: the last season
    ]
    # Seasons with no known year do not count against an OAV; with no regular season, none.
    assert place_oavs([oav(1, "2000")], [episode(1, ""), episode(2, "")])[0]["after_season"] == 2
    assert place_oavs([oav(1, "2000")], [episode(0, "2000")]) == []


def test_the_player_marks_watched_at_the_saved_threshold(server, tmp_path):
    app, browser, media = server
    series = card(media, oav=False)
    first = media.detail("default", series["id"])["episodes"][0]["id"]
    login(browser)
    assert Settings().watched_threshold == 95

    def play(position):
        session = browser.post("/api/media/sessions", json={}).json()
        report = {"current_id": first, "queue": [first], "position": position, "duration": 100}
        browser.post(
            f"/api/media/sessions/{session['id']}",
            json={"token": session["token"], "report": report},
        )
        return media.detail("default", series["id"])["episodes"][0]["watched"]

    assert play(92) is False  # under the default 95 %
    assert play(96) is True
    media.watched("default", first, False)
    settings = browser.get("/api/settings").json()
    general = settings["general"] | {"watched_threshold": 90}
    assert browser.post("/api/settings/general", json={"value": general}).status_code == 200
    media.forget_setups()
    assert play(92) is True  # the Owner lowered it to 90 %
    media.watched("default", first, False)
    for bad in (79, 101):
        saved = browser.post(
            "/api/settings/general", json={"value": general | {"watched_threshold": bad}}
        )
        assert saved.status_code in {400, 422}
    # Saved with the settings, and read back within 80 to 100 %.
    path = tmp_path / "settings.json"
    Settings(watched_threshold=90).save(path)
    assert Settings.load(path).watched_threshold == 90
    for stored, expected in ((50, 80), (120, 100), ("x", 95), (True, 95)):
        path.write_text(json.dumps({"watched_threshold": stored}))
        assert Settings.load(path).watched_threshold == expected
