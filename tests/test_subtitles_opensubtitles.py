"""OpenSubtitles.com subtitles (#282): the Owner's key, languages, hash before title, sidecar
.srt beside the video, a rate limit and a daily quota respected and reported. The provider is a
stub server on this machine; nothing real is reached."""

from __future__ import annotations

import json
import shutil
import struct
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from tests.subtitle_stubs import CUE, Stub
from tests.test_media_api import login, media_app, scan
from torrentlinker.subtitle_search import moviehash

KEY = "os-key-1234567890abcdef"


def big_video(path: Path) -> None:
    if shutil.which("ffmpeg") is None:
        pytest.skip("ffmpeg is not installed")
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "nullsrc=s=320x240:d=4:r=25,geq=random(1)*255:128:128",
        ]
        + ["-c:v", "libx264", "-crf", "8", "-pix_fmt", "yuv420p", str(path)],
        check=True,
    )
    assert path.stat().st_size > 131072


def opensubtitles(*, quota=2, limited=False, known_hash=True):
    state = {"quota": quota}

    def subtitles(handler, query, body):
        if limited:
            return 429, {"message": "slow"}, {"retry-after": "30"}
        rows = []
        if "moviehash" in query and not known_hash:
            return 200, {"data": []}, {}
        if "moviehash" in query:
            rows.append(
                {"attributes": {"language": query["languages"], "download_count": 5,
                                "moviehash_match": True, "files": [{"file_id": 11}]}}
            )  # fmt: skip
        else:
            rows.append(
                {"attributes": {"language": query["languages"], "download_count": 9999,
                                "moviehash_match": False, "files": [{"file_id": 22}]}}
            )  # fmt: skip
        return 200, {"data": rows}, {}

    def download(handler, query, body):
        if handler.headers.get("Api-Key") != KEY:
            return 401, {}, {}
        if state["quota"] <= 0:
            return 406, {"remaining": 0, "allowed_downloads": 2,
                         "reset_time_utc": "2026-12-12T00:00:00Z"}, {}  # fmt: skip
        state["quota"] -= 1
        link = f"{stub.url}/file/{body['file_id']}.srt"
        return 200, {"link": link, "remaining": state["quota"], "allowed": 2,
                     "reset_time_utc": "2026-12-12T00:00:00Z"}, {}  # fmt: skip

    def file(handler, query, body):
        return 200, CUE.format(text=f"sub from {handler.path}").encode(), {}

    stub = Stub({("GET", "/subtitles"): subtitles, ("POST", "/download"): download})
    stub.routes.update({("GET", f"/file/{n}.srt"): file for n in (11, 22)})
    return stub


@pytest.fixture
def house(tmp_path, monkeypatch):
    app, root = media_app(tmp_path)
    video = root / "Film.2026.mkv"
    big_video(video)
    stubs: list[Stub] = []
    with TestClient(app) as browser:
        login(browser)
        # Index the fixture before the test installs its subtitle provider.
        with monkeypatch.context() as indexing:
            indexing.setattr(app.state.agent_service.media, "arrived", None)
            scan(browser)
        item = browser.get("/api/media?client_id=default&kind=video").json()["rows"][0]

        def configure(stub, **extra):
            stubs.append(stub)
            return browser.post(
                "/api/subtitles/settings",
                json={
                    "urls": {"opensubtitles": stub.url},
                    "opensubtitles_api_key": KEY,
                    "disabled": ["podnapisi", "subdl", "gestdown"],
                    **extra,
                },
            )

        yield browser, root, video, item["id"], configure, app
    for stub in stubs:
        stub.close()


def search(browser, identifier):
    return browser.post(
        f"/api/media/items/{identifier}/subtitles/search", json={"client_id": "default"}
    )


def test_the_moviehash_is_the_opensubtitles_one(tmp_path):
    path = tmp_path / "v.bin"
    data = bytes(range(256)) * 600  # 153,600 bytes
    path.write_bytes(data)
    total = len(data)
    for chunk in (data[:65536], data[-65536:]):
        total += sum(struct.unpack("<8192Q", chunk))
    assert moviehash(path) == f"{total & 0xFFFFFFFFFFFFFFFF:016x}"
    small = tmp_path / "s.bin"
    small.write_bytes(b"x" * 1000)
    assert moviehash(small) == ""


def test_the_key_is_stored_with_the_credentials_and_never_shown_in_full(house):
    browser, _, _, _, configure, app = house
    stub = opensubtitles()
    answer = configure(stub).json()
    assert KEY not in json.dumps(answer)
    row = next(r for r in answer["status"] if r["provider"] == "opensubtitles")
    assert row["configured"] and row["key"] == "…cdef"
    assert app.state.agent_service.setup.secrets.get("opensubtitles-api-key") == KEY
    assert KEY not in json.dumps(browser.get("/api/subtitles/settings").json())
    assert browser.get("/api/subtitles/settings").json()["languages"] == ["fr"]


def test_a_missing_subtitle_is_fetched_by_file_hash_before_any_title_match(house):
    browser, root, video, identifier, configure, _ = house
    stub = opensubtitles()
    configure(stub, languages=["fr"])
    done = search(browser, identifier)
    assert done.status_code == 200, done.text
    body = done.json()
    assert [(a["language"], a["provider"], a["hash_match"]) for a in body["added"]] == [
        ("fr", "opensubtitles", True)
    ]
    written = root / "Film.2026.fr.srt"
    assert written.exists() and "/file/11.srt" in written.read_text()  # the hash match, file 11
    asked = [c for c in stub.calls if c[1] == "/subtitles"]
    assert asked[0][2]["moviehash"] == moviehash(video)
    download = next(c for c in stub.calls if c[1] == "/download")
    assert download[4]["Api-Key"] == KEY and download[3] == {"file_id": 11, "sub_format": "srt"}
    # Already there: a second search finds nothing missing and asks no one.
    again = search(browser, identifier).json()
    assert again["added"] == [] and again["missing"] == []
    assert body["providers"][0]["quota_remaining"] == 1


def test_without_a_hash_match_the_tmdb_id_and_episode_are_asked(house):
    browser, root, video, identifier, configure, app = house
    stub = opensubtitles(known_hash=False)
    configure(stub, languages=["en"])
    media = app.state.agent_service.media
    with media.lock, media.db:
        row = media.db.execute("SELECT body FROM media_items WHERE id=?", (identifier,)).fetchone()
        body = json.loads(row["body"])
        body.update(tmdb_id="603", series="Matrix", season=1, episode=3)
        media.db.execute("UPDATE media_items SET body=? WHERE id=?", (json.dumps(body), identifier))
    done = search(browser, identifier).json()
    assert [a["hash_match"] for a in done["added"]] == [False]
    assert (root / "Film.2026.en.srt").exists()
    queries = [c[2] for c in stub.calls if c[1] == "/subtitles"]
    assert queries[-1] == {"languages": "en", "parent_tmdb_id": "603",
                           "season_number": "1", "episode_number": "3"}  # fmt: skip


def test_the_daily_quota_and_the_rate_limit_are_respected_and_reported(house):
    browser, root, video, identifier, configure, _ = house
    stub = opensubtitles(quota=0)
    configure(stub, languages=["fr", "en"])
    body = search(browser, identifier).json()
    assert body["added"] == [] and body["missing"] == ["fr", "en"]
    assert "quota" in body["errors"][0]["message"]
    provider = body["providers"][0]
    assert provider["quota_remaining"] == 0 and provider["quota_reset"].startswith("2026-12-12")
    downloads = len([c for c in stub.calls if c[1] == "/download"])
    assert downloads == 1  # the second language did not ask again: the quota is known to be spent

    limited = opensubtitles(limited=True)
    configure(limited, languages=["fr"])
    saved = search(browser, identifier).json()
    assert "slow down" in saved["errors"][0]["message"]
    assert saved["providers"][0]["rate_limited_for"] > 0
    again = search(browser, identifier).json()
    asked = len([c for c in limited.calls if c[1] == "/subtitles"])
    assert "waiting" in again["errors"][0]["message"] and asked == 1  # not asked while limited


def test_a_new_video_gets_its_subtitles_and_a_file_without_any_is_asked_once(house):
    browser, root, video, identifier, configure, app = house
    stub = opensubtitles()
    configure(stub, languages=["fr"])
    subtitles = app.state.subtitles
    assert subtitles.search_new("default", [identifier]) == 1
    assert (root / "Film.2026.fr.srt").exists()
    (root / "Film.2026.fr.srt").unlink()
    assert subtitles.search_new("default", [identifier]) == 0  # searched lately: not again
    browser.post("/api/subtitles/settings", json={"automatic": False})
    subtitles.search_new("default", ["other"])  # off: nothing asked, no error
    assert len([c for c in stub.calls if c[1] == "/download"]) == 1


def test_a_ranger_arrival_tells_the_subtitle_search(house):
    browser, root, video, identifier, configure, app = house
    media = app.state.agent_service.media
    heard = []
    media.arrived = lambda client, ids: heard.append((client, ids))
    arrival = root / "Arrival.2026.mkv"
    shutil.copy(video, arrival)  # a file the library has not read: a Ranger arrival
    media.follow(root / "Elsewhere" / "Arrival.2026.mkv", arrival)
    assert heard and heard[0][0] == "default" and len(heard[0][1]) == 1
