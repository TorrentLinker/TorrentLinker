"""Owner follows of comic series by ComicVine volume (#287), at the web API seam. ComicVine is a
fake, the c411 Catalogue is seeded by hand, qBittorrent is the fake client and the clock is
ours. Nothing reaches ComicVine, a real Indexer or a client."""
# ruff: noqa: F811

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from tests.test_follows import limits, until, world  # noqa: F401
from tests.test_members_signin import member, sign_in
from tests.test_send import release
from tests.test_title_requests import as_owner, house  # noqa: F401
from torrentlinker.accounts import Permission
from torrentlinker.store import CatalogueRow
from torrentlinker.torrent_meta import read_torrent

VOLUME = "4050-18216"
OTHER = "4050-99999"
VOLUMES = {
    "18216": {"name": "Saga", "publisher": "Image", "year": "2012", "issues": ["1", "2", "3", "4"]},
    "99999": {"name": "Saga of Others", "publisher": "X", "year": "2000", "issues": ["1", "5"]},
}


class FakeComicVine:
    """ComicVine's answers; any other volume is an error."""

    def __init__(self):
        self.asked: list[str] = []
        self.down = False

    def volume(self, ref):
        self.asked.append(ref)
        if self.down:
            raise ValueError("ComicVine did not answer for this volume.")
        if ref not in VOLUMES:
            raise ValueError("ComicVine does not know this volume.")
        return VOLUMES[ref]


class Comics:
    """The c411 Catalogue's book listings of the world, each with a real torrent behind."""

    def __init__(self, world):
        self.world = world

    def add(self, name, seeders=20, category=7000, **meta):
        data = release(self.world.tmp, name)
        infohash = read_torrent(data).infohash
        self.world.indexers.files[infohash] = data
        row = CatalogueRow(infohash, name, 5_000_000, seeders, category,
                           f"https://c411.org/file?h={infohash}", "", 1.0)  # fmt: skip
        self.world.setup.store.save_catalogue([row], metadata={infohash: meta})
        return infohash


@pytest.fixture
def shop(world):
    world.cv = FakeComicVine()
    world.service.feed_control.follows.comics.client = lambda: world.cv
    world.comics = Comics(world)
    return world


def follow_comic(world, **body):
    made = world.browser.post("/api/follows/comics", json=body)
    assert made.status_code == 200, made.text
    return made.json()


def listed(world, identifier=None) -> dict[str, Any]:
    rows = world.browser.get("/api/follows/comics").json()["follows"]
    return next(r for r in rows if identifier is None or r["id"] == identifier)


def targets(world):
    return {t["target"]: t["release"]["hash"] for t in listed(world)["targets"]}


def test_a_series_is_followed_by_its_comicvine_volume_and_made_once(shop):
    made = follow_comic(shop, comicvine=f"https://comicvine.gamespot.com/saga/{VOLUME}/")
    assert made["volume"] == "18216" and made["title"] == "Saga"
    assert made["publisher"] == "Image" and made["year"] == "2012" and made["issues"] == 4
    assert follow_comic(shop, comicvine="18216")["id"] == made["id"]
    for bad in ({}, {"comicvine": "not an id"}, {"comicvine": "4050-1"}):
        assert shop.browser.post("/api/follows/comics", json=bad).status_code in (400, 404, 422)
    assert follow_comic(shop, comicvine="4050-7", title="Given")["title"] == "Given"


def test_a_new_issue_is_found_when_it_appears_and_old_ones_are_not(shop):
    follow_comic(shop, comicvine=VOLUME)  # issues 1 to 4 are out: its baseline
    shop.comics.add("Saga 003 (2012) (digital) (Son of Ultron-Empire).cbz")
    shop.follows.tick()
    assert targets(shop) == {}
    VOLUMES["18216"]["issues"].append("5")
    try:
        shop.clock.advance(7 * 3600)
        five = shop.comics.add("Saga 005 (2013) (digital).cbz")
        shop.follows.tick()
        found = listed(shop)["targets"]
        assert {t["target"]: t["release"]["hash"] for t in found} == {"5": five}
        assert found[0]["release"]["verified"] is True and found[0]["state"] == "found"
        assert shop.client.downloads == []  # Valider has not been pressed
        sent = shop.browser.post(f"/api/follows/comics/{listed(shop)['id']}/validate",
                                 json={"target": "5"})  # fmt: skip
        assert sent.status_code == 200, sent.text
        until(lambda: shop.client.downloads == [five])
        row = listed(shop)
        assert row["targets"] == [] and [s["hash"] for s in row["sent"]] == [five]
    finally:
        VOLUMES["18216"]["issues"].remove("5")


def test_an_existing_issue_is_taken_when_the_follow_asks_for_them_all(shop):
    follow_comic(shop, comicvine=VOLUME, existing=True)
    three = shop.comics.add("Saga #3 (2012).cbr")
    shop.follows.tick()
    assert targets(shop) == {"3": three}


def test_the_number_after_the_name_is_matched_against_comicvines_issue_list(shop):
    follow_comic(shop, comicvine=VOLUME, existing=True)
    two = shop.comics.add("Saga.Vol.1.Issue.2.2012.CBZ-GRP")
    shop.comics.add("Saga of Others 003 (2000).cbz")  # another series that holds the name
    shop.comics.add(
        "Saga 031 (2012).cbz", seeders=90
    )  # no issue 31 in ComicVine: only a name match
    shop.follows.tick()
    found = {t["target"]: t["release"] for t in listed(shop)["targets"]}
    assert found["2"]["hash"] == two and found["2"]["verified"] is True
    assert found["review"]["verified"] is False and "031" in found["review"]["name"]


def test_a_name_match_is_shown_for_review_and_never_downloads_on_its_own(shop):
    limits(shop, auto=True)
    follow_comic(shop, comicvine=VOLUME, existing=True)
    by_name = shop.comics.add("Saga Complete Collection 2012.cbz")
    shop.follows.tick()
    found = listed(shop)["targets"]
    assert [t["release"]["hash"] for t in found] == [by_name]
    assert found[0]["release"]["verified"] is False
    assert shop.client.downloads == []
    shop.clock.advance(7 * 3600)
    shop.follows.tick()
    assert shop.client.downloads == []
    verified = shop.comics.add("Saga 004 (2012).cbz", seeders=1)
    shop.follows.tick()
    until(lambda: shop.client.downloads == [verified])  # the review one is still not sent
    assert by_name not in shop.client.downloads


def test_a_listing_stating_the_volume_needs_no_series_name(shop):
    follow_comic(shop, comicvine=VOLUME, existing=True)
    mine = shop.comics.add("Les aventures #2 FR.cbz", comicvine="4050-18216")
    shop.comics.add("Les aventures #3 FR.cbz", comicvine=OTHER)  # another volume's id
    shop.follows.tick()
    assert targets(shop) == {"2": mine}


def test_a_listing_outside_the_book_range_is_never_an_issue(shop):
    follow_comic(shop, comicvine=VOLUME, existing=True)
    shop.comics.add("Saga 002 (2012).cbz", category=2000)
    shop.follows.tick()
    assert targets(shop) == {}


def test_a_found_issue_is_sent_when_the_follow_downloads_automatically(shop):
    limits(shop, auto=True)
    follow_comic(shop, comicvine=VOLUME, existing=True)
    mine = shop.comics.add("Saga 002 (2012).cbz")
    shop.follows.tick()
    until(lambda: shop.client.downloads == [mine])
    shop.clock.advance(7 * 3600)
    shop.follows.tick()
    assert shop.client.downloads == [mine]  # never twice


def test_a_failed_release_is_replaced_when_ignored(shop):
    made = follow_comic(shop, comicvine=VOLUME, existing=True)
    first = shop.comics.add("Saga 002 (2012) (a).cbz", seeders=50)
    second = shop.comics.add("Saga 002 (2012) (b).cbr", seeders=5)
    shop.follows.tick()
    assert targets(shop) == {"2": first}
    shop.browser.post(f"/api/follows/comics/{made['id']}/ignore", json={"target": "2"})
    assert targets(shop) == {"2": second}


def test_a_held_follow_waits_for_its_source_to_stop(shop):
    made = follow_comic(shop, comicvine=VOLUME, existing=True, held_by="mylar:run1")
    shop.comics.add("Saga 002 (2012).cbz")
    shop.follows.tick()
    assert listed(shop, made["id"])["targets"] == []
    assert shop.service.feed_control.follows.comics.release_holds("mylar") == 1
    shop.follows.tick()
    assert len(listed(shop, made["id"])["targets"]) == 1


def test_a_download_another_app_started_is_adopted_and_not_taken_again(shop):
    made = follow_comic(shop, comicvine=VOLUME, existing=True)
    comics = shop.service.feed_control.follows.comics
    assert comics.adopt(made["id"], "c" * 40, "Saga 002") is True
    assert comics.adopt(made["id"], "c" * 40, "Saga 002") is False
    shop.comics.add("Saga 003 (2012).cbz")
    shop.follows.tick()
    assert len(listed(shop)["targets"]) == 1  # a download of one hash does not cover issues
    comics.unadopt(made["id"], "c" * 40)


def test_the_issue_list_is_asked_again_only_when_old_and_failures_never_stop_a_follow(shop):
    follow_comic(shop, comicvine=VOLUME)
    assert shop.cv.asked == ["18216"]
    shop.follows.tick()
    assert shop.cv.asked == ["18216"]  # fresh: not asked again
    shop.cv.down = True
    shop.clock.advance(7 * 3600)
    shop.follows.tick()
    row = listed(shop)
    assert row["note"] == "comicvine" and row["issues"] == 4  # kept the list it had
    shop.follows.tick()
    assert len(shop.cv.asked) == 2  # a failure waits a quarter of an hour
    shop.cv.down = False
    shop.clock.advance(1000)
    shop.follows.tick()
    assert listed(shop)["note"] == ""


def test_a_follow_is_changed_and_removed(shop):
    made = follow_comic(shop, comicvine=VOLUME)
    changed = shop.browser.patch(f"/api/follows/comics/{made['id']}", json={"delay": 60})
    assert changed.json()["delay"] == 60
    assert shop.browser.delete(f"/api/follows/comics/{made['id']}").status_code == 200
    assert shop.browser.get("/api/follows/comics").json()["follows"] == []


def test_a_comic_follow_is_in_no_other_follows_listing(shop):
    follow_comic(shop, comicvine=VOLUME)
    for path in ("/api/follows", "/api/follows/series", "/api/follows/music", "/api/follows/books"):
        assert "Saga" not in json.dumps(shop.browser.get(path).json()), path


def test_the_comic_routes_are_the_owners_alone(house):
    app, browser, *_ = house
    service = app.state.agent_service
    service.feed_control.follows.comics.client = FakeComicVine
    made = browser.post("/api/follows/comics", json={"comicvine": VOLUME})
    assert made.status_code == 200, made.text
    identifier = made.json()["id"]
    member(app, "lea", Permission.SERIES, Permission.REQUEST)
    assert sign_in(browser, "lea").status_code == 200
    for call in (
        browser.get("/api/follows/comics"),
        browser.post("/api/follows/comics", json={"comicvine": OTHER}),
        browser.patch(f"/api/follows/comics/{identifier}", json={"delay": 5}),
        browser.post(f"/api/follows/comics/{identifier}/validate", json={}),
        browser.delete(f"/api/follows/comics/{identifier}"),
    ):
        assert call.status_code == 403, call.text
    for path in ("/api/member-follows", "/api/requests"):
        assert "Saga" not in browser.get(path).text
    as_owner(browser)
    assert browser.get("/api/follows/comics").json()["follows"][0]["id"] == identifier


def test_the_agent_tools_do_not_list_follows_at_all(shop):
    from pathlib import Path

    import torrentlinker.agent as agent

    for path in Path(agent.__file__).parent.glob("*.py"):
        assert "owner_comics" not in path.read_text(), path.name


# -- The API key is the Owner's, never shown in full, and ComicVine's limit is kept ---------


def test_the_key_is_a_secret_sent_only_as_the_requests_parameter(shop):
    from torrentlinker import net
    from torrentlinker.comicvine import ComicVine, mask
    from torrentlinker.settings_workspace import SettingsWorkspace

    seen: list[httpx.Request] = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, json={"results": {
            "name": "Saga", "start_year": "2012", "publisher": {"name": "Image"},
            "issues": [{"issue_number": "01"}, {"issue_number": "2"}]}})  # fmt: skip

    shop.setup.secrets.update({"comicvine-api-key": "cv-secret-key-1234"})
    original = net.client
    net.client = lambda **kw: httpx.Client(transport=httpx.MockTransport(handler))
    try:
        found = ComicVine(shop.setup.secrets).volume("18216")
    finally:
        net.client = original
    assert found == {"name": "Saga", "publisher": "Image", "year": "2012", "issues": ["1", "2"]}
    assert seen[0].url.params["api_key"] == "cv-secret-key-1234"
    assert str(seen[0].url).startswith("https://comicvine.gamespot.com/api/volume/4050-18216/")
    assert mask("cv-secret-key-1234") == "…1234"
    assert "cv-secret" not in json.dumps(SettingsWorkspace(shop.setup).snapshot())
    secrets = SettingsWorkspace(shop.setup).snapshot()["connections"]["secrets"]
    assert secrets["comicvine_api_key"] is True
    shop.setup.secrets.update({"comicvine-api-key": ""})
    with pytest.raises(ValueError, match="API key"):
        ComicVine(shop.setup.secrets).volume("18216")


def test_a_failing_request_never_repeats_the_key(shop):
    from torrentlinker import net
    from torrentlinker.comicvine import volume

    original = net.client

    def refuse(**kw):
        def handler(request):
            raise httpx.ConnectError(f"refused {request.url}")

        return httpx.Client(transport=httpx.MockTransport(handler))

    net.client = refuse
    try:
        with pytest.raises(ValueError) as caught:
            volume("1", "cv-secret-key-1234")
    finally:
        net.client = original
    assert "cv-secret" not in str(caught.value)


def test_comicvines_hourly_limit_is_kept():
    from torrentlinker.comicvine import Budget, volume

    now = [0.0]
    budget = Budget(limit=3, window=3600, clock=lambda: now[0])
    assert [budget.take() for _ in range(4)] == [True, True, True, False]
    now[0] = 3599
    assert budget.take() is False
    now[0] = 3600  # the first request left the window
    assert budget.take() is True
    used = Budget(limit=0)
    with pytest.raises(ValueError, match="limit"):  # no request is made: nothing to fake
        volume("1", "key", used)
