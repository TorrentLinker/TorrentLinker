"""Verify the L11 torrents against the payloads and archive members used by real clients."""

import hashlib
import io
import subprocess
import threading
import zipfile
from pathlib import Path

import httpx
import torf

from tests.test_release_sandbox import indexer, media, needs_tools
from torrentlinker.torrent_meta import read_torrent
from torrentlinker.torznab import parse_page


@needs_tools
def test_two_sources_offer_different_hashes_for_the_same_complete_files(tmp_path):
    releases = media.write_completion_sources(tmp_path)
    root = tmp_path / "indexer"
    server = indexer.make_server(root / "releases.json", root / "torrents", None, "127.0.0.1", 0)
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    try:
        with httpx.Client(
            base_url=f"http://127.0.0.1:{server.server_port}", trust_env=False
        ) as http:
            by_source = {}
            info = {}
            for source in ("harbour", "tr4ker"):
                feed = http.get(f"/{source}/api", params={"t": "search", "apikey": indexer.API_KEY})
                candidates = parse_page(feed.text).items
                by_source[source] = {c.infohash for c in candidates}
                for c in candidates:
                    row = next(r for r in releases.values() if r["infohash"] == c.infohash)
                    response = http.get(c.download_url)
                    response.raise_for_status()
                    data = response.content
                    torrent = torf.Torrent.read_stream(io.BytesIO(data))
                    assert list(torrent.trackers.flat) == [media.TRACKER]
                    assert torrent.private
                    meta = read_torrent(data)
                    assert meta.infohash == c.infohash
                    folder = tmp_path / "seeder/complete" / row["name"]
                    assert torrent.verify(folder)
                    files = [str(f) for f in torrent.files]
                    assert set(files) == {row["name"] + "/" + f for f in row["files"]}
                    stream = b""
                    for file in files:
                        content = (folder.parent / file).read_bytes()
                        assert (
                            hashlib.sha256(content).hexdigest()
                            == row["payload_sha256"][str(Path(file).relative_to(folder.name))]
                        )
                        stream += content
                    pieces = b"".join(
                        hashlib.sha1(stream[i : i + torrent.piece_size]).digest()
                        for i in range(0, len(stream), torrent.piece_size)
                    )
                    assert pieces == torrent.metainfo["info"]["pieces"]
                    info[c.infohash] = (files, pieces, torrent.source)
            original = releases["original"]
            twin = releases["twin"]
            assert by_source == {
                "harbour": {releases[k]["infohash"] for k in ("original", "zip", "7z", "fast_zip")},
                "tr4ker": {twin["infohash"]},
            }
            assert original["infohash"] != twin["infohash"]
            left, right = info[original["infohash"]], info[twin["infohash"]]
            assert left[:2] == right[:2] and left[2] != right[2]
            assert original["payload_sha256"] == twin["payload_sha256"]
    finally:
        server.shutdown()
        thread.join()
        server.server_close()


@needs_tools
def test_archives_have_exactly_the_expected_member_and_reproducible_bytes(tmp_path):
    first = media.write_completion_sources(tmp_path / "a")
    second = media.write_completion_sources(tmp_path / "b")
    for key in first:
        assert first[key]["payload_sha256"] == second[key]["payload_sha256"]
        assert first[key]["infohash"] != second[key]["infohash"]  # independent sandbox swarms
    assert set(first["zip"]["members_sha256"].values()).isdisjoint(
        first["7z"]["members_sha256"].values()
    )
    assert first["fast_zip"]["size"] < 16 * 1024
    for kind in ("zip", "7z", "fast_zip"):
        row = first[kind]
        root = tmp_path / "a/seeder/complete" / row["name"]
        [archive] = root.iterdir()
        [member] = row["members_sha256"]
        assert Path(member).name == member and member.endswith(".mkv")
        if kind in ("zip", "fast_zip"):
            with zipfile.ZipFile(archive) as packed:
                assert packed.namelist() == [member]
                assert packed.testzip() is None
                data = packed.read(member)
        else:
            result = subprocess.run(
                ["7z", "l", "-ba", "-slt", str(archive)], capture_output=True, check=True, text=True
            )
            assert [s for s in result.stdout.splitlines() if s.startswith("Path = ")] == [
                f"Path = {member}"
            ]
            data = subprocess.run(
                ["7z", "x", "-so", str(archive), member], check=True, capture_output=True
            ).stdout
        assert hashlib.sha256(data).hexdigest() == row["members_sha256"][member]
        assert row["members_sha256"] == second[kind]["members_sha256"]
