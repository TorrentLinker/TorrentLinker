"""A Request keeps what was found for it (ADR-0037): the snapshot is taken when the Member asks,
Demandes reads only that, Accept checks the release still exists and Approvers can search again.
Nothing leaves the test: the Catalogues are seeded rows and every live call is a counted fake."""

import time
from collections import Counter

from tests.test_members_requests import DUNE
from tests.test_members_requests import server as film_server
from tests.test_members_signin import member, sign_in
from tests.test_request_asks import ONE, TWO, add, ask, pack, review
from tests.test_request_asks import server as series_server
from tests.test_web_jobs import login
from torrentlinker import series_airing, tracker_series_view
from torrentlinker.accounts import Permission
from torrentlinker.member_requests import FilmAsk

server = series_server
films = film_server


def tripwires(app, monkeypatch) -> Counter:
    """Count every way the review used to reach the Trackers, the Indexers, the Catalogues and
    the Torrent Client's torrent list."""
    calls: Counter = Counter()
    media, approval = app.state.agent_service.media, app.state.request_approval

    def counted(owner, name):
        original = getattr(owner, name)

        def wrapper(*args, **kwargs):
            calls[name] += 1
            return original(*args, **kwargs)

        monkeypatch.setattr(owner, name, wrapper)

    for name in ("series_index", "tracker_film_detail", "tracker_entry"):
        counted(media, name)
    for name in ("refresh", "live_releases", "live_choices", "live_release"):
        counted(approval, name)
    counted(tracker_series_view, "approver_choices")
    counted(series_airing, "published_dates")
    return calls


def season_without_a_pack(app, made, number=3):
    """A season the web ask would refuse (it holds episodes only) that a stored ask may hold."""
    account = app.state.requests.db.execute("SELECT account FROM requests").fetchone()[0]
    row = app.state.requests.ask_film(
        account,
        FilmAsk(
            f"tv-95396:{number}", f"Severance · saison {number}", "2022", 0, "k" * 8, "seasons"
        ),
    )
    app.state.request_snapshots.take([row["id"]], wait=True)
    return row


def snapshot_of(app, identifier):
    return app.state.requests.snapshots([identifier]).get(identifier)


# -- taken when the Member asks ---------------------------------------------------------------


def test_a_season_ask_keeps_the_packs_the_card_and_the_airing_state(server):
    app, browser = server
    [made] = [ask(app, browser, [1])]
    one = snapshot_of(app, made[0]["id"])
    three = snapshot_of(app, season_without_a_pack(app, made)["id"])
    assert one["taken"] <= time.time() and one["film"] == "tv-95396:1"
    assert [r["hash"] for r in one["releases"]] == [ONE] and one["preselected"] == ONE
    assert one["catalogue"]["title"] == "Severance" and one["series_id"] == "tv-95396"
    assert one["tmdb"] == "95396" and one["known"] == [1, 2, 3] and "airing" not in one
    assert three["airing"] == "airing" and three["episodes"]["count"] == 1  # episodes, no pack
    assert three["releases"] == []


def test_a_film_ask_keeps_the_releases_and_the_card(films):
    app, browser = films
    member(app, "lea", Permission.FILMS, Permission.REQUEST)
    sign_in(browser, "lea")
    asked = browser.post("/api/requests", json={"film": "tmdb-7"}).json()
    snapshot = snapshot_of(app, asked["id"])
    assert [r["hash"] for r in snapshot["releases"]] == [DUNE]
    assert snapshot["preselected"] == DUNE and snapshot["catalogue"]["year"] == "2024"
    assert snapshot["catalogue"]["description"] and snapshot["in_library"] is False


def test_an_ask_whose_snapshot_fails_is_still_made(server, monkeypatch):
    app, browser = server
    snapshots = app.state.request_snapshots

    def broken(*args, **kwargs):
        raise RuntimeError("TMDb is down")

    monkeypatch.setattr(snapshots, "_compute", broken)
    made = ask(app, browser, [1])
    assert made and snapshot_of(app, made[0]["id"]) is None


def test_the_automatic_season_asks_of_a_follow_keep_a_snapshot(server):
    app, browser = server
    lea = member(app, "lea", Permission.SERIES, Permission.REQUEST)
    app.state.series_follows.follow(lea, "tv-95396")
    media = app.state.agent_service.media
    with media.lock, media.db:
        add(media.db, 4, "Severance.S03.MULTi.1080p", "season", [3])
    media._series_changed()
    assert app.state.series_follows.tick("default") == 1
    [row] = app.state.requests.review(group=False)
    snapshot = snapshot_of(app, row["id"])
    assert snapshot and [r["hash"] for r in snapshot["releases"]] == [f"{4:040x}"]


# -- read by Demandes -------------------------------------------------------------------------


def test_the_review_of_a_pending_ask_with_a_snapshot_calls_nothing(server, monkeypatch):
    app, browser = server
    made = ask(app, browser, [1, 2])
    season_without_a_pack(app, made)
    calls = tripwires(app, monkeypatch)
    rows = review(browser)
    assert sum(calls.values()) == 0, calls
    one, three = rows["tv-95396:1"], rows["tv-95396:3"]
    assert [r["hash"] for r in one["releases"]] == [ONE] and one["preselected"] == ONE
    assert one["releases"][0]["covered_request_ids"] == [one["id"]]
    assert one["catalogue"]["title"] == "Severance" and one["scope"] == "seasons"
    assert three["airing"] == "airing" and three["episodes"]["count"] == 1
    assert one["releases"][0]["torrent_note"] is None or "zen_assumptions" in one["releases"][0]


def test_the_review_of_a_film_ask_with_a_snapshot_calls_nothing(films, monkeypatch):
    app, browser = films
    member(app, "lea", Permission.FILMS, Permission.REQUEST)
    sign_in(browser, "lea")
    browser.post("/api/requests", json={"film": "tmdb-7"})
    browser.cookies.clear()
    login(browser)
    calls = tripwires(app, monkeypatch)
    [row] = browser.get("/api/requests/review").json()["requests"]
    assert sum(calls.values()) == 0, calls
    assert [r["hash"] for r in row["releases"]] == [DUNE] and row["preselected"] == DUNE
    assert row["catalogue"]["title"] == "Dune : Deuxième partie" and row["film_id"]


def test_an_answered_row_is_never_computed(server, monkeypatch):
    app, browser = server
    ask(app, browser, [1, 2])
    rows = review(browser)
    one, two = rows["tv-95396:1"], rows["tv-95396:2"]
    done = browser.post(
        "/api/requests/asks/answer",
        json={"ask": [one["id"], two["id"]], "sends": [pack(one, ONE)], "leftover": "refuse",
              "leftover_ids": [two["id"]]},
    )  # fmt: skip
    assert done.status_code == 200, done.text
    calls = tripwires(app, monkeypatch)
    after = review(browser)
    assert sum(calls.values()) == 0, calls
    sent, refused = after["tv-95396:1"], after["tv-95396:2"]
    assert sent["state"] == "sent" and sent["infohash"] == ONE and sent["release"]
    assert sent["releases"] == [] and refused["releases"] == []
    assert sent["events"] and sent["catalogue"]["title"] == "Severance"
    assert "preselected" not in sent  # the stored release is the choice
    assert sent["score"] == snapshot_of(app, sent["id"])["releases"][0]["score"]  # as found


def test_a_pending_ask_without_a_snapshot_is_built_once_then_kept(server, monkeypatch):
    app, browser = server
    made = ask(app, browser, [1, 2])
    requests = app.state.requests
    with requests.db:
        requests.db.execute("UPDATE requests SET snapshot=NULL")
    calls = tripwires(app, monkeypatch)
    first = review(browser)
    assert calls["approver_choices"] == 2 and calls["series_index"] >= 1
    assert [r["hash"] for r in first["tv-95396:1"]["releases"]] == [ONE]
    assert all(snapshot_of(app, r["id"]) for r in made)
    calls.clear()
    second = review(browser)
    assert sum(calls.values()) == 0, calls
    assert second["tv-95396:1"]["releases"] == first["tv-95396:1"]["releases"]


def test_the_review_no_longer_asks_the_client_for_its_torrents(server, monkeypatch):
    app, browser = server
    ask(app, browser, [1])
    calls = tripwires(app, monkeypatch)
    assert browser.get("/api/requests/review").status_code == 200
    assert calls["refresh"] == 0


# -- checked when the Approver accepts --------------------------------------------------------


def test_accept_refuses_a_release_that_vanished_and_sends_nothing(server):
    app, browser = server
    ask(app, browser, [1, 2])
    rows = review(browser)
    one, two = rows["tv-95396:1"], rows["tv-95396:2"]
    media = app.state.agent_service.media
    with media.lock, media.db:  # the Catalogue no longer holds season 1's pack
        media.db.execute("DELETE FROM series_release WHERE infohash=?", (ONE,))
    media._series_generation += 1
    gone = browser.post(f"/api/requests/{one['id']}/accept", json={"infohash": ONE})
    assert gone.status_code == 409 and "Search again" in gone.json()["detail"]
    ask_gone = browser.post(
        "/api/requests/asks/answer",
        json={"ask": [one["id"], two["id"]], "sends": [pack(one, ONE)]},
    )
    assert ask_gone.status_code == 409 and "Search again" in ask_gone.json()["detail"]
    assert app.state.sent == []
    assert {r["state"] for r in review(browser).values()} == {"pending"}
    # What is still there is still sent.
    assert browser.post(f"/api/requests/{two['id']}/accept", json={"infohash": TWO}).is_success
    assert [args[0] for args in app.state.sent] == [TWO]


def test_accept_refuses_a_film_release_that_vanished(films):
    app, browser = films
    member(app, "lea", Permission.FILMS, Permission.REQUEST)
    sign_in(browser, "lea")
    asked = browser.post("/api/requests", json={"film": "tmdb-7"}).json()
    media = app.state.agent_service.media
    with media.lock, media.db:
        media.db.execute("DELETE FROM film_release")
    media._film_generation = getattr(media, "_film_generation", 0) + 1
    browser.cookies.clear()
    login(browser)
    gone = browser.post(f"/api/requests/{asked['id']}/accept", json={"infohash": DUNE})
    assert gone.status_code == 409 and "Search again" in gone.json()["detail"]
    assert app.state.requests.get(asked["id"])["state"] == "pending"


# -- searching again --------------------------------------------------------------------------


def test_searching_again_takes_the_snapshot_afresh(server):
    app, browser = server
    made = ask(app, browser, [1, 2])
    ids = [r["id"] for r in made]
    requests = app.state.requests
    before = snapshot_of(app, ids[0])
    with requests.db:  # something stale: the page would show it until asked again
        requests.db.execute("UPDATE requests SET snapshot='{}'")
    result = browser.post("/api/requests/asks/refresh", json={"ask": ids})
    assert result.status_code == 200, result.text
    assert result.json()["refreshed"] == 2
    after = snapshot_of(app, ids[0])
    assert [r["hash"] for r in after["releases"]] == [ONE] and after["taken"] >= before["taken"]
    assert browser.post("/api/requests/asks/refresh", json={"ask": ["nope"]}).status_code == 404
    done = browser.post(
        "/api/requests/asks/answer", json={"ask": ids, "sends": [pack(made[0], ONE)]}
    )
    assert done.status_code == 200
    again = browser.post("/api/requests/asks/refresh", json={"ask": [made[0]["id"]]})
    assert again.status_code == 409  # an answered ask is not searched again


def test_only_an_approver_searches_again(server):
    app, browser = server
    made = ask(app, browser, [1])
    member(app, "max", Permission.REQUEST)
    browser.cookies.clear()
    assert sign_in(browser, "max").status_code == 200
    assert (
        browser.post("/api/requests/asks/refresh", json={"ask": [made[0]["id"]]}).status_code == 403
    )


# -- a season the old parser invented ---------------------------------------------------------


def test_startup_cancels_pending_seasons_above_99_and_leaves_the_rest(tmp_path):
    from torrentlinker.accounts import Accounts
    from torrentlinker.member_requests import Requests

    accounts = Accounts(tmp_path)
    lea = accounts.create("Léa", "lea", {Permission.REQUEST})
    requests = Requests(accounts)
    ask = lambda n: requests.ask_film(  # noqa: E731
        lea, FilmAsk(f"title-67d17453281e4933:{n}", f"Invincible · saison {n}", "2021", 0)
    )
    bad, good, done = ask(202), ask(2), ask(303)
    requests.move(done["id"], "refused", "owner")
    for _ in range(2):  # every startup
        Requests(accounts)
        assert requests.get(bad["id"])["state"] == "cancelled"
        assert requests.get(good["id"])["state"] == "pending"
        assert requests.get(done["id"])["state"] == "refused"
    found = requests.get(bad["id"])
    assert found["answer"] == "Saison inexistante : S02E02 avait été lu comme saison 202."
    assert found["unread"]
    assert len(requests.review(group=False)) == 3
    accounts.close()
