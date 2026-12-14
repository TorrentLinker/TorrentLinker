"""Members follow airing series with automatic download (#280; ADR-0034), at the web API seam:
one approval, a charge of the real size split between the followers, a wait for the Approver over
quota, and a stop. TMDb, the Indexers and qBittorrent are fakes; nothing leaves the test."""
# ruff: noqa: F811

from __future__ import annotations

from types import SimpleNamespace

import pytest

from tests.test_follows import GB, until
from tests.test_follows_series import SHOW, Catalogue, SeriesTmdb
from tests.test_members_signin import member, sign_in
from tests.test_title_requests import as_owner, house  # noqa: F401
from torrentlinker.accounts import Caps, Permission

EP = int(1.5 * GB)  # an episode's size in the Catalogue
ALLOWED = (Permission.REQUEST, Permission.SERIES)


@pytest.fixture
def lodge(house, tmp_path):  # noqa: F811
    app, browser, client, infohash, indexers = house
    service = app.state.agent_service
    service.media.tmdb_client = lambda key: SeriesTmdb()
    shim = SimpleNamespace(
        service=service, tmp=tmp_path, indexers=indexers, films=tmp_path / "media",
        client=client, follows=service.feed_control.follows, browser=browser,
    )  # fmt: skip
    shim.catalogue = Catalogue(shim)
    shim.app = app
    return shim


def follow(lodge, name, **body):
    sign_in(lodge.browser, name)
    return lodge.browser.post("/api/member-follows", json={"tmdb_id": SHOW, **body})


def approve_all(lodge):
    as_owner(lodge.browser)
    pending = lodge.browser.get("/api/member-follows/review").json()["follows"]
    for row in pending:
        if row["state"] == "pending":
            done = lodge.browser.post(f"/api/member-follows/{row['id']}/approve", json={})
            assert done.status_code == 200, done.text


def charged(lodge, name):
    sign_in(lodge.browser, name)
    body = lodge.browser.get("/api/requests").json()
    return [r for r in body["requests"] if r["origin"] == "follow"], body["quota"]


def test_a_member_is_offered_a_follow_for_an_airing_series_and_it_waits_for_the_approver(lodge):
    member(lodge.app, "lea", *ALLOWED)
    made = follow(lodge, "lea", episodes=True)
    assert made.status_code == 200, made.text
    assert made.json()["state"] == "pending" and made.json()["episodes"] is True
    lodge.catalogue.episode(2, 1)
    lodge.follows.tick()
    assert lodge.client.downloads == []  # nothing goes before the Approver approves
    assert follow(lodge, "lea").status_code == 409  # one follow per Member and series


def test_review_marks_the_owners_existing_series_follow_as_free(lodge):
    member(lodge.app, "lea", *ALLOWED)
    assert follow(lodge, "lea").is_success
    as_owner(lodge.browser)
    assert (
        lodge.browser.get("/api/member-follows/review").json()["follows"][0]["owner_follows"]
        is False
    )
    assert lodge.browser.post("/api/follows/series", json={"tmdb": SHOW}).is_success
    assert (
        lodge.browser.get("/api/member-follows/review").json()["follows"][0]["owner_follows"]
        is True
    )


ORIGINAL = SeriesTmdb.details


def ended(self, tmdb_id, media_type):
    info = ORIGINAL(self, tmdb_id, media_type)
    info.raw["status"] = "Ended"
    return info


def test_a_series_that_is_not_airing_is_not_followed_automatically(lodge, monkeypatch):
    monkeypatch.setattr(SeriesTmdb, "details", ended)
    member(lodge.app, "lea", *ALLOWED)
    refused = follow(lodge, "lea")
    assert refused.status_code == 409 and "not airing" in refused.json()["detail"]


def test_after_one_approval_a_new_episode_downloads_without_the_approver(lodge):
    member(lodge.app, "lea", *ALLOWED)
    follow(lodge, "lea", episodes=True)
    approve_all(lodge)
    one = lodge.catalogue.episode(2, 1)
    lodge.follows.tick()
    until(lambda: lodge.client.downloads == [one])
    two = lodge.catalogue.episode(2, 2)
    lodge.follows.tick()  # no further approval
    until(lambda: lodge.client.downloads == [one, two])
    rows, quota = charged(lodge, "lea")
    assert len(rows) == 2 and quota["requests_left"] is None  # no caps set: nothing refused


def test_two_members_following_a_series_are_each_charged_half_an_episode(lodge):
    for name in ("lea", "hugo"):
        member(lodge.app, name, *ALLOWED)
        follow(lodge, name, episodes=True)
    approve_all(lodge)
    one = lodge.catalogue.episode(2, 1)
    lodge.follows.tick()
    until(lambda: lodge.client.downloads == [one])
    for name in ("lea", "hugo"):
        [row] = charged(lodge, name)[0]
        assert row["size"] == EP // 2
        assert not {"infohash", "release", "chosen_size", "quoted"} & set(row)
        assert "Severance.S02E01" not in lodge.browser.get("/api/requests").text


@pytest.mark.parametrize("exact_caps", [False, True], ids=["charges", "quota-admission"])
def test_an_odd_episode_charges_its_extra_byte_only_once(lodge, exact_caps):
    expected = {"lea": EP // 2 + 1, "hugo": EP // 2}
    for name, share in expected.items():
        account = member(lodge.app, name, *ALLOWED)
        if exact_caps:
            lodge.app.state.accounts.set_caps(account, Caps(bytes_per_week=share))
        assert follow(lodge, name, episodes=True).is_success
    approve_all(lodge)
    one = lodge.catalogue.episode(2, 1, size=EP + 1)
    lodge.follows.tick()
    until(lambda: lodge.client.downloads == [one])
    for name, share in expected.items():
        rows, quota = charged(lodge, name)
        [row] = rows
        assert row["size"] == share
        if exact_caps:
            assert quota["bytes_left"] == 0


def test_a_member_over_quota_sees_the_download_wait_for_the_approver(lodge):
    lea = member(lodge.app, "lea", *ALLOWED)
    lodge.app.state.accounts.set_caps(lea, Caps(bytes_per_week=GB // 2))
    follow(lodge, "lea", episodes=True)
    approve_all(lodge)
    one = lodge.catalogue.episode(2, 1)
    lodge.follows.tick()
    assert lodge.client.downloads == []
    sign_in(lodge.browser, "lea")
    [mine] = lodge.browser.get("/api/member-follows").json()["follows"]
    assert mine["waiting_for_approver"] == 1
    assert "Severance.S02E01" not in str(mine) and "size" not in mine
    as_owner(lodge.browser)
    [held] = lodge.browser.get("/api/member-follows/review").json()["waiting"]
    assert held["target"] == "s2e1" and held["members"] == ["Lea"] and held["size"] == EP
    sent = lodge.browser.post(
        f"/api/member-follows/series/{held['series_id']}/send", json={"target": "s2e1"}
    )
    assert sent.status_code == 200, sent.text
    until(lambda: lodge.client.downloads == [one])
    [row] = charged(lodge, "lea")[0]  # still charged, beyond the quota the Approver allowed
    assert row["size"] == EP


def test_a_member_cannot_send_a_held_download_and_stopping_stops_further_downloads(lodge):
    member(lodge.app, "lea", *ALLOWED)
    made = follow(lodge, "lea", episodes=True).json()
    approve_all(lodge)
    sign_in(lodge.browser, "lea")
    assert lodge.browser.get("/api/member-follows/review").status_code == 403
    stopped = lodge.browser.post(f"/api/member-follows/{made['id']}/stop")
    assert stopped.status_code == 200 and stopped.json()["state"] == "stopped"
    lodge.catalogue.episode(2, 3)
    lodge.follows.tick()
    assert lodge.client.downloads == []
    assert lodge.browser.get("/api/member-follows").json()["follows"] == []


def test_stopping_leaves_the_other_follower_downloading_and_charged_alone(lodge):
    made = {}
    for name in ("lea", "hugo"):
        member(lodge.app, name, *ALLOWED)
        made[name] = follow(lodge, name, episodes=True).json()
    approve_all(lodge)
    sign_in(lodge.browser, "lea")
    lodge.browser.post(f"/api/member-follows/{made['lea']['id']}/stop")
    one = lodge.catalogue.episode(2, 1)
    lodge.follows.tick()
    until(lambda: lodge.client.downloads == [one])
    assert charged(lodge, "lea")[0] == []
    [row] = charged(lodge, "hugo")[0]
    assert row["size"] == EP


def test_a_member_without_the_series_permission_cannot_follow(lodge):
    member(lodge.app, "lea", Permission.REQUEST)
    assert follow(lodge, "lea").status_code == 403


def anime_details(self, tmdb_id, media_type):
    info = ORIGINAL(self, tmdb_id, media_type)
    info.raw.update(genres=[{"id": 16}], origin_country=["JP"])
    return info


def test_an_anime_series_is_followed_only_with_the_anime_permission(lodge, monkeypatch):
    monkeypatch.setattr(SeriesTmdb, "details", anime_details)
    member(lodge.app, "lea", *ALLOWED)
    member(lodge.app, "hugo", Permission.REQUEST, Permission.ANIME)
    assert follow(lodge, "lea").status_code == 403
    assert follow(lodge, "hugo").status_code == 200
