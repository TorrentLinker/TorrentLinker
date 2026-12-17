"""Demandes, one Member ask at a time: its key and scope, airing seasons, and an answer that sends
only the checked rows, follows the series and refuses or keeps the rest. Nothing leaves the test."""

import json
import time

import pytest
from fastapi.testclient import TestClient

from tests.film_support import request_storage_snapshot
from tests.test_members_signin import member, sign_in
from tests.test_web_jobs import login
from torrentlinker import series_airing as airing
from torrentlinker.accounts import Accounts, Permission
from torrentlinker.member_follows import MemberFollows
from torrentlinker.member_requests import FilmAsk, Requests
from torrentlinker.web.app import create_app

GB = 10**9
TKEY = '["severance", "2022"]'
ONE, TWO = f"{1:040x}", f"{2:040x}"


def add(db, number, name, pack, seasons, season=0, episode=0, size=30 * GB, seeders=20):
    db.execute(
        "INSERT OR REPLACE INTO series_release (tracker, infohash, name, size, seeders, category,"
        " kind, position, tkey, title, year, pack, seasons, season, episode)"
        " VALUES ('c411', ?, ?, ?, ?, 5000, 'series', 0, ?, 'Severance', '2022', ?, ?, ?, ?)",
        (f"{number:040x}", name, size, seeders, TKEY, pack, json.dumps(seasons), season, episode),
    )


@pytest.fixture
def server(tmp_path, monkeypatch):
    app = create_app(
        tmp_path, members_enabled=True, password="test-password-long", monitor_verifications=False
    )
    app.state.request_storage.snapshot = request_storage_snapshot
    sent = app.state.sent = []
    monkeypatch.setattr(app.state.request_approval, "send", lambda *args: sent.append(args))
    media = app.state.agent_service.media
    with media.lock, media.db:
        db = media.db
        add(db, 1, "Severance.S01.MULTi.1080p", "season", [1])
        add(db, 2, "Severance.S02.MULTi.1080p", "season", [2])
        add(db, 3, "Severance.S03E01.MULTi.1080p", "episode", [3], 3, 1)
        db.execute(
            "INSERT OR REPLACE INTO series_title VALUES (?, '95396', 0, ?)", (TKEY, time.time())
        )
        db.execute(
            "INSERT OR REPLACE INTO series_meta (tmdb, title, original_title, year, overview,"
            " genres, status, rating, poster, fetched) VALUES ('95396', 'Severance', 'Severance',"
            " '2022', 'x', '[\"Drame\"]', 'Returning Series', '12', '', 0)"
        )
        for n in (1, 2, 3):
            db.execute(
                "INSERT OR REPLACE INTO series_season VALUES ('95396', ?, ?, 2)", (n, f"S{n}")
            )
            for e in (1, 2):
                db.execute(
                    "INSERT OR REPLACE INTO series_episode (tmdb,season,episode,title,overview)"
                    " VALUES ('95396', ?, ?, 'T', 'o')",
                    (n, e),
                )
    with TestClient(app) as browser:
        browser.headers["X-TorrentLinker"] = "1"
        yield app, browser


def ask(app, browser, seasons, **extra):
    """Léa asks for these seasons of the series; the Approver is signed in afterwards."""
    member(app, "lea", Permission.SERIES, Permission.REQUEST)
    assert sign_in(browser, "lea").status_code == 200
    made = browser.post(
        "/api/requests/series", json={"series": "tv-95396", "seasons": seasons, **extra}
    )
    assert made.status_code == 200, made.text
    browser.cookies.clear()
    login(browser)
    return made.json()["requests"]


def review(browser):
    return {r["film"]: r for r in browser.get("/api/requests/review").json()["requests"]}


def answer(browser, rows, sends, **body):
    return browser.post(
        "/api/requests/asks/answer",
        json={"ask": [r["id"] for r in rows], "sends": sends, **body},
    )


def pack(row, infohash):
    return {"id": row["id"], "infohash": infohash, "covered_request_ids": [row["id"]]}


# -- the key and the scope of an ask -----------------------------------------------------------


def test_the_season_rows_of_one_ask_share_a_key_and_a_scope(server):
    app, browser = server
    ask(app, browser, [1, 2, 3], follow=True)
    rows = review(browser)
    one, two = rows["tv-95396:1"], rows["tv-95396:2"]
    assert one["ask_id"] and one["ask_id"] == two["ask_id"]
    assert one["scope"] == two["scope"] == "series"  # every season of the series was in it
    assert one["follow_requested"] is True


def test_asking_some_seasons_is_a_scope_of_seasons(server):
    app, browser = server
    ask(app, browser, [1])
    row = review(browser)["tv-95396:1"]
    assert row["scope"] == "seasons" and row["follow_requested"] is False


def test_an_ask_made_before_the_key_existed_is_grouped_by_member_series_and_time(server):
    app, browser = server
    ask(app, browser, [1, 2])
    requests = app.state.requests
    with requests.db:
        requests.db.execute("UPDATE requests SET ask_id=NULL, scope=NULL")
    rows = review(browser)
    one, two = rows["tv-95396:1"], rows["tv-95396:2"]
    assert one["ask_id"].startswith("legacy-") and one["ask_id"] == two["ask_id"]
    # Seasons 1 and 2 of three known (3 holds episodes): some seasons, not the whole series.
    assert one["scope"] == "seasons"


def test_legacy_keys_split_members_and_asks_more_than_two_seconds_apart():
    def row(identifier, account, season, created):
        return {"id": identifier, "account": account, "film": f"tv-a:{season}", "created": created}

    rows = [
        row("a1", "lea", 1, 100.0), row("a2", "lea", 2, 101.5),   # one ask
        row("b1", "lea", 3, 110.0),                               # another, later
        row("c1", "max", 1, 100.0),                               # another Member
        {"id": "f1", "account": "lea", "film": "tmdb-1", "created": 100.0},  # not a season
    ]  # fmt: skip
    keys = airing.ask_keys(rows, lambda r: r["film"].split(":")[0] if ":" in r["film"] else None)
    assert keys["a1"] == keys["a2"] and len({keys["a1"], keys["b1"], keys["c1"]}) == 3
    assert "f1" not in keys
    assert airing.ask_keys([{**rows[0], "ask_id": "stored"}], lambda r: "tv-a") == {"a1": "stored"}


def test_the_scope_of_an_old_ask_is_the_whole_series_when_every_known_season_is_in_it():
    assert airing.infer_scope({1, 2, 3, 4, 202}, {1, 2, 3, 4}) == "series"
    assert airing.infer_scope({1, 2}, {1, 2, 3}) == "seasons"
    assert airing.infer_scope({1}, {1}) == "seasons"  # one season: a season, not "the series"


# -- airing and impossible seasons --------------------------------------------------------------

NOW = 1_800_000_000.0


def release(infohash, pack, seasons=(), season=0, episode=0, seeders=5, size=GB):
    return {
        "infohash": infohash, "pack": pack, "seasons": list(seasons), "season": season,
        "episode": episode, "seeders": seeders, "size": size, "tracker": "c411",
    }  # fmt: skip


def on_air(days_ago=3):
    """Seasons 1 packed; season 2 as three episodes, the last published `days_ago` days ago."""
    releases = [release("p1", "season", [1])] + [
        release(f"e{n}", "episode", season=2, episode=n, size=2 * GB) for n in (1, 2, 3)
    ]
    published = {f"e{n}": NOW - (days_ago + 7 * (3 - n)) * 86400 for n in (1, 2, 3)}
    return releases, published


def kinds(releases, published, seasons, **kw):
    states = airing.season_states(releases, seasons, published, now=NOW, **kw)
    return {n: s["kind"] for n, s in states.items()}


def test_a_series_whose_last_season_has_recent_episodes_and_no_pack_is_airing():
    releases, published = on_air()
    assert kinds(releases, published, [1, 2, 3, 4, 202]) == {
        1: "pack", 2: "airing", 3: "unaired", 4: "impossible", 202: "impossible",
    }  # fmt: skip
    season = airing.season_states(releases, [2], published, now=NOW)[2]["episodes"]
    assert season["count"] == 3 and season["size"] == 6 * GB
    assert season["last"] == NOW - 3 * 86400


def test_a_series_with_old_episodes_or_a_full_pack_is_not_airing():
    releases, published = on_air(days_ago=40)
    assert kinds(releases, published, [2, 3]) == {2: "none", 3: "none"}
    packed = [*releases, release("p2", "season", [2])]
    recent, dates = on_air()
    assert kinds([*recent, release("p2", "season", [2])], dates, [2]) == {2: "pack"}
    assert kinds(packed, published, [2]) == {2: "pack"}


def test_an_intégrale_covers_the_seasons_it_names_or_all_when_it_names_none():
    releases = [release("c", "complete", [1, 2]), release("d", "complete", [])]
    assert kinds(releases[:1], {}, [1, 2, 3]) == {1: "pack", 2: "pack", 3: "impossible"}
    assert kinds(releases[1:], {}, [1, 9]) == {1: "pack", 9: "pack"}


def test_tmdb_status_decides_when_there_is_one_else_the_trackers_do():
    releases, published = on_air(days_ago=40)
    assert kinds(releases, published, [2], status="Returning Series") == {2: "airing"}
    recent, dates = on_air()
    assert kinds(recent, dates, [2], status="Ended") == {2: "none"}
    assert airing.is_airing(recent, dates, now=NOW) and not airing.is_airing(recent, {}, now=NOW)


def test_one_above_the_last_season_is_unaired_only_when_airing_and_more_is_impossible():
    releases = [release("p1", "season", [1]), release("p2", "season", [2])]
    assert kinds(releases, {}, [3, 4]) == {3: "none", 4: "impossible"}
    assert kinds(releases, {}, [3, 4], status="In Production") == {3: "unaired", 4: "impossible"}


def test_the_review_says_which_seasons_are_airing_unaired_or_impossible(server):
    app, browser = server
    ask(app, browser, [1, 2])
    key = review(browser)["tv-95396:1"]["ask_id"]
    requests = app.state.requests
    account = requests.db.execute("SELECT account FROM requests").fetchone()[0]
    for n in (3, 4, 9):  # no pack: what a stored ask may still hold
        requests.ask_film(
            account,
            FilmAsk(f"tv-95396:{n}", f"Severance · saison {n}", "2022", 0, key, "seasons"),
        )
    rows = review(browser)
    assert "airing" not in rows["tv-95396:1"]  # a pack: the Approver picks it
    assert rows["tv-95396:3"]["airing"] == "airing" and rows["tv-95396:3"]["episodes"]["count"] == 1
    assert rows["tv-95396:4"]["airing"] == "unaired"
    assert rows["tv-95396:9"]["airing"] == "impossible"
    assert {rows[f"tv-95396:{n}"]["ask_id"] for n in (1, 3, 9)} == {rows["tv-95396:1"]["ask_id"]}


# -- answering one ask --------------------------------------------------------------------------


def test_only_the_checked_season_is_sent_and_the_other_stays_pending(server):
    app, browser = server
    ask(app, browser, [1, 2])
    rows = review(browser)
    one, two = rows["tv-95396:1"], rows["tv-95396:2"]
    done = answer(browser, [one, two], [pack(one, ONE)])
    assert done.status_code == 200, done.text
    after = review(browser)
    assert after["tv-95396:1"]["state"] == "sent"
    assert after["tv-95396:2"]["state"] == "pending"  # never swept up with its sibling
    assert [args[0] for args in app.state.sent] == [ONE]


def test_leftover_rows_are_kept_pending_unless_the_approver_refuses_them(server):
    app, browser = server
    ask(app, browser, [1, 2])
    one, two = (review(browser)[f"tv-95396:{n}"] for n in (1, 2))
    kept = answer(browser, [one, two], [pack(one, ONE)], leftover="keep", leftover_ids=[two["id"]])
    assert kept.status_code == 200 and review(browser)["tv-95396:2"]["state"] == "pending"
    empty = answer(browser, [two], [], leftover="refuse", leftover_ids=[two["id"]])
    assert empty.status_code == 409  # nothing to send, nothing followed: nothing is refused
    assert review(browser)["tv-95396:2"]["state"] == "pending"
    done = answer(browser, [two], [pack(two, TWO)], leftover="refuse", leftover_ids=[])
    assert done.status_code == 200 and review(browser)["tv-95396:2"]["state"] == "sent"


def test_leftover_refuse_refuses_the_rows_not_sent(server):
    app, browser = server
    ask(app, browser, [1, 2])
    one, two = (review(browser)[f"tv-95396:{n}"] for n in (1, 2))
    done = answer(
        browser, [one, two], [pack(one, ONE)], leftover="refuse", leftover_ids=[two["id"]]
    )
    assert done.status_code == 200, done.text
    after = review(browser)
    assert after["tv-95396:1"]["state"] == "sent" and after["tv-95396:2"]["state"] == "refused"


def test_a_row_outside_the_ask_is_never_touched(server):
    app, browser = server
    ask(app, browser, [1, 2])
    one, two = (review(browser)[f"tv-95396:{n}"] for n in (1, 2))
    wrong = answer(browser, [one], [pack(two, TWO)])
    assert wrong.status_code == 409
    wrong = answer(browser, [one], [pack(one, ONE)], leftover="refuse", leftover_ids=[two["id"]])
    assert wrong.status_code == 409
    assert {r["state"] for r in review(browser).values()} == {"pending"}


def test_following_by_seasons_follows_the_series_and_closes_the_seasons_it_covers(server):
    app, browser = server
    ask(app, browser, [1, 2])
    key = review(browser)["tv-95396:1"]["ask_id"]
    requests = app.state.requests
    account = requests.db.execute("SELECT account FROM requests").fetchone()[0]
    requests.ask_film(
        account, FilmAsk("tv-95396:3", "Severance · saison 3", "2022", 0, key, "seasons")
    )
    rows = review(browser)
    group = [rows[f"tv-95396:{n}"] for n in (1, 2, 3)]
    done = answer(
        browser, group, [pack(group[0], ONE), pack(group[1], TWO)],
        follow={"mode": "seasons", "seasons": [3]},
    )  # fmt: skip
    assert done.status_code == 200, done.text
    assert app.state.series_follows.following(account) == ["tv-95396"]
    after = review(browser)
    assert after["tv-95396:3"]["state"] == "cancelled"  # the follow covers it now
    assert after["tv-95396:1"]["state"] == after["tv-95396:2"]["state"] == "sent"


def test_following_by_episodes_goes_through_the_member_follow_approval(server):
    app, browser = server
    ask(app, browser, [1])
    key = review(browser)["tv-95396:1"]["ask_id"]
    requests = app.state.requests
    account = requests.db.execute("SELECT account FROM requests").fetchone()[0]
    requests.ask_film(
        account, FilmAsk("tv-95396:3", "Severance · saison 3", "2022", 0, key, "seasons")
    )
    calls = []

    class Follows:
        def follow(self, who, tmdb, **kw):
            calls.append(("follow", who, tmdb, kw, len(app.state.sent)))
            return {"id": "f1"}

        def approve(self, identifier, actor, note=""):
            calls.append(("approve", identifier, actor, len(app.state.sent)))

    app.state.member_follows = Follows()
    rows = review(browser)
    one, three = rows["tv-95396:1"], rows["tv-95396:3"]
    done = answer(
        browser, [one, three], [pack(one, ONE)], follow={"mode": "episodes", "seasons": [3]}
    )
    assert done.status_code == 200, done.text
    assert calls[0] == ("follow", account, "95396", {"episodes": True, "seasons": [3]}, 0)
    assert calls[1][:2] == ("approve", "f1") and calls[1][3] == 1  # asked before, approved after
    assert review(browser)["tv-95396:3"]["state"] == "cancelled"


def test_a_follow_the_machinery_refuses_sends_nothing(server):
    app, browser = server
    ask(app, browser, [1])
    one = review(browser)["tv-95396:1"]

    class Follows:
        def follow(self, *args, **kw):
            raise ValueError("You already follow this series.")

    app.state.member_follows = Follows()
    done = answer(browser, [one], [pack(one, ONE)], follow={"mode": "episodes", "seasons": []})
    assert done.status_code == 409 and app.state.sent == []
    assert review(browser)["tv-95396:1"]["state"] == "pending"


def test_a_series_without_a_tmdb_id_cannot_be_followed_by_episodes(server):
    app, browser = server
    member(app, "lea", Permission.SERIES, Permission.REQUEST)
    requests = app.state.requests
    account = app.state.accounts.verify("lea", "lea-password-long")
    row = requests.ask_film(account, FilmAsk("title-abc123:1", "Show · saison 1", "2020", 0, "k"))
    login(browser)
    done = answer(browser, [row], [], follow={"mode": "episodes", "seasons": [1]})
    assert done.status_code == 409 and "TMDb" in done.json()["detail"]


# -- member follows: the Trackers decide when TMDb gives no status ------------------------------


class FakeSeries:
    gate = on_sent = None

    def __init__(self, status):
        self.status = status

    def _facts(self, tmdb):
        return {"title": "Show", "year": "2025", "status": self.status, "seasons": {1, 2}}


@pytest.mark.parametrize(
    ("status", "trackers", "offered"),
    [
        ("", True, True),
        ("", False, False),
        ("Returning Series", False, True),
        ("Ended", True, False),
    ],
)
def test_a_follow_is_offered_on_tmdb_status_else_on_what_the_trackers_show(
    tmp_path, status, trackers, offered
):
    accounts = Accounts(tmp_path)
    lea = accounts.create("Léa", "lea", {Permission.REQUEST})
    follows = MemberFollows(Requests(accounts), FakeSeries(status), accounts)
    follows.tracker_airing = lambda tmdb: trackers
    if offered:
        assert follows.follow(lea, "1")["state"] == "pending"
    else:
        with pytest.raises(ValueError, match="not airing"):
            follows.follow(lea, "1")
