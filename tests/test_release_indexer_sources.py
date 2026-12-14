"""TorrentLinker reads independent L5 catalogues and their actual descriptors."""

from __future__ import annotations

import hashlib
import io
import json
import shutil
import threading
import time
import xml.etree.ElementTree as ET

import httpx
import pytest
import torf

from tests.test_release_sandbox import indexer, media
from torrentlinker.indexer import parse_caps
from torrentlinker.torrent_meta import read_torrent
from torrentlinker.torznab import parse_page


@pytest.fixture
def served_sources(tmp_path):
    if not shutil.which("ffmpeg"):
        pytest.skip("fixture generation requires ffmpeg")
    release = media.write_indexer_sources(tmp_path)
    root = tmp_path / "indexer"
    log = root / "http.jsonl"
    server = indexer.make_server(root / "releases.json", root / "torrents", log, "127.0.0.1", 0)
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    try:
        with httpx.Client(
            base_url=f"http://127.0.0.1:{server.server_port}", trust_env=False
        ) as http:
            yield tmp_path, release, http, log
    finally:
        server.shutdown()
        thread.join()
        server.server_close()


def test_independent_sources_serve_the_files_they_list(served_sources):
    case, releases, http, log = served_sources
    assert set(releases) == {"harbour", "tr4ker", "usenet"}
    titles = set()
    for source, rows in releases.items():
        endpoint = f"/{source}/api"
        assert parse_caps(http.get(endpoint, params={"t": "caps"}).text).categories
        rss = http.get(endpoint, params={"t": "search", "apikey": indexer.API_KEY})
        assert {c.title for c in parse_page(rss.text).items} == {r["name"] for r in rows}
        assert not titles.intersection(r["name"] for r in rows)
        titles.update(r["name"] for r in rows)
        for row in rows:
            found = http.get(
                endpoint, params={"t": "movie", "tmdbid": row["tmdb"], "apikey": indexer.API_KEY}
            )
            [candidate] = parse_page(found.text).items
            assert candidate.title == row["name"] and candidate.size == row["size"]
            descriptor = http.get(candidate.download_url)
            assert descriptor.status_code == 200
            prefix = case / "seeder/complete" / candidate.title
            if source == "usenet":
                assert candidate.is_usenet and not candidate.infohash
                nzb = ET.fromstring(descriptor.content)
                [segment] = nzb.findall(".//{*}segment")
                file = prefix / row["files"][0]
                assert int(segment.attrib["bytes"]) == file.stat().st_size
                assert (
                    segment.text
                    == hashlib.sha256(file.read_bytes()).hexdigest() + "@release.invalid"
                )
                identifier = row["guid"]
            else:
                meta = read_torrent(descriptor.content)
                assert meta.infohash == candidate.infohash == row["infohash"]
                assert torf.Torrent.read_stream(io.BytesIO(descriptor.content)).verify(prefix)
                assert meta.files == {
                    candidate.title + "/" + f: (prefix / f).stat().st_size for f in row["files"]
                }
                identifier = row["infohash"]
            by_id = http.get(
                endpoint, params={"t": "get", "id": identifier, "apikey": indexer.API_KEY}
            )
            assert by_id.content == descriptor.content
    forbidden = releases["harbour"][0]["infohash"]
    assert http.get("/tr4ker/dl/" + forbidden + ".torrent").status_code == 404
    assert (
        http.get("/usenet/api", params={"t": "search", "apikey": "private-probe-key"}).status_code
        == 401
    )
    assert indexer.API_KEY not in log.read_text() and "private-probe-key" not in log.read_text()
    events = [json.loads(line) for line in log.read_text().splitlines()]
    for source in releases:
        own = [e for e in events if e["source"] == source]
        assert [e["count"] for e in own] == list(range(1, len(own) + 1))
        assert [e["elapsed_ns"] for e in own] == sorted(e["elapsed_ns"] for e in own)
        assert {"caps", "movie", "search", "download", "get"} <= {e["operation"] for e in own}


def test_pacing_headers_and_retry_are_isolated_to_harbour(served_sources):
    _, _, http, _ = served_sources

    def search(source, term):
        return http.get(
            f"/{source}/api",
            params={"t": "search", "q": f"Nosferatu {term}", "apikey": indexer.API_KEY},
        )

    capped = search("harbour", "l5paceheaders")
    assert capped.status_code == 200 and len(parse_page(capped.text).items) == 1
    assert (
        capped.headers["X-RateLimit-Remaining"] == "0"
        and capped.headers["X-RateLimit-Reset"] == "8"
    )
    assert search("tr4ker", "l5paceheaders").headers["X-RateLimit-Reset"] == "2"
    assert "X-RateLimit-Remaining" not in search("tr4ker", "l5pacecheck").headers
    refused = search("harbour", "l5retryonce")
    assert refused.status_code == 429 and refused.headers["Retry-After"] == "8"
    assert search("tr4ker", "l5retryonce").status_code == 200
    assert search("harbour", "l5retryonce").status_code == 200


def test_a_source_can_publish_new_rows_without_changing_the_other_indexers(served_sources):
    case, releases, http, _ = served_sources
    path = case / "indexer/harbour/releases.json"
    new = path.with_suffix(".new")
    new.write_text(json.dumps(releases["harbour"][1:]), encoding="utf-8")
    new.replace(path)
    query = {"t": "search", "apikey": indexer.API_KEY}
    for source in releases:
        observed = parse_page(http.get(f"/{source}/api", params=query).text).items
        expected = releases[source][1:] if source == "harbour" else releases[source]
        assert {candidate.title for candidate in observed} == {row["name"] for row in expected}

    start = time.monotonic()
    assert http.get("/tr4ker/api", params={**query, "q": "l5slow"}).status_code == 200
    assert time.monotonic() - start >= 1
