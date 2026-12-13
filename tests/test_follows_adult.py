"""Owner follows of adult titles by StashDB or TPDB identity (#285), at the web API seam. The
identity sources are fakes, the c411 Catalogue is seeded by hand, qBittorrent is the fake client
and the clock is ours. Nothing reaches StashDB, TPDB, a real Indexer or a client."""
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

SCENE = "3f1c9d2e-5b7a-4c1e-9a52-0b6d7e8f1a23"  # a StashDB scene
OTHER = "9a8b7c6d-1234-4abc-8def-0123456789ab"
TPDB = "4242"
SCENES = {
    ("stash", SCENE): {"title": "Summer Nights", "studio": "Velvet Studio", "year": "2022"},
    ("tpdb", TPDB): {"title": "Summer Nights", "studio": "Velvet Studio", "year": "2022"},
    ("stash", OTHER): {"title": "Winter Days", "studio": "Velvet Studio", "year": "2021"},
}
NAME = "Velvet.Studio.Summer.Nights.2022.1080p.MP4-GRP"


class FakeIdentities:
    """StashDB and TPDB's answers; any other scene is an error."""

    def __init__(self):
        self.asked: list[tuple[str, str]] = []

    def scene(self, source, ref):
        self.asked.append((source, ref))
        if (source, ref) not in SCENES:
            raise ValueError("StashDB or TPDB does not know this scene.")
        return SCENES[(source, ref)]


class Adult:
    """The c411 Catalogue's adult listings of the world, each with a real torrent behind."""

    def __init__(self, world):
        self.world = world

    def add(self, name=NAME, seeders=20, category=6000, **ids):
        data = release(self.world.tmp, name)
        infohash = read_torrent(data).infohash
        self.world.indexers.files[infohash] = data
        row = CatalogueRow(infohash, name, 5_000_000, seeders, category,
                           f"https://c411.org/file?h={infohash}", "", 1.0)  # fmt: skip
        meta = {"adult": ids} if ids else {}
        self.world.setup.store.save_catalogue([row], metadata={infohash: meta})
        return infohash


@pytest.fixture
def xxx(world):
    world.setup.settings.adult_content = True
    world.ids = FakeIdentities()
    world.service.feed_control.follows.adult.client = lambda: world.ids
    world.adult = Adult(world)
    return world


def follow_adult(world, **body):
    made = world.browser.post("/api/follows/adult", json=body)
    assert made.status_code == 200, made.text
    return made.json()


def listed(world, identifier=None) -> dict[str, Any]:
    rows = world.browser.get("/api/follows/adult").json()["follows"]
    return next(r for r in rows if identifier is None or r["id"] == identifier)


def targets(world):
    return [t["release"]["hash"] for t in listed(world)["targets"]]


def test_a_title_is_followed_by_its_stashdb_or_tpdb_id_and_made_once(xxx):
    by_stash = follow_adult(xxx, stash=f"https://stashdb.org/scenes/{SCENE.upper()}")
    assert by_stash["stash"] == SCENE and by_stash["title"] == "Summer Nights"
    assert by_stash["studio"] == "Velvet Studio" and by_stash["year"] == "2022"
    assert follow_adult(xxx, stash=SCENE)["id"] == by_stash["id"]
    by_tpdb = follow_adult(xxx, tpdb=TPDB)
    assert by_tpdb["tpdb"] == TPDB and by_tpdb["id"] != by_stash["id"]
    for bad in ({}, {"stash": "12345"}, {"tpdb": "not an id"}, {"stash": OTHER[:-1] + "zz"},
                {"stash": "00000000-0000-4000-8000-000000000000"}):  # fmt: skip
        assert xxx.browser.post("/api/follows/adult", json=bad).status_code in (400, 404, 422)
    with_title = follow_adult(
        xxx, tpdb="777", title="Given", studio="Home"
    )  # TPDB does not know it
    assert with_title["title"] == "Given"


def test_a_follow_is_found_when_a_release_states_its_identity(xxx):
    made = follow_adult(xxx, stash=SCENE)
    xxx.adult.add(NAME, stash=OTHER)  # another scene of the studio
    xxx.follows.tick()
    assert targets(xxx) == []
    verified = xxx.adult.add("Velvet.Nights.1080p-GRP", stash=SCENE)  # the id, not the name
    xxx.follows.tick()
    found = listed(xxx)["targets"]
    assert [t["release"]["hash"] for t in found] == [verified]
    assert found[0]["release"]["verified"] is True and found[0]["state"] == "found"
    assert xxx.client.downloads == []  # Valider has not been pressed
    sent = xxx.browser.post(f"/api/follows/adult/{made['id']}/validate", json={})
    assert sent.status_code == 200, sent.text
    until(lambda: xxx.client.downloads == [verified])
    row = listed(xxx)
    assert row["targets"] == [] and [s["hash"] for s in row["sent"]] == [verified]


def test_a_tpdb_id_is_read_as_well(xxx):
    follow_adult(xxx, tpdb=TPDB)
    mine = xxx.adult.add("Whatever-GRP", tpdb=TPDB)
    xxx.follows.tick()
    assert targets(xxx) == [mine]


def test_a_title_match_is_shown_for_review_and_never_downloads_on_its_own(xxx):
    limits(xxx, auto=True)
    follow_adult(xxx, stash=SCENE)
    by_name = xxx.adult.add(NAME)
    xxx.follows.tick()
    found = listed(xxx)["targets"]
    assert [t["release"]["hash"] for t in found] == [by_name]
    assert found[0]["release"]["verified"] is False
    assert xxx.client.downloads == []
    verified = xxx.adult.add("Velvet.Summer.Nights.2160p-GRP", seeders=1, stash=SCENE)
    xxx.follows.tick()  # the verified one wins over the better seeded name, and goes
    until(lambda: xxx.client.downloads == [verified])


def test_a_listing_outside_the_adult_range_is_never_this_title(xxx):
    follow_adult(xxx, stash=SCENE)
    xxx.adult.add(NAME, category=2000, stash=SCENE)  # a film listing
    xxx.follows.tick()
    assert targets(xxx) == []


def test_a_found_release_is_sent_when_the_follow_downloads_automatically(xxx):
    limits(xxx, auto=True)
    follow_adult(xxx, stash=SCENE)
    mine = xxx.adult.add("Velvet.Nights.1080p-GRP", stash=SCENE)
    xxx.follows.tick()
    until(lambda: xxx.client.downloads == [mine])
    xxx.clock.advance(7 * 3600)
    xxx.follows.tick()
    assert xxx.client.downloads == [mine]  # never twice


def test_a_failed_release_is_replaced_when_retry_is_on(xxx):
    made = follow_adult(xxx, stash=SCENE, retry=True)
    first = xxx.adult.add("Velvet.One.1080p-GRP", seeders=50, stash=SCENE)
    second = xxx.adult.add("Velvet.Two.1080p-GRP", seeders=5, stash=SCENE)
    xxx.follows.tick()
    assert targets(xxx) == [first]
    xxx.browser.post(f"/api/follows/adult/{made['id']}/ignore", json={})
    assert targets(xxx) == [second]


def test_a_held_follow_waits_for_its_source_to_stop(xxx):
    made = follow_adult(xxx, stash=SCENE, held_by="whisparr:run1")
    xxx.adult.add("Velvet.Nights.1080p-GRP", stash=SCENE)
    xxx.follows.tick()
    assert listed(xxx, made["id"])["targets"] == []
    assert xxx.service.feed_control.follows.adult.release_holds("whisparr") == 1
    xxx.follows.tick()
    assert len(listed(xxx, made["id"])["targets"]) == 1


def test_a_download_another_app_started_is_adopted_and_not_taken_again(xxx):
    made = follow_adult(xxx, stash=SCENE)
    adult = xxx.service.feed_control.follows.adult
    assert adult.adopt(made["id"], "c" * 40, "Velvet.Nights") is True
    assert adult.adopt(made["id"], "c" * 40, "Velvet.Nights") is False
    xxx.adult.add("Velvet.Nights.1080p-GRP", stash=SCENE)
    xxx.follows.tick()
    assert targets(xxx) == []
    adult.unadopt(made["id"], "c" * 40)
    xxx.follows.tick()
    assert len(listed(xxx)["targets"]) == 1


def test_a_follow_is_changed_and_removed(xxx):
    made = follow_adult(xxx, stash=SCENE)
    changed = xxx.browser.patch(f"/api/follows/adult/{made['id']}", json={"delay": 60})
    assert changed.json()["delay"] == 60
    assert xxx.browser.delete(f"/api/follows/adult/{made['id']}").status_code == 200
    assert xxx.browser.get("/api/follows/adult").json()["follows"] == []


# -- Nothing adult outside adult content and the Owner ---------------------------------------


def test_nothing_adult_is_followed_shown_or_searched_without_adult_content(xxx):
    made = follow_adult(xxx, stash=SCENE)
    mine = xxx.adult.add("Velvet.Nights.1080p-GRP", stash=SCENE)
    xxx.follows.tick()
    assert targets(xxx) == [mine]
    xxx.setup.settings.adult_content = False
    off = xxx.browser.get("/api/follows/adult").json()
    assert off["enabled"] is False and off["follows"] == []
    assert xxx.browser.post("/api/follows/adult", json={"tpdb": TPDB}).status_code in (400, 422)
    for call in (
        xxx.browser.patch(f"/api/follows/adult/{made['id']}", json={"delay": 5}),
        xxx.browser.post(f"/api/follows/adult/{made['id']}/validate", json={}),
        xxx.browser.post(f"/api/follows/adult/{made['id']}/search"),
        xxx.browser.delete(f"/api/follows/adult/{made['id']}"),
    ):
        assert call.status_code in (400, 404, 422)
    xxx.follows.tick()
    assert xxx.client.downloads == [] and xxx.ids.asked == [("stash", SCENE)]
    assert SCENE not in json.dumps(xxx.browser.get("/api/follows").json())
    xxx.setup.settings.adult_content = True  # back on: the follow is still there
    assert listed(xxx)["id"] == made["id"]


def test_an_adult_follow_is_in_no_other_follows_listing(xxx):
    follow_adult(xxx, stash=SCENE)
    for path in ("/api/follows", "/api/follows/series", "/api/follows/music", "/api/follows/books"):
        body = json.dumps(xxx.browser.get(path).json())
        assert SCENE not in body and "Summer Nights" not in body, path


def test_the_adult_routes_are_the_owners_alone_even_with_the_adult_permission(house):
    app, browser, *_ = house
    service = app.state.agent_service
    service.setup.settings.adult_content = True
    service.feed_control.follows.adult.client = FakeIdentities
    made = browser.post("/api/follows/adult", json={"stash": SCENE})
    assert made.status_code == 200, made.text
    identifier = made.json()["id"]
    member(app, "lea", Permission.ADULT, Permission.SERIES, Permission.REQUEST)
    assert sign_in(browser, "lea").status_code == 200
    for call in (
        browser.get("/api/follows/adult"),
        browser.post("/api/follows/adult", json={"stash": OTHER}),
        browser.patch(f"/api/follows/adult/{identifier}", json={"delay": 5}),
        browser.post(f"/api/follows/adult/{identifier}/validate", json={}),
        browser.delete(f"/api/follows/adult/{identifier}"),
        browser.get("/api/follows"),
    ):
        assert call.status_code == 403, call.text
    for path in ("/api/member-follows", "/api/requests"):
        body = browser.get(path)
        assert SCENE not in body.text and "Summer Nights" not in body.text
    as_owner(browser)  # the Owner's follow is untouched
    assert browser.get("/api/follows/adult").json()["follows"][0]["id"] == identifier


def test_the_agent_tools_do_not_list_follows_at_all(xxx):
    from pathlib import Path

    import torrentlinker.agent as agent

    follow_adult(xxx, stash=SCENE)
    for path in Path(agent.__file__).parent.glob("*.py"):
        text = path.read_text()
        assert "feed_control.follows" not in text and "owner_adult" not in text, path.name


# -- The API keys are the Owner's, never shown in full ---------------------------------------


def test_the_api_keys_are_secrets_and_never_leave_the_requests_header(xxx):
    from torrentlinker import net
    from torrentlinker.adult_identity import Identities, mask

    seen: list[httpx.Request] = []

    def handler(request):
        seen.append(request)
        if "graphql" in str(request.url):
            return httpx.Response(200, json={"data": {"findScene": {
                "title": "Summer Nights", "release_date": "2022-06-01",
                "studio": {"name": "Velvet Studio"}}}})  # fmt: skip
        return httpx.Response(200, json={"data": {"title": "T", "date": "2021-01-02",
                                                  "site": {"name": "S"}}})  # fmt: skip

    xxx.setup.secrets.update({"stashdb-api-key": "stash-secret-key-1234",
                              "tpdb-api-key": "tpdb-secret-key-5678"})  # fmt: skip
    original = net.client
    net.client = lambda **kw: httpx.Client(transport=httpx.MockTransport(handler))
    try:
        identities = Identities(xxx.setup.secrets)
        assert identities.scene("stash", SCENE)["year"] == "2022"
        assert identities.scene("tpdb", TPDB) == {"title": "T", "studio": "S", "year": "2021"}
    finally:
        net.client = original
    assert seen[0].headers["ApiKey"] == "stash-secret-key-1234"
    assert seen[1].headers["Authorization"] == "Bearer tpdb-secret-key-5678"
    assert mask("stash-secret-key-1234") == "…1234"
    from torrentlinker.settings_workspace import SettingsWorkspace

    shown = json.dumps(SettingsWorkspace(xxx.setup).snapshot())
    assert "secret-key" not in shown and "stash-secret" not in shown
    secrets = SettingsWorkspace(xxx.setup).snapshot()["connections"]["secrets"]
    assert secrets["stashdb_api_key"] is True and secrets["tpdb_api_key"] is True
    xxx.setup.secrets.update({"stashdb-api-key": ""})
    with pytest.raises(ValueError, match="API key"):
        Identities(xxx.setup.secrets).scene("stash", SCENE)
