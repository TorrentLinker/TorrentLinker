"""Podnapisi, Subdl and Gestdown behind the same subtitle search as OpenSubtitles (#283): the
Owner's order, a failure reported and the next provider tried. Every provider is a stub server on
this machine; nothing real is reached."""
# ruff: noqa: F811

from __future__ import annotations

import io
import json
import zipfile

from tests.subtitle_stubs import CUE, Stub
from tests.test_subtitles_opensubtitles import KEY, house, search  # noqa: F401


def zipped(name: str, text: str) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        archive.writestr(name, CUE.format(text=text))
    return out.getvalue()


def nothing():
    return Stub({("GET", "/subtitles"): lambda h, q, b: (200, {"data": []}, {})})


def broken():
    return Stub({("GET", "/subtitles"): lambda h, q, b: (500, {}, {})})


def podnapisi():
    def find(handler, query, body):
        row = {"id": "PODID", "language": query["language"], "downloads": 3}
        return 200, {"data": [row]}, {}

    def download(handler, query, body):
        return 200, zipped("Film.srt", "from podnapisi"), {}

    return Stub(
        {
            ("GET", "/subtitles/search/advanced"): find,
            ("GET", "/subtitles/PODID/download"): download,
        }
    )


def point(browser, **urls):
    return browser.post(
        "/api/subtitles/settings", json={"urls": urls, "opensubtitles_api_key": KEY}
    )


def test_a_subtitle_missing_on_opensubtitles_is_found_on_podnapisi(house):
    browser, root, _, identifier, _, _ = house
    first, second = nothing(), podnapisi()
    try:
        point(browser, opensubtitles=first.url, podnapisi=second.url)
        done = search(browser, identifier).json()
        assert [(a["provider"], a["language"]) for a in done["added"]] == [("podnapisi", "fr")]
        assert "from podnapisi" in (root / "Film.2026.fr.srt").read_text()
        asked = second.calls[0]
        assert asked[2]["keywords"] and asked[2]["language"] == "fr"
        assert asked[2]["movie_type"] == "movie"
        assert not any(c[1] == "/download" for c in first.calls)
    finally:
        first.close()
        second.close()


def test_a_provider_failure_is_reported_and_the_next_one_is_tried(house):
    browser, root, _, identifier, _, _ = house
    first, second = broken(), podnapisi()
    try:
        point(browser, opensubtitles=first.url, podnapisi=second.url)
        done = search(browser, identifier).json()
        assert done["added"][0]["provider"] == "podnapisi"
        assert [e["provider"] for e in done["errors"]] == ["opensubtitles"]
        assert "500" in done["errors"][0]["message"] and KEY not in json.dumps(done)
    finally:
        first.close()
        second.close()


def test_the_providers_are_tried_in_the_owners_order(house):
    browser, root, _, identifier, _, _ = house
    first, second = nothing(), podnapisi()
    try:
        point(browser, opensubtitles=first.url, podnapisi=second.url)
        saved = browser.post(
            "/api/subtitles/settings", json={"providers": ["podnapisi", "opensubtitles"]}
        ).json()
        assert saved["providers"][:2] == ["podnapisi", "opensubtitles"]
        assert [r["provider"] for r in saved["status"]][:2] == ["podnapisi", "opensubtitles"]
        search(browser, identifier)
        assert first.calls == []  # podnapisi answered first: OpenSubtitles was not asked
        bad = browser.post("/api/subtitles/settings", json={"providers": ["nowhere"]})
        assert bad.status_code == 422
        browser.post("/api/subtitles/settings", json={"disabled": ["podnapisi"]})
    finally:
        first.close()
        second.close()


def test_subdl_with_the_owners_key_and_gestdown_find_an_episode(house):
    browser, root, video, identifier, _, app = house
    media = app.state.agent_service.media
    with media.lock, media.db:
        row = media.db.execute("SELECT body FROM media_items WHERE id=?", (identifier,)).fetchone()
        body = json.loads(row["body"]) | {"tmdb_id": "95396", "series": "Severance"}
        body |= {"season": 1, "episode": 1}
        media.db.execute("UPDATE media_items SET body=? WHERE id=?", (json.dumps(body), identifier))

    def subdl_find(handler, query, body):
        if query.get("api_key") != "subdl-secret-key":
            return 403, {"status": False}, {}
        row = {"url": "/subtitle/1-2.zip", "language": "FR"}
        return 200, {"status": True, "subtitles": [row]}, {}

    subdl = Stub(
        {
            ("GET", "/subtitles"): subdl_find,
            ("GET", "/subtitle/1-2.zip"): lambda h, q, b: (200, zipped("S01E02.srt", "other"), {}),
        }
    )
    subdl.routes[("GET", "/subtitle/1-2.zip")] = lambda h, q, b: (
        200,
        zipped("S01E01.srt", "from subdl"),
        {},
    )
    try:
        saved = browser.post(
            "/api/subtitles/settings",
            json={
                "urls": {"subdl": subdl.url},
                "subdl_api_key": "subdl-secret-key",
                "disabled": ["opensubtitles", "podnapisi"],
            },
        ).json()
        assert "subdl-secret-key" not in json.dumps(saved)
        done = search(browser, identifier).json()
        assert [a["provider"] for a in done["added"]] == ["subdl"]
        assert "from subdl" in (root / "Film.2026.fr.srt").read_text()
        asked = subdl.calls[0][2]
        assert asked["tmdb_id"] == "95396" and asked["type"] == "tv"
        assert asked["season_number"] == "1" and asked["episode_number"] == "1"
    finally:
        subdl.close()

    (root / "Film.2026.fr.srt").unlink()
    gest = Stub(
        {
            ("GET", "/shows/search/Severance"): lambda h, q, b: (
                200,
                {"shows": [{"id": "SHOWID", "tmdbId": 95396}]},
                {},
            ),
            ("GET", "/subtitles/get/SHOWID/1/1/French"): lambda h, q, b: (
                200,
                {"matchingSubtitles": [{"subtitleId": "SUB1", "completed": True}]},
                {},
            ),
            ("GET", "/subtitles/download/SUB1"): lambda h, q, b: (
                200,
                CUE.format(text="from gestdown").encode(),
                {},
            ),
        }
    )
    try:
        browser.post(
            "/api/subtitles/settings",
            json={
                "urls": {"gestdown": gest.url},
                "disabled": ["opensubtitles", "podnapisi", "subdl"],
            },
        )
        done = search(browser, identifier).json()
        assert [a["provider"] for a in done["added"]] == ["gestdown"]
        assert "from gestdown" in (root / "Film.2026.fr.srt").read_text()
    finally:
        gest.close()
