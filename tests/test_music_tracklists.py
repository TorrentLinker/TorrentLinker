import json
from copy import deepcopy

import pytest

from torrentlinker.edition_catalogue import enrich_rows, main
from torrentlinker.music_tracklists import audio_positions, verify_manifest

ARTIST = "aaaa0000-0000-0000-0000-000000000001"
GROUP = "bbbb0000-0000-0000-0000-000000000002"


def album():
    credits = [{"artist": {"id": ARTIST, "name": "Radio Moscow"}, "name": "Radio Moscow"}]
    titles = ["Death of a Queen", "I Just Don't Know", "Broke Down"]
    group = {
        "id": GROUP,
        "title": "Live at Rockpalast 2015",
        "primary-type": "Album",
        "secondary-types": ["Live"],
        "artist-credit": credits,
    }
    reference = {
        "title": group["title"],
        "artist-credit": credits,
        "release-group": group,
        "media": [
            {
                "position": 1,
                "track-count": 3,
                "tracks": [{"position": n, "title": t} for n, t in enumerate(titles, 1)],
            }
        ],
    }
    return {
        "tracker": "c411",
        "hash": "a" * 40,
        "listing": "Radio.Moscow.Live.at.Rockpalast.2015.2020.FLAC-GROUP",
        "music": {
            "artist": "Radio Moscow",
            "artistKey": "mb:" + ARTIST,
            "title": "Live at Rockpalast",
            "type": "album",
        },
        "files": [f"{n:02} {t}.flac" for n, t in reversed(list(enumerate(titles, 1)))],
        "references": [reference],
    }


@pytest.mark.parametrize(
    "problem",
    [
        "missing",
        "bonus",
        "swapped",
        "wrong recording",
        "wrong artist",
        "wrong concert",
        "packed",
        "generic",
        "conflicting id",
        "competing",
        "identical groups",
        "different current name",
    ],
)
def test_uncertain_album_stays_open(problem):
    row = album()
    if problem == "missing":
        row["files"].pop()
    elif problem == "bonus":
        row["files"].append("04 Bonus.flac")
    elif problem == "swapped":
        row["files"][-2:] = ["01 I Just Don't Know.flac", "02 Death of a Queen.flac"]
    elif problem == "wrong recording":
        row["files"][0] = "03 Broke Down (remix).flac"
    elif problem == "wrong artist":
        row["music"]["artistKey"] = "mb:" + GROUP
    elif problem == "wrong concert":
        row["listing"] = row["listing"].replace("Rockpalast", "Nottingham")
    elif problem == "packed":
        row["files"].append("Disc 2.rar")
    elif problem == "generic":
        for i, t in enumerate(row["references"][0]["media"][0]["tracks"], 1):
            t["title"] = f"Track {i}"
        row["files"] = [f"{i:02} Track {i}.flac" for i in range(1, 4)]
    elif problem == "conflicting id":
        row["reported_group"] = ARTIST
    elif problem == "competing":
        row["competing_groups"] = [GROUP, ARTIST]
    elif problem == "identical groups":
        other = deepcopy(row["references"][0])
        other["release-group"]["id"] = ARTIST
        row["references"].append(other)
    else:
        row["torrent_name"] = row["listing"].replace("Rockpalast", "Berlin")
    assert verify_manifest(row)[1] is None


def test_disc_positions_are_unambiguous():
    assert audio_positions(["CD 1/2-01 Name.flac"]) == {}
    assert audio_positions(["101 Name.flac", "201 Other.flac"]) == {(1, 1): "Name", (2, 1): "Other"}
    assert audio_positions(["CD 1/01 Name.flac", "CD 2/201 Other.flac"]) == {
        (1, 1): "Name",
        (2, 1): "Other",
    }
    assert audio_positions(["01 Name.flac", "01 Other.flac"]) == {}


def test_hash_scoped_group_without_pressing_and_revocation(tmp_path):
    record = album()
    record["references"].append(deepcopy(record["references"][0]))
    db = tmp_path / "editions.sqlite"
    src = tmp_path / "evidence.jsonl"

    def apply(report):
        src.write_text(json.dumps(record) + "\n")
        assert (
            main(
                [
                    "--database",
                    str(db),
                    "verify-music-tracks",
                    str(src),
                    "--report",
                    str(tmp_path / report),
                ]
            )
            == 0
        )

    def select(**changes):
        item = {
            "title": record["listing"],
            "hash": record["hash"],
            "category": 3010,
            "metadata": {"music": record["music"]},
            **changes,
        }
        enrich_rows(db, [item])
        return item["metadata"]

    apply("first")
    matched = select()
    assert matched["musicbrainz_release_group"]["id"] == GROUP
    assert "edition" not in matched
    assert "musicbrainz_release_group" not in select(tracker="other")
    assert "musicbrainz_release_group" not in select(hash="f" * 40)
    assert "musicbrainz_release_group" not in select(title="Different listing")
    record["files"].pop()
    apply("second")
    assert "musicbrainz_release_group" not in select()


def test_generic_live_tag_requires_a_named_concert_and_live_group():
    record = album()
    record["files"][0] = "03 Broke Down (Live).flac"
    assert verify_manifest(record)[0] == "matched"
    record["references"][0]["release-group"]["secondary-types"] = []
    assert verify_manifest(record)[1] is None
    record = album()
    record["files"][0] = "03 Broke Down (Live in Berlin).flac"
    assert verify_manifest(record)[1] is None


def test_featured_performer_must_be_documented_on_that_track():
    record = album()
    record["files"][0] = "03 Broke Down (feat. Guest).flac"
    assert verify_manifest(record)[1] is None
    record["references"][0]["media"][0]["tracks"][-1]["artists"] = ["Radio Moscow", "Guest"]
    assert verify_manifest(record)[0] == "matched"


def test_volume_and_ep_labels_require_the_same_number_and_form():
    record = album()
    ref = record["references"][0]
    group = ref["release-group"]
    group.update(title="Sessions, Volume 2")
    group["primary-type"] = "EP"
    ref["title"] = group["title"]
    record["music"]["type"] = "ep"
    record["listing"] = "Radio.Moscow.Sessions.Vol.II.EP.2020.FLAC-GROUP"
    assert verify_manifest(record)[0] == "matched"
    record["listing"] = record["listing"].replace(".II.", ".III.")
    assert verify_manifest(record)[1] is None


def test_side_numbers_must_agree_with_the_reference():
    rec = album()
    tracks = rec["references"][0]["media"][0]["tracks"]
    for t, number in zip(tracks, ["A1", "A2", "B1"], strict=True):
        t["number"] = number
    rec["files"] = [t["number"] + " - " + t["title"] + ".flac" for t in reversed(tracks)]
    assert verify_manifest(rec)[0] == "matched"
    tracks[1]["number"] = "B2"
    assert verify_manifest(rec)[1] is None


def test_duplicate_evidence_rolls_back_the_batch(tmp_path):
    from torrentlinker.music_tracklists import verify_manifests

    record = album()
    src = tmp_path / "evidence.jsonl"
    db = tmp_path / "editions.sqlite"
    src.write_text((json.dumps(record) + "\n") * 2)
    with pytest.raises(ValueError, match="Duplicate evidence"):
        verify_manifests(db, src, tmp_path / "report")
    item = {
        "title": record["listing"],
        "hash": record["hash"],
        "category": 3010,
        "metadata": {"music": record["music"]},
    }
    enrich_rows(db, [item])
    assert "musicbrainz_release_group" not in item["metadata"]
