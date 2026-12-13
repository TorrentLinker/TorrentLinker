import gzip
import hashlib
import io
import json
from contextlib import closing
from xml.etree import ElementTree as ET

import pytest

from torrentlinker.discogs_catalogue import Catalogue, barcode_key, build, build_barcodes, records
from torrentlinker.discogs_matching import assess, match_catalogue
from torrentlinker.edition_catalogue import enrich_rows

CREDIT = "<artists><artist><id>12</id><name>Belle &amp; Jasmin</name></artist></artists>"
TRACKS = (
    "<tracklist>"
    + "".join(
        f"<track><position>{pos}</position><title>{name}</title></track>"
        for pos, name in (("A1", "Nightfall"), ("A2", "Northern Star"), ("B1", "Last Train"))
    )
    + "</tracklist>"
)


def release(identifier=7, master_id=3):
    return (
        f'<release id="{identifier}">'
        + CREDIT
        + "<title>Northbound</title>"
        + f"<master_id>{master_id}</master_id>"
        + TRACKS
        + '<identifiers><identifier type="Barcode" value="0 12345 67890 5"/></identifiers>'
        + '<formats><format name="Vinyl" qty="1"/></formats></release>'
    )


def item():
    return {
        "tracker": "c411",
        "hash": "a" * 40,
        "listing": "Belle.And.Jasmin.Northbound.2004.FLAC-G",
        "music": {"artist": "Belle & Jasmin", "title": "Northbound", "artistKey": "dg:12"},
        "files": ["B1 Last Train.flac", "A2 Northern Star.flac", "A1 Nightfall.flac"],
    }


def master():
    return '<master id="3">' + CREDIT + "<title>Northbound</title></master>"


def snapshot(root):
    checks = []
    for k, entries in {
        "artist": ["<artist><id>12</id><name>Belle &amp; Jasmin (2)</name></artist>"],
        "label": ["<label><id>15</id><name>Test Recordings</name></label>"],
        "master": [master()],
        "release": [release(), release(8)],
    }.items():
        raw = ("\n".join([f"<{k}s>", *entries, f"</{k}s>"]) + "\n").encode()
        out = root / f"discogs_20261201_{k}s.xml.gz"
        out.write_bytes(gzip.compress(raw))
        checks.append(f"{hashlib.sha256(out.read_bytes()).hexdigest()} {out.name}")
    (root / "SHA256SUMS").write_text("\n".join(checks))


def test_complete_offline_index_and_hash_scoped_enrichment(tmp_path):
    pytest.importorskip("indexed_gzip")
    snapshot(tmp_path)
    for k, n in (("artist", 1), ("label", 1), ("master", 1), ("release", 2)):
        assert build(tmp_path, k) == n
    assert build_barcodes(tmp_path) == 2
    assert barcode_key("0012345678905") == barcode_key("012345678905")
    assert barcode_key("012345678909") is None
    with closing(Catalogue(tmp_path, "artist")) as artists:
        assert artists.ids("name", "Belle & Jasmin") == [12]
        assert artists.ids("name", "Belle & Jasmin (2)") == [12]
        assert artists.ids("name", "Belle & Jasmin (3)") == []
    with closing(Catalogue(tmp_path, "label")) as labels:
        assert labels.ids("name", "Test Recordings") == [15]
        assert labels.get(15).findtext("name") == "Test Recordings"
    with closing(Catalogue(tmp_path, "release")) as releases:
        assert releases.ids("master", 3) == [7, 8]
        assert releases.ids("barcode", "0012345678905") == [7, 8]
        assert releases.get(8).findtext("formats/format") == ""
        assert releases.get(50) is None
    r = item()
    r["barcodes"] = ["012345678905"]
    inputs = tmp_path / "inputs"
    inputs.write_text(json.dumps(r))
    db = tmp_path / "editions.sqlite"
    report = tmp_path / "report"
    assert match_catalogue(tmp_path, inputs, report, db) == {"verified album": 1}
    audit = json.loads(report.read_text())
    assert audit["pressing_id"] is None
    assert audit["discogs_album"]["matching_references"] == 2
    selected = [
        {
            "category": 3010,
            "hash": r["hash"],
            "title": r["listing"],
            "metadata": {"music": r["music"]},
        }
    ]
    enrich_rows(db, selected)
    assert selected[0]["metadata"]["discogs_album"]["master_id"] == 3
    assert "edition" not in selected[0]["metadata"]
    inputs.write_text(json.dumps({**r, "files": ["01 unrelated.flac"]}))
    match_catalogue(tmp_path, inputs, tmp_path / "recheck", db)
    selected[0]["metadata"] = {"music": r["music"]}
    enrich_rows(db, selected)
    assert "discogs_album" not in selected[0]["metadata"]


@pytest.mark.parametrize(
    "problem",
    [
        "swapped",
        "another master",
        "missing track",
        "namesake",
        "master credit",
        "conflicting release",
    ],
)
def test_conflicting_evidence_remains_unmatched(problem):
    r = item()
    refs = [ET.fromstring(release())]
    masters = {3: ET.fromstring(master())}
    if problem == "swapped":
        r["files"] = ["A2 Nightfall.flac", "A1 Northern Star.flac", "B1 Last Train.flac"]
    elif problem == "another master":
        refs.append(ET.fromstring(release(8, 4)))
        masters[4] = ET.fromstring(master().replace('id="3"', 'id="4"'))
    elif problem == "missing track":
        r["files"].pop()
    elif problem == "namesake":
        r["music"]["artistKey"] = "dg:99"
    elif problem == "master credit":
        masters[3].find("artists/artist/id").text = "99"
    else:
        r["discogs_release_ids"] = [99]
    assert assess(r, refs, masters)[1] is None


def test_rejects_truncation_and_invalid_checksum(tmp_path):
    with pytest.raises(ValueError, match="Incomplete"):
        list(records(io.BytesIO(b'<releases>\n<release id="1">'), "release"))
    snapshot(tmp_path)
    (tmp_path / "discogs_20261201_labels.xml.gz").write_bytes(b"damaged")
    with pytest.raises(ValueError, match="Checksum mismatch"):
        build(tmp_path, "label")


def test_side_numbered_wav_can_confirm_album_without_assigning_vinyl_pressing():
    row = item()
    row["listing"] = row["listing"].replace(".FLAC-", ".WAV-")
    row["files"] = [p.replace(".flac", ".wav") for p in row["files"]]
    status, match = assess(row, [ET.fromstring(release())], {3: ET.fromstring(master())})
    assert status == "verified album"
    assert match["side_numbered_files"]
    assert match["reference_formats"] == ["Vinyl"]
