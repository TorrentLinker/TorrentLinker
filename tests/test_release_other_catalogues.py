"""L7 contract checks use the actual follow providers with only local fixture responses."""

import json
import time
from urllib.parse import urlencode

import httpx
import pytest

from tests.test_release_sandbox import load
from torrentlinker import adult_identity, comicvine

providers = load("release_other_catalogues")
tmdb = load("release_tmdb")


@pytest.fixture
def local(monkeypatch):
    catalogue = providers.Catalogue()
    observed = []

    def fixture(request):
        reply = catalogue.answer(
            request.method,
            str(request.url),
            dict(request.headers),
            request.content,
        )
        observed.append({"route": reply.route, "status": reply.status})
        return httpx.Response(
            reply.status, content=reply.body, headers={"content-type": reply.kind, **reply.headers}
        )

    transport = httpx.MockTransport(fixture)
    monkeypatch.setattr(
        comicvine.net,
        "client",
        lambda service="", **kwargs: httpx.Client(transport=transport, **kwargs),
    )
    return catalogue, observed


def test_actual_follow_providers_read_the_comic_volume_and_two_scene_identities(local):
    _, observed = local
    assert comicvine.volume(providers.COMIC_ID, providers.COMIC_KEY, comicvine.Budget()) == {
        "name": providers.COMIC_TITLE,
        "year": "1905",
        "publisher": "New York Herald",
        "issues": ["1"],
    }
    for source, identifier, key in (
        ("stash", providers.STASH_ID, providers.STASH_KEY),
        ("tpdb", providers.TPDB_ID, providers.TPDB_KEY),
    ):
        assert adult_identity.scene(source, identifier, key) == {
            "title": providers.SCENE_TITLE,
            "year": "2024",
            "studio": providers.STUDIO,
        }
    assert tmdb.unserved(observed) == []
    assert [r["route"] for r in observed] == ["comicvine.volume", "stashdb.findScene", "tpdb.scene"]
    assert {r["status"] for r in observed} == {200}


@pytest.mark.parametrize("source", ["comicvine", "stash", "tpdb"])
def test_keys_missing_ids_and_provider_error_modes(local, source):
    catalogue, observed = local
    if source == "comicvine":
        identifier, key = providers.COMIC_ID, providers.COMIC_KEY

        def lookup(ref, credential):
            return comicvine.volume(ref, credential, comicvine.Budget())
    else:
        identifier, key = {
            "stash": (providers.STASH_ID, providers.STASH_KEY),
            "tpdb": (providers.TPDB_ID, providers.TPDB_KEY),
        }[source]

        def lookup(ref, credential):
            return adult_identity.scene(source, ref, credential)

    with pytest.raises(ValueError) as invalid:
        lookup(identifier, "wrong-synthetic-key")
    assert "wrong-synthetic-key" not in str(invalid.value)
    assert observed[-1]["status"] == 401
    with pytest.raises(ValueError):
        lookup("9999" if source != "stash" else "ffff0000-0000-4000-8000-000000000001", key)
    assert observed[-1]["status"] == (404 if source == "tpdb" else 200)
    for mode, status in (("rate_limit", 429), ("unauthorized", 401), ("not_found", 404)):
        catalogue.set_mode({"mode": mode, "count": 1})
        with pytest.raises(ValueError):
            lookup(identifier, key)
        assert observed[-1]["status"] == status
        assert lookup(identifier, key)
    catalogue.set_mode({"mode": "slow", "delay": 0.01, "count": 1})
    began = time.monotonic()
    assert lookup(identifier, key)
    assert time.monotonic() - began >= 0.01
    assert tmdb.unserved(observed) == []


def test_fixture_marks_unserved_routes_and_returns_retry_after():
    catalogue = providers.Catalogue()
    params = urlencode(
        {
            "api_key": providers.COMIC_KEY,
            "format": "json",
            "field_list": "id,name,publisher,start_year,issues",
        }
    )
    path = f"/api/volume/4050-{providers.COMIC_ID}/?{params}"
    headers = {"host": providers.COMIC_HOST}
    catalogue.set_mode({"mode": "rate_limit", "count": 1})
    limited = catalogue.answer("GET", path, headers)
    assert limited.status == 429 and int(limited.headers["Retry-After"]) > 0
    assert catalogue.answer("GET", path, headers).status == 200
    invalid = [
        catalogue.answer("GET", path, {"host": providers.STASH_HOST}),
        catalogue.answer("DELETE", path, headers),
        catalogue.answer("GET", path + "x", headers),
    ]
    stash = {"host": providers.STASH_HOST, "apikey": providers.STASH_KEY}
    for bad_body in (
        b"invalid JSON",
        b" " * (providers.BODY_LIMIT + 1),
        json.dumps({"query": "mutation { updateScene { id } }"}).encode(),
        json.dumps({"query": providers.SCENE_QUERY}).encode(),
        json.dumps({"query": providers.SCENE_QUERY.replace("id title", "idtitle")}).encode(),
    ):
        invalid.append(catalogue.answer("POST", "/graphql", stash, bad_body))
    assert all(r.status >= 400 for r in invalid)
    rows = [{"route": r.route} for r in invalid]
    assert tmdb.unserved(rows) == rows


def test_counted_host_fault_does_not_consume_another_providers_request():
    music = load("release_music_catalogue")
    api = load("release_provider_catalogue").ProviderCatalogue()
    cover, artist = music.HOSTS[1], music.HOSTS[0]
    api.set_mode({"host": cover, "mode": "rate_limit", "count": 1})
    path = "/release/" + music.RELEASE_ID + "/front-250"
    search = api.answer("GET", "/ws/2/artist?query=Quartet", {"host": artist})
    assert search.status == 200 and search.route in api.route_names
    blocked = api.answer("GET", path, {"host": cover})
    assert blocked.status == 429 and blocked.route in api.route_names
    assert api.answer("GET", path, {"host": cover}).status == 200


def test_whisparrs_metadata_server_gives_the_l7_scene_its_tpdb_id(local):
    from torrentlinker.arr_whisparr import SceneIds

    _, observed = local
    ids = SceneIds()
    assert ids.scene(providers.STUDIO_TVDB, providers.SCENE_TVDB) == providers.TPDB_ID
    assert ids.scene(providers.STUDIO_TVDB + 1, providers.SCENE_TVDB) == ""
    assert observed == [
        {"route": "whisparr.site", "status": 200},
        {"route": "whisparr.site", "status": 404},
    ]
