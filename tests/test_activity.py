"""Activité: the Owner's figures, what each player streams, and a Member's own line only."""

from datetime import date, datetime, time, timedelta
from types import SimpleNamespace

from fastapi.testclient import TestClient

from tests.test_media_api import login, media_app, scan
from tests.test_members_signin import member, sign_in
from torrentlinker import activity
from torrentlinker.accounts import Permission


def test_windows_and_counters_make_trends_from_what_is_recorded(tmp_path):
    today = date(2026, 12, 16)
    current, previous = activity.window(today, 7)
    assert (current[0], current[-1], previous[-1]) == ("2026-12-10", "2026-12-16", "2026-12-09")
    assert len(current) == len(previous) == 7

    records = activity.DailyRecords(tmp_path / "activity.sqlite")
    assert records.first_day("watched") is None
    records.record("2026-12-15", "watched", 3)
    records.record("2026-12-15", "watched", 4)  # the day's last reading stands
    assert records.series("watched", ["2026-12-14", "2026-12-15", "2026-12-16"]) == [None, 4, None]
    assert records.first_day("watched") == "2026-12-15"

    assert activity.forward_fill([None, 5, None, 9]) == [None, 5, 5, 9]
    assert activity.days_until_full([100, 90], ["2026-12-10", "2026-12-12"], 90) == 18
    assert activity.days_until_full([100, 100], ["2026-12-10", "2026-12-12"], 100) is None
    assert activity.days_until_full([None, 90], ["2026-12-10", "2026-12-12"], 90) is None


def report(item, position, paused=False):
    return {
        "queue": [item],
        "current_id": item,
        "index": 0,
        "position": position,
        "duration": 100,
        "paused": paused,
        "volume": 1,
    }


def test_a_playing_session_adds_its_bitrate_times_its_elapsed_time(tmp_path, monkeypatch):
    app, _ = media_app(tmp_path, members_enabled=True)
    clock = [datetime.combine(date.today(), time(12)).timestamp()]  # noon: no midnight crossing
    monkeypatch.setattr("torrentlinker.media_usage.time", SimpleNamespace(time=lambda: clock[0]))
    with TestClient(app) as browser:
        login(browser)
        scan(browser)
        item = browser.get("/api/media?kind=music").json()["rows"][0]
        opened = browser.post("/api/media/sessions", json={"client_id": "default"}).json()
        player = "/api/media/sessions/" + opened["id"]

        def send(position, paused=False):
            body = {"token": opened["token"], "report": report(item["id"], position, paused)}
            assert browser.post(player, json=body).is_success

        send(0)  # first report: nothing elapsed yet
        clock[0] += 4
        send(4)
        clock[0] += 60  # a closed tab is a gap, not watching time
        send(10)
        clock[0] += 3
        send(13, paused=True)  # paused: nothing counted

        figures = browser.get("/api/activity", params={"days": 7}).json()
        [owner] = [row for row in figures["members"] if row["owner"]]
        assert owner["seconds"] == 4 + 10  # the 60 s silence counts for at most MAX_GAP
        assert owner["bytes"] > 0
        assert owner["requests"] == 0

        send(20)
        live = browser.get("/api/activity/now").json()["players"]
        assert [(p["title"], p["transcoding"]) for p in live] == [(item["title"], False)]
        assert live[0]["bitrate"] > 0
        assert browser.get("/api/media/players").json()["players"][0]["bitrate"] > 0


def test_a_member_sees_only_their_own_line_and_nothing_else(tmp_path):
    app, _ = media_app(tmp_path, members_enabled=True)
    with TestClient(app) as browser:
        login(browser)
        member(app, "alpha", Permission.MUSIC)
        member(app, "beta", Permission.MUSIC)
        full = browser.get("/api/activity", params={"days": 30}).json()
        assert {row["name"] for row in full["members"]} == {"", "Alpha", "Beta"}
        assert {"library", "disk", "freed"} <= {card["key"] for card in full["indicators"]}
        # What Profile, Community and the Catalogue already show is not repeated here.
        assert not {"uploaded", "ratio", "buffer", "seeding", "community", "catalogue"} & {
            card["key"] for card in full["indicators"]
        }
        assert browser.get("/api/activity", params={"days": 5}).status_code == 400

        assert sign_in(browser, "alpha").is_success
        own = browser.get("/api/activity", params={"days": 7}).json()
        assert [row["name"] for row in own["members"]] == ["Alpha"]
        assert set(own) == {"days", "members"}
        assert browser.get("/api/activity/now").status_code == 403


def test_the_day_records_what_cannot_be_read_back_later(tmp_path):
    app, _ = media_app(tmp_path)
    with TestClient(app) as browser:
        login(browser)
        browser.get("/api/activity", params={"days": 7})
        records = activity.DailyRecords(tmp_path / "config" / "activity.sqlite")
        today = date.today()
        days = [(today - timedelta(days=n)).isoformat() for n in (1, 0)]
        assert records.series("watched", days)[1] == 0
        assert records.series("disk_free", days)[1] > 0
        cards = {
            c["key"]: c
            for c in browser.get("/api/activity", params={"days": 7}).json()["indicators"]
        }
        assert cards["watched"]["since"] == today.isoformat()  # one day: still collecting
        assert cards["watched"]["spark"] is None
