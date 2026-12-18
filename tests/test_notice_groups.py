"""The Notifications page and bell list lines: one per ask or batch, current state, read by ids."""

import time
from types import SimpleNamespace

import pytest

from torrentlinker.accounts import OWNER, Accounts, Permission
from torrentlinker.member_notifications import RETENTION_DAYS, Notifications
from torrentlinker.member_requests import FilmAsk, Release, Requests


@pytest.fixture
def store(tmp_path):
    accounts = Accounts(tmp_path)
    requests = Requests(accounts)
    vault = {}
    secrets = SimpleNamespace(get=lambda key: vault.get(key, ""), update=vault.update)
    approval = SimpleNamespace(
        refresh=lambda requests: None, margin=lambda pending: {"capacity": 0, "downloading": 0}
    )
    notices = Notifications(accounts, secrets, requests, approval)
    yield accounts, requests, notices
    accounts.close()


def season(requests, account, number, now, ask_id="", title="Invincible"):
    ask = FilmAsk(
        f"tv-{title}-{account}:{number}", f"{title} · saison {number}", "2021", 0, ask_id=ask_id
    )
    return requests.ask_film(account, ask, now=now)["id"]


def lines(notices, account):
    return notices.grouped(account)["groups"]


def test_the_seasons_of_one_ask_are_one_line_with_the_current_state(store):
    accounts, requests, notices = store
    lea = accounts.create("Léa", "lea", {Permission.REQUEST})
    now = time.time()
    ids = [season(requests, lea, n, now + n, ask_id="ask-1") for n in (1, 2, 3)]
    notices.collect()
    [line] = lines(notices, OWNER)
    assert line["kind"] == "ask" and line["who"] == "Léa" and line["title"] == "Invincible"
    assert line["seasons"] == [1, 2, 3] and line["state"] == "pending" and line["new"]
    assert [i["title"] for i in line["items"]] == [f"Invincible · saison {n}" for n in (1, 2, 3)]
    assert line["target"] == {"page": "requests", "ask": "ask-1", "request": ids[0]}
    # The state is the ask's now, not the one of the event that made the line.
    for identifier in ids:
        requests.move(identifier, "accepted", OWNER)
    notices.collect()
    [line] = lines(notices, OWNER)
    assert line["state"] == "accepted" and {i["state"] for i in line["items"]} == {"accepted"}
    requests.move(ids[0], "available", OWNER)
    assert lines(notices, OWNER)[0]["state"] == "partial"
    assert notices.grouped(OWNER)["groups"][0]["created"] >= now


def test_rows_without_an_ask_id_join_when_the_same_member_asks_the_same_title_within_a_minute(
    store,
):
    accounts, requests, notices = store
    lea = accounts.create("Léa", "lea", {Permission.REQUEST})
    alex = accounts.create("Alex", "alex", {Permission.REQUEST})
    start = time.time() - 1000
    season(requests, lea, 1, start)
    season(requests, lea, 2, start + 40)  # within 60 s of the previous row
    season(requests, lea, 3, start + 101)  # over 60 s after the second: a new ask
    season(requests, alex, 1, start + 41)  # another member
    season(requests, lea, 1, start + 42, title="Severance")  # another title
    notices.collect()
    found = {(line["who"], line["title"]): line for line in lines(notices, OWNER)}
    assert len(lines(notices, OWNER)) == 4
    assert found[("Alex", "Invincible")]["seasons"] == [1]
    assert found[("Léa", "Severance")]["seasons"] == [1]
    assert sorted(
        line["seasons"]
        for line in lines(notices, OWNER)
        if line["title"] == "Invincible" and line["who"] == "Léa"
    ) == [[1, 2], [3]]


def test_unread_counts_lines_and_reading_by_ids_marks_only_those_lines(store):
    accounts, requests, notices = store
    lea = accounts.create("Léa", "lea", {Permission.REQUEST})
    now = time.time()
    for n in (1, 2, 3, 4):
        season(requests, lea, n, now + n, ask_id="a")
    season(requests, lea, 1, now + 500, ask_id="b", title="Severance")
    notices.collect()
    groups = lines(notices, OWNER)
    assert len(groups) == 2 and sum(g["new"] for g in groups) == 2  # 5 notices, 2 lines
    assert notices.listing(OWNER)["unread"] == 5
    ask = next(g for g in groups if g["title"] == "Invincible")
    notices.seen(OWNER, ask["ids"])
    assert [g["title"] for g in lines(notices, OWNER) if g["new"]] == ["Severance"]
    notices.seen(OWNER)
    assert not any(g["new"] for g in lines(notices, OWNER))


def test_a_member_never_reads_or_marks_another_accounts_notices(store):
    accounts, requests, notices = store
    lea = accounts.create("Léa", "lea", {Permission.REQUEST})
    alex = accounts.create("Alex", "alex", {Permission.REQUEST})
    notices.emit(lea, "accepted", "Dune", "accepted")
    notices.emit(alex, "accepted", "Matrix", "accepted")
    assert [g["title"] for g in lines(notices, lea)] == ["Dune"]
    assert [g["title"] for g in lines(notices, alex)] == ["Matrix"]
    notices.seen(alex, lines(notices, lea)[0]["ids"])  # Léa's ids, sent by Alex
    assert lines(notices, lea)[0]["new"]


def test_cross_seed_events_of_one_minute_are_one_batch_without_english_states(store):
    accounts, _requests, notices = store
    base = time.time() - 3600
    for n in range(3):
        notices.emit(OWNER, "cross-added", f"Torrent {n}", "Added and verified", dedup=f"a{n}")
    notices.emit(
        OWNER,
        "cross-orphan",
        "Lost",
        "Its data disappeared",
        note="Its files are missing from disk",
        dedup="o",
    )
    with notices.lock, notices.db:
        notices.db.execute(
            "UPDATE notices SET created=created-3600 "
            "WHERE event='cross-added' AND title='Torrent 2'"
        )
    groups = lines(notices, OWNER)
    added = [g for g in groups if g["event"] == "cross-added"]
    assert sorted(g["count"] for g in added) == [1, 2] and all(g["kind"] == "batch" for g in added)
    assert all(g["who"] == "" and g["category"] == "torrents" for g in groups)
    assert "Added and verified" not in str(groups) and "Its data disappeared" not in str(groups)
    assert base < time.time()


def test_a_system_cancel_tells_the_member_and_not_the_approvers(store):
    accounts, requests, notices = store
    lea = accounts.create("Léa", "lea", {Permission.REQUEST})
    approver = accounts.create("Bob", "bob", {Permission.APPROVE})
    identifier = season(requests, lea, 202, time.time())
    notices.collect()
    assert [g["state"] for g in lines(notices, OWNER)] == ["pending"]
    requests._cancel_impossible_seasons()
    notices.collect()
    [mine] = lines(notices, lea)
    assert mine["event"] == "request-cancelled" and mine["mine"] and mine["state"] == "cancelled"
    assert "Saison inexistante" in mine["items"][0]["note"]
    assert mine["target"] == {"page": "media", "drawer": "requests"}
    # The approvers' line keeps its single "new request", now cancelled; no cancel notice.
    for account in (OWNER, approver):
        [theirs] = lines(notices, account)
        assert theirs["event"] == "new-request" and theirs["state"] == "cancelled"
        assert not any(row["event"] == "cancelled" for row in notices.listing(account)["notices"])
    assert identifier


def test_a_members_own_cancel_still_tells_the_approvers(store):
    accounts, requests, notices = store
    lea = accounts.create("Léa", "lea", {Permission.REQUEST})
    approver = accounts.create("Bob", "bob", {Permission.APPROVE})
    row = requests.ask(lea, Release("a" * 40, "Film.2025", 100, "Film", "2025"))
    requests.cancel(lea, row["id"])
    notices.collect()
    for account in (OWNER, approver):
        events = {n["event"] for n in notices.listing(account)["notices"]}
        assert events == {"new-request", "cancelled"}
    assert notices.listing(lea)["notices"] == []


def test_read_notices_older_than_ninety_days_are_purged_and_unread_ones_stay(store):
    accounts, _requests, notices = store
    lea = accounts.create("Léa", "lea", {Permission.REQUEST})
    for n in range(3):
        notices.emit(lea, "accepted", f"Film {n}", "accepted")
    old = time.time() - (RETENTION_DAYS + 1) * 86400
    with notices.lock, notices.db:
        notices.db.execute("UPDATE notices SET created=?", (old,))
    notices.seen(lea, [notices.listing(lea)["notices"][0]["id"]])
    assert notices.purge() == 1
    assert len(notices.listing(lea)["notices"]) == 2
    with notices.lock, notices.db:
        notices.db.execute("UPDATE notices SET created=?, seen=1", (time.time() - 86400,))
    assert notices.purge() == 0


@pytest.fixture
def server(tmp_path):
    from tests.test_members_requests import server as requests_server

    yield from requests_server.__wrapped__(tmp_path)


def test_the_listing_route_groups_and_reads_by_ids_without_touching_other_accounts(server):
    from tests.test_members_signin import member, sign_in
    from tests.test_web_jobs import login

    app, browser = server
    member(app, "lea", Permission.FILMS, Permission.REQUEST)
    sign_in(browser, "lea")
    assert browser.post("/api/requests", json={"film": "tmdb-7"}).status_code == 200
    browser.cookies.clear()
    login(browser)
    data = browser.get("/api/notifications").json()
    assert data["unread"] == 1 and data["retention_days"] == 90
    [line] = data["groups"]
    assert line["who"] == "Lea" and line["state"] == "pending" and line["new"]
    assert browser.post("/api/notifications/seen", json={"ids": []}).is_success
    assert browser.get("/api/notifications").json()["unread"] == 1
    assert browser.post("/api/notifications/seen", json={"ids": line["ids"]}).is_success
    again = browser.get("/api/notifications").json()
    assert again["unread"] == 0 and not again["groups"][0]["new"]
    # The old route keeps working: no body reads everything.
    app.state.notifications.emit(OWNER, "locked", "Alex", "Sign-in locked")
    assert browser.get("/api/notifications").json()["unread"] == 1
    assert browser.post("/api/notifications/seen").is_success
    assert browser.get("/api/notifications").json()["unread"] == 0
