import io
import json
import sqlite3
import tarfile

from torrentlinker.edition_catalogue import enrich_rows, main


def test_music_catalogue_matches_groups_and_keeps_pressings_open(tmp_path, capsys):
    db = tmp_path / "editions.sqlite"
    catalogue = tmp_path / "catalogue.sqlite"
    archive = tmp_path / "release-group.tar.xz"
    album = {"artist": "Artist", "title": "Test – album"}
    listings = [
        album,
        album,
        {**album, "artist": "Other"},
        {**album, "musicbrainzReleaseGroupId": "conflict"},
    ]
    with sqlite3.connect(catalogue) as conn:
        conn.execute("CREATE TABLE catalogue(tracker,infohash,title,category,metadata)")
        conn.executemany(
            "INSERT INTO catalogue VALUES('tracker',?,'release',3010,?)",
            [(str(i), json.dumps({"music": m})) for i, m in enumerate(listings)],
        )
    group = {
        "id": "one",
        "title": "Test-album",
        "artist-credit": [{"name": "Printed credit", "artist": {"name": "Artist"}}],
    }

    def scan(groups, report):
        data = "\n".join(map(json.dumps, groups)).encode()
        with tarfile.open(archive, "w:xz") as tar:
            obj = tarfile.TarInfo("mbdump/release-group")
            obj.size = len(data)
            tar.addfile(obj, io.BytesIO(data))
        assert (
            main(
                [
                    "--database",
                    str(db),
                    "match-music",
                    str(catalogue),
                    str(archive),
                    "--snapshot",
                    "test",
                    "--report",
                    str(tmp_path / report),
                ]
            )
            == 0
        )
        return json.loads(capsys.readouterr().out)

    assert scan([group], "first.jsonl") == {"matched": 2, "unmatched": 1, "conflicting_id": 1}

    def selection():
        rows = [{"title": "release", "category": 3010, "metadata": {"music": m}} for m in listings]
        enrich_rows(db, rows)
        return [r["metadata"] for r in rows]

    result = selection()
    assert result[0]["musicbrainz_release_group"]["id"] == "one"
    assert all("edition" not in row for row in result)
    assert "musicbrainz_release_group" not in result[-1]
    # The next snapshot has a second group with the same artist/title.
    assert scan([group, {**group, "id": "two"}], "second.jsonl") == {"ambiguous": 3, "unmatched": 1}
    assert all("musicbrainz_release_group" not in row for row in selection())
    first_line = json.loads((tmp_path / "second.jsonl").read_text().splitlines()[0])
    assert first_line["candidate_groups"] == ["one", "two"]
    assert first_line["release_id"] is None


def test_artist_and_album_aliases_require_the_full_credit():
    from torrentlinker.music_matching import group_candidates

    group = {
        "id": "g",
        "title": "Original",
        "aliases": [{"name": "Translated"}],
        "artist-credit": [
            {
                "artist": {"name": "Singer", "aliases": [{"name": "Alias", "type": "Artist name"}]},
                "name": "Singer",
                "joinphrase": "",
            }
        ],
    }
    duet = {
        **group,
        "id": "duet",
        "artist-credit": [
            {**group["artist-credit"][0], "joinphrase": " & "},
            {"name": "Guest", "artist": {"name": "Guest"}},
        ],
    }
    wanted = {("alias", "translated"), ("singer & guest", "original"), ("guest", "original")}
    hits = group_candidates(wanted, [json.dumps(g).encode() for g in (group, duet)])
    assert set(hits["alias", "translated"]) == {"g"}
    assert set(hits["singer & guest", "original"]) == {"duet"}
    assert ("guest", "original") not in hits


def test_release_form_and_mastering_note_disambiguate_album_but_never_pressing(tmp_path):
    from torrentlinker.music_matching import base_music_key, music_key, record_matches

    album = {"artist": "Artist", "title": "Home (Expanded Version; 2017 Remaster)", "type": "album"}
    single = {**album, "title": "Home", "type": "single"}
    rows = [album, single, {**single, "type": "EP"}, {**album, "title": "Home (Live)"}]
    catalogue = [{"tracker": "demo", "hash": str(i), "music": m} for i, m in enumerate(rows)]
    db = tmp_path / "edition.sqlite"
    hits = {
        music_key(single): {"a": {"id": "a", "type": "Album"}, "s": {"id": "s", "type": "Single"}}
    }
    assert base_music_key(album) == music_key(single)
    assert record_matches(db, catalogue, hits, "snapshot", tmp_path / "records.jsonl") == {
        "matched": 2,
        "conflicting_type": 1,
        "unmatched": 1,
    }
    selected = [{"category": 3010, "title": m["title"], "metadata": {"music": m}} for m in rows]
    enrich_rows(db, selected)
    assert [r["metadata"].get("musicbrainz_release_group", {}).get("id") for r in selected] == [
        "a",
        "s",
        None,
        None,
    ]
    assert all("edition" not in r["metadata"] for r in selected)
    assert base_music_key({**album, "title": "Home (Volume 2)"}) != music_key(single)


def test_live_and_remix_with_same_album_title():
    from torrentlinker.music_matching import compatible_form, listing_type

    assert compatible_form("live", {"type": "Album", "secondary_types": ["Compilation", "Live"]})
    assert not compatible_form("live", {"type": "Album", "secondary_types": ["Remix"]})
    assert compatible_form(
        listing_type({"type": "mixtape"}), {"secondary_types": ["Mixtape/Street"]}
    )
    assert compatible_form("soundtrack", {"type": "Album", "secondary_types": []})


def test_release_labels_artist_identity_and_corroborated_collaborations():
    from torrentlinker.music_matching import candidate_evidence, group_candidates, search_keys

    mbid = "01234567-aaaa-bbbb-cccc-123456789012"
    other = "01234567-aaaa-bbbb-cccc-123456789013"

    def credit(name, key, join=""):
        return {"name": name, "joinphrase": join, "artist": {"name": name, "id": key}}

    def group(title, credits, secondary=()):
        return json.dumps(
            {
                "id": title,
                "title": title,
                "artist-credit": credits,
                "primary-type": "Album",
                "secondary-types": secondary,
            }
        ).encode()

    records = [
        group("Head Music", [credit("Suede", mbid)]),
        group("Plénitude!", [credit("A & B", mbid)]),
        group("Film: Original Motion Picture Score", [credit("Composer", mbid)], ["Soundtrack"]),
        group(
            "Belly Dance Fever",
            [credit("Elias Rahbani", mbid, " & "), credit("Ziad Rahbani", other)],
        ),
    ]
    cases = [
        ({"artist": "Suede", "title": "Head Music (20th Anniversary Edition)"}, "", "Head Music"),
        ({"artist": "A and B", "title": "Plenitude"}, "", "Plénitude!"),
        (
            {"artist": "Translation", "artistKey": "mb:" + mbid, "title": "Head Music"},
            "",
            "Head Music",
        ),
        (
            {"artist": "Composer", "title": "Film (Bande originale du film)"},
            "",
            "Film: Original Motion Picture Score",
        ),
        (
            {"artist": "Elias Rahbani", "artistKey": "mb:" + mbid, "title": "Belly Dance Fever"},
            "Elias.Rahbani.Ziad.Rahbani.Belly.Dance.Fever.1979.FLAC",
            "Belly Dance Fever",
        ),
        (
            {"artist": "Elias Rahbani", "artistKey": "mb:" + mbid, "title": "Belly Dance Fever"},
            "",
            None,
        ),
        ({"artist": "Suede", "title": "Head Music (Live at Wembley)"}, "", None),
        ({"artist": "Suede", "title": "Head Music (Part II)"}, "", None),
    ]
    wanted = {k for m, title, _ in cases for _, k in search_keys(m, title)}
    hits = group_candidates(wanted, records)
    for m, title, expected in cases:
        _, found = candidate_evidence(m, hits, title)
        assert set(found) == ({expected} if expected else set())


def test_vinyl_source_and_conflicting_live_recording():
    from torrentlinker.music_matching import conflicting_recording, vinyl_evidence

    for title in ("Album.Vinyl-Rip.24bit", "Album.[2xLP].FLAC"):
        assert vinyl_evidence(title)
    for title in ("Kelly.Lee.Owens.LP.8.2022.FLAC", "Album.24bit.192kHz", "Album.CD"):
        assert vinyl_evidence(title) is None
    recording = {
        "title": "Bomber (live in Le Mans, 3rd November 1979)",
        "first_release_date": "2019-07-24",
    }
    music = {"artist": "Motörhead"}
    assert conflicting_recording(
        music, recording, "Motörhead.Bomber.(1981.Reissue).1979.FLAC.Vinyl-Rip"
    )
    assert not conflicting_recording(music, recording, "Motörhead.Bomber.Live.in.Le.Mans.1979.FLAC")


def test_recheck_revokes_legacy_name_match_when_artist_id_conflicts(tmp_path):
    from torrentlinker.music_matching import music_key, record_matches

    db = tmp_path / "edition.sqlite"
    artist = {"artist": "Two artists with one name", "title": "The Album"}
    group = {"id": "record", "title": "The Album", "type": "Album"}
    key = music_key(artist)
    row = {"hash": "1", "tracker": "t", "music": artist}
    record_matches(db, [row], {key: {"record": group}}, "old", tmp_path / "old.jsonl")
    artist["artistKey"] = "mb:12345678-1000-4000-8000-123456789012"
    group["artist_ids"] = ["12345678-1000-4000-8000-123456789013"]
    counts = record_matches(db, [row], {key: {"record": group}}, "new", tmp_path / "new.jsonl")
    assert counts == {"conflicting_artist_id": 1}
    selected = [{"category": 3010, "title": "torrent", "metadata": {"music": artist}}]
    enrich_rows(db, selected)
    assert "musicbrainz_release_group" not in selected[0]["metadata"]
