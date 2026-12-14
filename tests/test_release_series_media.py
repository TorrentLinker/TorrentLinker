"""The L3 indexer releases describe the actual, isolated seeder payloads."""

from __future__ import annotations

import hashlib
import shutil
import xml.etree.ElementTree as ET

import pytest

from tests.test_release_sandbox import indexer, load, probe
from torrentlinker.torrent_meta import read_torrent


def test_tvdb_query_filters_series_and_the_feed_exposes_its_id():
    rows = [
        {"name": title, "tvdb": key, "category": 5040, "infohash": h * 40, "size": 8}
        for title, key, h in [("Main.S01E01", "7000001", "a"), ("Kids.S01E01", "7000003", "b")]
    ]
    assert indexer.matching(rows, {"tvdbid": "7000003", "season": "1"}) == rows[1:]
    item = ET.fromstring(indexer.feed(rows, "http://indexer")).find(".//item")
    assert item is not None
    attrs = {a.attrib["name"]: a.attrib["value"] for a in item.findall("{*}attr")}
    assert attrs["tvdbid"] == "7000001"


@pytest.mark.skipif(
    not shutil.which("ffmpeg") or not shutil.which("ffprobe"), reason="requires ffmpeg"
)
def test_season_pack_contains_distinct_upgraded_episodes_with_verified_metainfo(tmp_path):
    releases = load("release_series_media").build(tmp_path)
    assert set(releases) == {"old", "new_episode", "special", "kids", "pack"}
    assert len({r["infohash"] for r in releases.values()}) == 5
    contents = {}
    metadata_names = set()
    for key, row in releases.items():
        descriptor = tmp_path / "indexer/torrents" / (row["infohash"] + ".torrent")
        meta = read_torrent(descriptor.read_bytes())
        assert meta.infohash == row["infohash"]
        root = tmp_path / "seeder/complete"
        assert meta.files == {
            row["name"] + "/" + f: (root / row["name"] / f).stat().st_size for f in row["files"]
        }
        assert sum(meta.files.values()) == row["size"]
        metadata = [path for path in meta.files if path.endswith(".nfo")]
        assert metadata == [f"{row['name']}/{row['name']}.nfo"]
        metadata_names.add(metadata[0].rsplit("/", 1)[-1])
        videos = sorted(p for p in (root / row["name"]).iterdir() if p.suffix == ".mkv")
        assert len(videos) == (3 if key == "pack" else 1)
        for file in videos:
            stream = next(s for s in probe(file)["streams"] if s["codec_type"] == "video")
            assert stream["height"] == (1080 if key == "pack" else 720)
            with file.open("rb") as media:
                contents[file.name] = hashlib.file_digest(media, "sha256").hexdigest()
    assert len(metadata_names) == len(releases)
    assert len({contents[releases[k]["files"][0]] for k in ("old", "new_episode", "pack")}) == 3
