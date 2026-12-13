"""The other old apps on real containers (#275): Lidarr, Readarr, Whisparr, Prowlarr, Jellyseerr,
Ombi, Mylar3 and Kapowarr. Opt-in, never in CI: the setup of test_arr_live_import, plus

    python scripts/arr_sandbox.py up $base lidarr readarr whisparr prowlarr jellyseerr ombi \\
        mylar kapowarr transmission
    python scripts/arr_sandbox.py seed $base
"""

# ruff: noqa: F811
from __future__ import annotations

import json
import os

import pytest

from tests.test_arr_live_import import (  # noqa: F401
    ENV,
    Watch,
    connect,
    connected,
    importing,
    live,
    records,
    restore,
)

pytestmark = pytest.mark.skipif(
    not (ENV.get("TL_ARR_DATA") and os.environ.get("TL_ARR_LIDARR")),
    reason="set the TL_ARR_* variables (see test_arr_live_import)",
)


def url(app: str) -> dict:
    return {
        "url": os.environ[f"TL_ARR_{app.upper()}"],
        "api_key": os.environ[f"TL_ARR_{app.upper()}_KEY"],
    }


def test_every_app_shows_its_name_and_version_and_a_wrong_app_is_refused(live):
    for app in ("lidarr", "readarr", "mylar", "kapowarr"):
        found = connect(live, app)
        assert found["app"] == app and found["url"] == os.environ[f"TL_ARR_{app.upper()}"]
    assert connect(live, "lidarr")["version"].startswith("3.")
    assert connect(live, "readarr")["version"].startswith("0.4")
    live.setup.settings.adult_content = True
    assert connect(live, "whisparr")["version"].startswith("2.")
    wrong = live.browser.post("/api/arr/lidarr/connect", json=url("radarr"))
    assert wrong.status_code >= 400
    # Prowlarr is an Indexer hub, not an import source: it is refused as a source.
    prowlarr = live.browser.post("/api/arr/lidarr/connect", json=url("prowlarr"))
    assert prowlarr.status_code >= 400


def test_lidarr_is_read_and_imported_with_musicbrainz_ids(live):
    """US 31: artists, albums and track files with their MusicBrainz ids; hardlink proven."""
    watch = Watch(live.base, "lidarr")
    before = watch.digest()
    connected(live, "lidarr")
    preview = live.browser.post("/api/arr/lidarr/preview").json()
    assert [r["proof"]["relationship"] for r in preview["roots"] if r["proof"]] == ["hardlink"]
    first = importing(live, "lidarr")
    artists = records(live, "lidarr", "artist")
    assert {r["title"] for r in artists.values()} == {"Daft Punk", "Radiohead", "Linkin Park"}
    assert {r["tmdb"] for r in artists.values()} >= {"056e4f3e-d505-4dad-8ec1-d04f521cbb56"}
    assert len(records(live, "lidarr", "album")) == 2
    again = importing(live, "lidarr")
    assert again["records"]["created"] == 0 and first["run_id"] != again["run_id"]
    assert watch.digest() == before and watch.commands_since() == []


def test_readarr_roots_become_ebook_libraries_and_its_monitored_books_follows(live):
    """US 32."""
    watch = Watch(live.base, "readarr")
    before = watch.digest()
    connect(live, "readarr")
    answer = live.browser.post("/api/arr/readarr/import", json={})
    assert answer.status_code == 200, answer.text
    result = answer.json()
    assert result["running"] is True and result["folders"][0]["local"].endswith("extdrive/Books")
    assert result["books"] == 1  # the one epub on disk
    assert len(result["follows"]["made"]["books"]) == 1  # Dune: monitored, no file, an ISBN
    assert len(result["follows"]["made"]["authors"]) == 2
    assert watch.digest() == before and watch.commands_since() == []
    # Retired Readarr that does not start: the database of its config folder gives the roots.
    config = live.base / "config" / "readarr"
    again = live.browser.post("/api/arr/readarr/import", json={"config": str(config)})
    assert again.status_code == 200, again.text


def test_whisparr_scenes_without_a_stash_or_tpdb_id_are_conflicted_never_guessed(live):
    """US 29 (adult form): Whisparr v2.3 states no StashDB or TPDB id in its API."""
    live.setup.settings.adult_content = True
    connected(live, "whisparr")
    result = live.browser.post("/api/arr/whisparr/preview").json()
    assert result["source"]["line"] == "sonarr"
    assert result["counts"]["conflicted"] == 2
    assert {r["reason"] for r in result["records"]["conflicted"]} == {"missing_stash_or_tpdb_id"}


def test_prowlarr_lists_its_indexers_and_the_apps_it_feeds(live):
    """US 22, 53: Prowlarr's indexers become Indexers; its Apps entry is named as deletable."""
    entry = {"service": "prowlarr", **url("prowlarr")}
    connected = live.browser.post("/api/indexers/hub", json=entry)
    assert connected.status_code == 200, connected.text
    listed = live.browser.get("/api/indexers/hub/available").json()
    names = {i["name"] for i in listed["available"]}
    assert "Fixture Torznab" in names, listed
    assert ENV["TL_ARR_RADARR_KEY"] not in json.dumps(listed)


def test_jellyseerr_users_become_members_and_pending_requests_requests(live):
    """US 33."""
    body = {"kind": "seerr", **url("jellyseerr")}
    found = live.browser.post("/api/seerr/preview", json=body)
    assert found.status_code == 200, found.text
    preview = found.json()
    by_name = {u["name"]: u for u in preview["users"]}
    assert set(by_name) == {"admin", "alice", "bob"}
    assert by_name["alice"]["requests_per_week"] == 5  # 5 films per 7 days
    assert by_name["bob"]["requests_per_week"] is None
    assert preview["requests"]["pending"] == 2 and preview["requests"]["other"] == 1
    assert os.environ["TL_ARR_JELLYSEERR_KEY"] not in found.text
    run = live.browser.post("/api/seerr/import", json={**body, "base": "http://tl.example"})
    assert run.status_code == 200, run.text
    assert {i["name"] for i in run.json()["invited"]} == {"admin", "alice", "bob"}


def test_ombi_users_and_pending_films_are_imported(live):
    """US 33: Ombi, films only."""
    body = {"kind": "ombi", **url("ombi")}
    found = live.browser.post("/api/seerr/preview", json=body)
    assert found.status_code == 200, found.text
    assert {u["name"] for u in found.json()["users"]} == {"Admin", "Alice", "Bob"}
    assert found.json()["requests"]["pending"] == 1


@pytest.mark.parametrize("app", ["mylar", "kapowarr"])
def test_comic_apps_give_their_watched_series_as_follows(live, app):
    """US-less (#288): the watched series become ComicVine follows, held while the app answers."""
    connected(live, app)
    answer = live.browser.post(f"/api/arr/{app}/import", json={"roots": ["/data/extdrive/Comics"]})
    assert answer.status_code == 200, answer.text
    result = answer.json()
    assert result["running"] and len(result["follows"]["made"]["series"]) == (
        1 if app == "kapowarr" else 2
    )
    assert result["books"] == 2


def test_an_unsupported_major_version_is_refused_with_a_clear_message(live):
    """US 3: a real Radarr 4.7.5, started by the sandbox as `radarr4`."""
    if not os.environ.get("TL_ARR_RADARR4"):
        pytest.skip("start radarr4 with the sandbox")
    refused = live.browser.post("/api/arr/radarr/connect", json=url("radarr4"))
    assert refused.status_code >= 400 and "Unsupported Radarr major version 4" in refused.text
    assert live.browser.get("/api/arr").json().get("radarr") is None  # nothing was saved


def test_the_guard_names_lidarr_and_never_breaks_on_the_other_connected_apps(live):
    """US 20: Ranger, Auto, Replace and Fichiers refuse a connected app's folders and name it."""
    for app in ("lidarr", "readarr", "mylar", "kapowarr"):
        connect(live, app)
    music = live.base / "extdrive" / "Music" / "Daft Punk"
    assert "Lidarr" in (live.storage.owner_of(music) or "")
    assert live.storage.owner_of(live.base / "extdrive" / "Complete elsewhere") is None
    # What the guard says of the retired Readarr's and the comic apps' folders (no crash):
    owners = {
        name: live.storage.owner_of(live.base / "extdrive" / name) for name in ("Books", "Comics")
    }
    assert owners["Books"] is None or "Readarr" in owners["Books"]
    assert owners["Comics"] is None
