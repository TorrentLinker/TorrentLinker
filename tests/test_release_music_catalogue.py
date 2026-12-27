"""L7 contract: the music client, release edition and cover use the local catalogue's routes."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import time

import httpx
import pytest

from tests.test_release_sandbox import load
from torrentlinker import musicbrainz
from torrentlinker.edition_catalogue import enrich_rows, import_editions

music = load("release_music_catalogue")


def test_music_client_edition_and_cover_contract(tmp_path, monkeypatch):
    catalogue = music.Catalogue()
    observed = []

    def fixture(request):
        reply = catalogue.answer(request.method, str(request.url), dict(request.headers))
        observed.append({"route": reply.route, "status": reply.status})
        return httpx.Response(
            reply.status, content=reply.body, headers={"content-type": reply.kind, **reply.headers}
        )

    transport = httpx.MockTransport(fixture)
    monkeypatch.setattr(
        musicbrainz.net, "client", lambda service="", **kw: httpx.Client(transport=transport, **kw)
    )
    monkeypatch.setattr(musicbrainz, "_PACE", 0)
    client = musicbrainz.MusicBrainz()
    [artist] = client.search(music.ARTIST, "artist")
    assert client.artist(artist["mbid"]) == {"id": music.ARTIST_ID, "name": music.ARTIST}
    [album] = client.search(music.ALBUM, "album")
    group = client.release_group(album["mbid"])
    assert (group["id"], group["artist_ids"], group["type"]) == (
        music.GROUP_ID,
        [music.ARTIST_ID],
        "album",
    )
    assert (group["artist"], group["title"], group["year"]) == (music.ARTIST, music.ALBUM, "2020")

    with httpx.Client(transport=transport) as http:
        reply = http.get(musicbrainz.BASE + "/release/" + music.RELEASE_ID, params={"fmt": "json"})
        source = tmp_path / "releases.jsonl"
        source.write_bytes(reply.raise_for_status().content + b"\n")
        db = tmp_path / "editions.sqlite"
        assert import_editions(db, "musicbrainz", source) == 1
        row = {"category": 3040, "metadata": {"music": {"musicbrainzReleaseId": music.RELEASE_ID}}}
        enrich_rows(db, [row])
        edition = row["metadata"]["edition"]
        assert edition["release_group"] == music.GROUP_ID
        assert edition["artist_credit"] == music.ARTIST and edition["media"][0]["tracks"] == 3
        assert (
            edition["cover_url"]
            == f"https://coverartarchive.org/release/{music.RELEASE_ID}/front-250"
        )
        cover = http.get(edition["cover_url"]).raise_for_status()
        assert cover.headers["Content-Type"] == "image/png" and cover.content.startswith(
            b"\x89PNG\r\n\x1a\n"
        )
    assert [r["route"] for r in observed] == [
        "musicbrainz.artist.search",
        "musicbrainz.artist.lookup",
        "musicbrainz.release-group.search",
        "musicbrainz.release-group.lookup",
        "musicbrainz.release.lookup",
        "coverartarchive.front-250",
    ]
    assert all(r["status"] == 200 for r in observed)


@pytest.mark.parametrize(
    "host,path",
    [
        ("musicbrainz.org", "/ws/2/artist/" + music.ARTIST_ID + "?fmt=json"),
        ("coverartarchive.org", f"/release/{music.RELEASE_ID}/front-250"),
    ],
)
def test_music_provider_errors_and_route_drift(host, path):
    api = music.Catalogue()
    headers = {"host": host}
    for mode, status in (("rate_limit", 429), ("unauthorized", 401), ("not_found", 404)):
        api.set_mode({"mode": mode, "count": 1})
        reply = api.answer("GET", path, headers)
        assert reply.status == status and reply.route is not None and reply.mode == mode
        if status == 429:
            assert int(reply.headers["Retry-After"]) > 0
        assert api.answer("GET", path, headers).status == 200
    api.set_mode({"mode": "slow", "delay": 0.02, "count": 1})
    began = time.monotonic()
    assert api.answer("GET", path, headers).status == 200
    assert time.monotonic() - began >= 0.02
    unknown = re.sub(music.UUID, "00000000-0000-4000-8000-000000000000", path)
    missing = api.answer("GET", unknown, headers)
    assert missing.status == 404 and missing.route is not None
    unsupported = api.answer("GET", "/unknown-resource", headers)
    assert unsupported.status == 404 and unsupported.route is None
    assert api.answer("GET", path, {"host": "incorrect.invalid"}).route is None


@pytest.mark.skipif(
    not (shutil.which("ffmpeg") and shutil.which("ffprobe")), reason="needs FFmpeg tools"
)
def test_release_ids_match_the_actual_sandbox_flac(tmp_path):
    api = music.Catalogue()
    release = json.loads(
        api.answer("GET", "/ws/2/release/" + music.RELEASE_ID, {"host": music.HOSTS[0]}).body
    )
    media = load("release_media")
    for number, entry in enumerate(release["media"][0]["tracks"], 1):
        path = media.flac(tmp_path / f"{number}.flac", number, music.ALBUM, music.ARTIST)
        report = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format_tags", "-of", "json", str(path)],
            capture_output=True,
            check=True,
            timeout=15,
        )
        tags = {k.upper(): v for k, v in json.loads(report.stdout)["format"]["tags"].items()}
        assert (tags["ARTIST"], tags["ALBUM"], tags["DATE"]) == (
            music.ARTIST,
            music.ALBUM,
            release["date"],
        )
        assert (tags["MUSICBRAINZ_ALBUMID"], tags["MUSICBRAINZ_TRACKID"]) == (
            release["id"],
            entry["recording"]["id"],
        )
