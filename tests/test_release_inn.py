"""A native local news server holds the exact generated file referenced by its NZB."""

import json
import os
import zlib
from pathlib import Path
from xml.etree import ElementTree as ET

import pytest

from tests.test_release_sandbox import load


def test_yenc_binary_round_trip_checks_crc_and_size():
    inn = load("release_inn")
    payload = bytes(range(256)) * 17
    start, *lines, end = inn.yenc(payload, "fixture.mkv")
    assert start == b"=ybegin line=128 size=4352 name=fixture.mkv"
    assert end == f"=yend size=4352 crc32={zlib.crc32(payload):08x}".encode()
    assert all(1 <= len(line) <= 128 and not line.endswith(b"=") for line in lines)
    data = iter(b"".join(lines))
    assert bytes(((n if n != 61 else next(data) - 64) - 42) % 256 for n in data) == payload


@pytest.mark.skipif(
    not os.environ.get("TL_REL_DATA"), reason="requires the isolated release sandbox"
)
def test_generated_video_is_posted_to_inn_and_named_by_exact_nzb_segment(tmp_path):
    import hashlib

    from tests.test_release_live import ENV, sandbox

    inn = load("release_inn")
    case = Path(ENV["TL_REL_DATA"]) / "scenarios" / (tmp_path.parent.name + "-inn")
    case.mkdir()
    proof = Path(ENV["TL_REL_EVIDENCE"]) / "usenet" / case.name
    proof.mkdir(parents=True)
    path = sandbox.release_media.video(case / "Nosferatu.1922.MULTi.1080p.WEB.H264-L9.mkv")
    with inn.news_server(case) as server:
        item = server.post_file(path)
        assert item.size == path.stat().st_size
        assert item.sha256 == hashlib.sha256(path.read_bytes()).hexdigest()
        tree = ET.fromstring(item.nzb)
        (segment,) = tree.findall(".//{*}segment")
        assert segment.text == item.message_id and segment.get("number") == "1"
        assert int(segment.attrib["bytes"]) == item.article_bytes > item.size
        assert tree.find(".//{*}group").text == inn.GROUP
        (proof / "article.nzb").write_bytes(item.nzb)
        (proof / "article.json").write_text(
            json.dumps(
                {
                    "group": inn.GROUP,
                    "message_id": item.message_id,
                    "filename": item.filename,
                    "payload_bytes": item.size,
                    "sha256": item.sha256,
                    "article_bytes": item.article_bytes,
                    "post_status": 240,
                    "body_status": 222,
                },
                indent=2,
            )
        )
