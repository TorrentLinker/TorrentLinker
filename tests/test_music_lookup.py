"""The music lookup (#46): the albums of the Library on MusicBrainz and Discogs, with fakes."""

import json
import shutil
import threading
from io import BytesIO
from pathlib import Path

import mutagen
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from tests.test_media_api import login, media_app, scan
from tests.test_members_signin import member, sign_in
from torrentlinker.accounts import Permission
from torrentlinker.music_compare import Track, candidates, compare, counts, verdict
from torrentlinker.music_lookup import MusicLookup, albums_of
from torrentlinker.musicbrainz import Busy

AUDIO = Path(__file__).parent / "fixtures/audio"
LONDON = "11111111-1111-4111-8111-111111111111"
GROUP = "22222222-2222-4222-8222-222222222222"
TITLES = ["Rain on Tin", "Second Street", "Glass Harbour", "Night Ferry", "Low Tide", "Beacon"]


def edition(titles=TITLES, source="MusicBrainz", id=LONDON, **changes):
    return {
        "source": source, "id": id, "group": GROUP if source == "MusicBrainz" else "",
        "title": "Harbour Songs", "artist": "The Tides", "artist_ids": [], "country": "GB",
        "label": "Quay", "catno": "QUAY 12", "year": "1998", "format": "CD", "pictures": [],
        "tracks": [
            {"disc": 1, "number": str(n), "title": t, "seconds": 200}
            for n, t in enumerate(titles, 1)
        ],
        **changes,
    }  # fmt: skip


class Brainz:
    def __init__(self, *editions):
        self.found, self.calls, self.down = list(editions), [], False

    def _call(self, *call):
        self.calls.append(call)
        if self.down:
            raise Busy("MusicBrainz is busy.")

    def release(self, mbid):
        self._call("release", mbid)
        return next((e for e in self.found if e["id"] == mbid), None)

    def groups(self, album, artist=""):
        self._call("groups", album, artist)
        return [{"id": GROUP}] if self.found else []

    def words(self, text, limit=3):
        self._call("words", text)
        return [{"id": GROUP}] if self.found else []

    def editions(self, group):
        self._call("editions", group["id"])
        return self.found


class Records:
    token = "secret-token-1234"

    def __init__(self, *editions):
        self.found, self.calls = {e["id"]: e for e in editions}, []

    def check(self):
        pass

    def release(self, number):
        self.calls.append(("release", number))
        return self.found.get(number)

    def search(self, limit=4, **fields):
        self.calls.append(("search", fields))
        return list(self.found)[:limit]


def no_picture(url):
    raise OSError("No picture in tests.")


def write_album(root, name="Harbour Songs", titles=TITLES, numbers=None, mbid="", **tags):
    folder = root / name
    folder.mkdir(parents=True)
    for number, title in zip(numbers or range(1, len(titles) + 1), titles, strict=True):
        file = folder / f"{number:02d} - {title}.flac"
        shutil.copy(AUDIO / "track16.flac", file)
        audio = mutagen.File(file, easy=True)
        audio.update({"artist": "The Tides", "album": "Harbour Songs", "title": title})
        audio.update({"tracknumber": str(number), **tags})
        if mbid:
            audio["musicbrainz_albumid"] = mbid
        audio.save()
    return folder


@pytest.fixture
def library(tmp_path):
    """The app with a signed-in Owner, its lookup, and a function that rescans."""
    app, root = media_app(tmp_path)
    (root / "track.flac").unlink()
    lookup = app.state.music
    lookup.fetch = no_picture
    with TestClient(app) as browser:
        login(browser)
        yield app, browser, root, lookup


def run(lookup, brainz, records=None):
    """Look up everything that waits, then say what each album became."""
    lookup.musicbrainz, lookup._musicbrainz = lambda: brainz, None
    lookup.discogs, lookup._discogs = lambda token: records, None
    lookup.save_config(on=True)
    while lookup.pending():
        if lookup.step():
            break
    return {a.title or a.folder: lookup._saved().get(a.id) for a in lookup.albums().values()}


def albums_page(browser, **params):
    query = {"client_id": "default", "kind": "music", "view": "albums", **params}
    return browser.get("/api/media", params=query).json()


def tracks(*titles):
    return [Track(f"i{n}", t, n) for n, t in enumerate(titles, 1)]


# -- Comparing -----------------------------------------------------------------------------------


def test_a_remix_never_takes_the_file_of_the_title_it_resembles():
    rows = compare(tracks("Beacon"), edition(["Beacon (Remix)", "Beacon"])["tracks"])
    assert [r["state"] for r in rows] == ["missing", "same"]


def test_a_guest_named_on_one_side_only_does_not_hide_a_title():
    rows = compare(tracks("Beacon Feat Ana Costa"), edition(["Beacon"])["tracks"])
    assert [r["state"] for r in rows] == ["near"]


def test_vinyl_sides_numbers_and_accents_do_not_hide_a_title():
    rows = compare(tracks("a1_-_rain_on_tin", "02. Sécond Street"), edition(TITLES[:2])["tracks"])
    assert [r["state"] for r in rows] == ["same", "same"]


def test_titles_in_other_scripts_are_compared():
    rows = compare(tracks("Город", "Море"), edition(["Море", "Город"])["tracks"])
    assert [r["mine"] for r in rows] == ["Море", "Город"]


def test_untitled_files_match_by_position_only_and_are_never_accepted():
    mine = tracks("Track 01", "Track 02")
    found = candidates(mine, [edition(["Pier", "Mole"])])
    assert counts(found[0]["rows"]) == {"total": 2, "matched": 2, "missing": 0, "extra": 0}
    assert verdict(mine, "The Tides", "Harbour Songs", found) == ("unsure", "untitled")


def test_pressings_of_one_album_are_one_line_and_untitled_records_stay_apart():
    same = [edition(id="a"), edition(id="b", country="FR")]
    assert [c["pressings"] for c in candidates(tracks(*TITLES), same)] == [2]
    blank = [edition(["", ""], id="a", source="Discogs"), edition(["", ""], id="b")]
    assert len(candidates(tracks("", ""), blank)) == 2


def test_the_edition_closest_to_the_files_wins_over_a_longer_reissue():
    reissue = edition([*TITLES, "Demo", "Outtake"], id="reissue", year="1990")
    found = candidates(tracks(*TITLES), [reissue, edition()])
    assert (found[0]["id"], found[0]["missing"]) == (LONDON, 0)


def test_a_catalogue_number_in_the_folder_designates_the_record():
    found = candidates(
        tracks(*TITLES), [edition(id="a"), edition(TITLES[:4], id="b", catno="NTW 23-20")],
        "[ntw 23-20] The Tides",
    )  # fmt: skip
    assert found[0]["id"] == "b" and found[0]["in_folder"]


@pytest.mark.parametrize(
    ("artist", "album", "titles", "why"),
    [
        ("Someone Else", "Harbour Songs", TITLES[:2], "artist"),
        ("The Tides", "", TITLES, "name"),
        ("The Tides", "Harbour Songs", ["Rain of Tins", "2nd Street", "Glas Harbor"], "titles"),
        ("The Tides", "Harbour Songs", [*TITLES, "Another Song"], "numbers"),
    ],
)
def test_an_unclear_album_waits_and_says_why(artist, album, titles, why):
    size = min(len(titles), len(TITLES))
    found = candidates(tracks(*titles), [edition(TITLES[:size])])
    assert verdict(tracks(*titles), artist, album, found) == ("unsure", why)


def test_another_album_is_not_even_proposed():
    mine = tracks("One", "Two", "Three")
    assert verdict(mine, "Nobody", "Numbers", candidates(mine, [edition()])) == ("unknown", "")


def test_names_that_only_count_are_untitled():
    names = [file(f"/m/Live/JMPZ - album - 0{n}.mp3", "Live", track=0) for n in (1, 2, 3)]
    (album,) = albums_of(names, ["/m"]).values()
    assert [(t.number, t.untitled) for t in album.tracks()] == [(1, True), (2, True), (3, True)]
    rows = compare(album.tracks(), edition(TITLES[:3])["tracks"])
    assert [r["state"] for r in rows] == ["number"] * 3


# -- Finding the albums --------------------------------------------------------------------------


def file(path, album="", seconds=200, **more):
    return {
        "id": path, "path": path, "folder": "/m", "album": album, "artist": "A", "year": "",
        "title": Path(path).stem, "track": 1, "seconds": seconds, "size": 1, "modified": 1,
        "card": path, **more,
    }  # fmt: skip


def test_the_folders_of_the_discs_make_one_album():
    apart = [file(f"/m/Box/CD{d}/{n}.mp3", "Box") for d in (1, 2) for n in (1, 2)]
    named = [file(f"/m/Live (CD {d})/{n}.mp3", f"Live (CD {d})") for d in (1, 2) for n in (1, 2)]
    found = list(albums_of([*apart, *named], ["/m"]).values())
    assert [(a.title, len(a.files)) for a in found] == [("Box", 4), ("Live", 4)]
    assert {f["disc"] for a in found for f in a.files} == {1, 2}


def test_loose_files_and_samples_are_not_albums():
    downloads = [file(f"/m/New/{n}.mp3", f"Album {n // 2}") for n in range(12)]
    samples = [file(f"/m/Kicks/{n}.wav", seconds=1) for n in range(20)]
    assert albums_of([*downloads, *samples, file("/m/One/1.mp3", "One")], ["/m"]) == {}


# -- Looking up ----------------------------------------------------------------------------------


def test_off_sends_nothing_and_changes_nothing(library):
    app, browser, root, lookup = library
    write_album(root)
    scan(browser)
    brainz = Brainz(edition())
    lookup.musicbrainz = lambda: brainz
    assert lookup.step() > 0
    assert brainz.calls == []
    row = albums_page(browser)["rows"][0]
    assert "track_total" not in row
    assert browser.get("/api/music/lookup").json()["on"] is False
    assert browser.get(f"/api/music/albums/{row['id']}").json() == {}


def test_files_with_a_musicbrainz_id_need_no_name_search(library):
    app, browser, root, lookup = library
    write_album(root, mbid=LONDON)
    scan(browser)
    brainz = Brainz(edition())
    assert run(lookup, brainz)["Harbour Songs"]["state"] == "found"
    assert brainz.calls == [("release", LONDON)]


def test_missing_tracks_show_on_the_card_and_in_their_place(library):
    app, browser, root, lookup = library
    write_album(root, titles=[t for t in TITLES if t != "Night Ferry"], numbers=[1, 2, 3, 5, 6])
    write_album(root / "Other", "Full", album="Full")
    scan(browser)
    run(lookup, Brainz(edition(), edition(id=GROUP, title="Full")))
    page = albums_page(browser)
    assert (page["total"], page["incomplete"]) == (2, 1)
    only = albums_page(browser, incomplete=True)
    assert [(r["album"], r["track_matched"], r["track_total"]) for r in only["rows"]] == [
        ("Harbour Songs", 5, 6)
    ]
    found = browser.get(f"/api/music/albums/{only['rows'][0]['id']}").json()
    assert found["missing"] == 1
    assert [t["title"] for t in found["tracks"] if not t["media_id"]] == ["Night Ferry"]
    assert found["tracks"][3]["number"] == "4"


def test_each_disc_card_counts_its_own_tracks(library):
    app, browser, root, lookup = library
    write_album(root / "Box", "CD1", TITLES[:3], discnumber="1")
    write_album(root / "Box", "CD2", TITLES[3:5], discnumber="2")
    scan(browser)
    both = edition()
    for n, track in enumerate(both["tracks"]):
        track.update(disc=1 if n < 3 else 2, number=str(n % 3 + 1))
    run(lookup, Brainz(both))
    rows = {r["track_count"]: r for r in albums_page(browser)["rows"]}
    assert "track_total" not in rows[3]
    assert (rows[2]["track_matched"], rows[2]["track_total"]) == (2, 3)


def test_an_unchanged_library_is_not_looked_up_again_even_after_a_restart(library):
    app, browser, root, lookup = library
    write_album(root)
    scan(browser)
    brainz = Brainz(edition())
    run(lookup, brainz)
    asked = len(brainz.calls)
    scan(browser)
    again = MusicLookup(app.state.music.media)
    run(again, brainz)
    assert len(brainz.calls) == asked
    assert again.status()["found"] == 1


def test_a_new_file_of_a_known_album_costs_no_request(library):
    app, browser, root, lookup = library
    folder = write_album(root, titles=TITLES[:5])
    scan(browser)
    brainz = Brainz(edition())
    run(lookup, brainz)
    asked = len(brainz.calls)
    late = folder / "06 - Beacon.flac"
    shutil.copy(folder / "05 - Low Tide.flac", late)
    audio = mutagen.File(late, easy=True)
    audio.update({"title": "Beacon", "tracknumber": "6"})
    audio.save()
    scan(browser)
    assert run(lookup, brainz)["Harbour Songs"]["body"]["missing"] == 0
    assert len(brainz.calls) == asked


def test_a_busy_musicbrainz_is_tried_again_and_never_means_unknown(library):
    app, browser, root, lookup = library
    write_album(root)
    scan(browser)
    brainz = Brainz(edition())
    brainz.down = True
    assert run(lookup, brainz)["Harbour Songs"] is None
    assert (lookup.step(), lookup.step()) == (120.0, 240.0)  # each wait longer than the last
    status = lookup.status()
    assert (status["busy"], status["done"], status["unknown"]) == ("MusicBrainz", 0, 0)
    brainz.down = False
    assert run(lookup, brainz)["Harbour Songs"]["state"] == "found"
    assert lookup.status()["busy"] == ""


def test_skipped_folders_are_left_out(library):
    app, browser, root, lookup = library
    write_album(root / "Samples")
    write_album(root / "Kept")
    scan(browser)
    brainz = Brainz(edition())
    run(lookup, brainz)
    assert lookup.status()["total"] == 1
    lookup.save_config(ignored=["kept", "Samples"])
    assert lookup.status()["total"] == 0


def test_the_cover_fills_only_files_without_one(library):
    app, browser, root, lookup = library
    write_album(root)
    scan(browser)
    out = BytesIO()
    Image.new("RGB", (40, 40), "navy").save(out, "PNG")
    asked = []
    lookup.fetch = lambda url: asked.append(url) or out.getvalue()
    run(lookup, Brainz(edition()))
    assert asked == [f"https://coverartarchive.org/release/{LONDON}/front-500"]
    item = albums_page(browser)["rows"][0]
    assert browser.get(f"/api/media/items/{item['id']}/artwork").status_code == 200
    scan(browser)  # and a rescan keeps it
    assert browser.get(f"/api/media/items/{item['id']}/artwork").status_code == 200


# -- Discogs -------------------------------------------------------------------------------------


def test_discogs_is_asked_only_with_a_token_and_only_its_number_is_kept(library):
    app, browser, root, lookup = library
    write_album(root, "[QUAY 12] The Tides", titles=TITLES[:5], numbers=[1, 2, 3, 4, 6])
    scan(browser)
    records = Records(edition([*TITLES[:4], "Hidden", "Low Tide"], "Discogs", "858198"))
    assert run(lookup, Brainz(), records)["Harbour Songs"]["state"] == "unknown"
    assert records.calls == []
    saved = browser.post("/api/music/lookup", json={"discogs_token": Records.token})
    assert saved.json()["discogs_token"] == "…1234"
    entry = run(lookup, Brainz(), records)["Harbour Songs"]
    assert entry["state"] == "found"
    assert entry["body"]["match"] == {"source": "Discogs", "id": "858198"}
    assert (entry["body"]["matched"], entry["body"]["total"]) == (5, 6)
    row = albums_page(browser)["rows"][0]
    shown = browser.get(f"/api/music/albums/{row['id']}").json()
    assert (shown["source"], shown["record"], shown["missing"]) == ("Discogs", "858198", 1)


def test_the_number_an_image_is_named_after_comes_before_any_search(library):
    app, browser, root, lookup = library
    folder = write_album(root, titles=["Untitled 1", "Untitled 2"])
    Image.effect_noise((300, 300), 90).convert("RGB").save(folder / "133346-1082770371.jpg")
    scan(browser)
    records, brainz = Records(edition(["", ""], "Discogs", "133346")), Brainz()
    lookup.discogs = lambda token: records
    lookup.save_token(Records.token)
    assert run(lookup, brainz, records)["Harbour Songs"]["state"] == "found"
    assert (brainz.calls, records.calls) == ([], [("release", "133346")])


def test_a_numbered_folder_without_a_gap_is_not_called_incomplete_from_discogs():
    mine, longer = tracks(*TITLES), edition([*TITLES, "Bonus"], "Discogs", "1")
    found = candidates(mine, [longer])
    assert verdict(mine, "The Tides", "Harbour Songs", found) == ("unsure", "numbers")


# -- The Owner's answers -------------------------------------------------------------------------


def unsure(library):
    app, browser, root, lookup = library
    write_album(root, titles=[*TITLES[:4], "Another Song"])
    scan(browser)
    run(lookup, Brainz(edition(), edition(TITLES[:3], id=GROUP)))
    return browser, lookup, browser.get("/api/music/lookup/check").json()["albums"]


def test_the_owner_chooses_an_album_and_the_answer_survives_a_new_file(library):
    browser, lookup, waiting = unsure(library)
    assert [(a["album"], a["why"], a["count"]) for a in waiting] == [
        ("Harbour Songs", "numbers", 5)
    ]
    found = browser.get(f"/api/music/lookup/check/{waiting[0]['id']}").json()["candidates"]
    assert "Another Song" in [r["mine"] for r in found[0]["rows"] if r["state"] == "extra"]
    body = {"id": waiting[0]["id"], "choice": LONDON, "client_id": "default"}  # as Médias sends
    assert browser.post("/api/music/lookup/choose", json=body).json()["found"] == 1
    assert browser.get("/api/music/lookup/check").json()["albums"] == []
    write_album(library[2] / "Harbour Songs", "Extras", ["Coda"])
    (library[2] / "Harbour Songs/Extras/01 - Coda.flac").rename(
        library[2] / "Harbour Songs/09 - Coda.flac"
    )
    scan(browser)
    assert run(lookup, Brainz())["Harbour Songs"]["body"]["chosen"] is True


def test_an_artist_spelled_otherwise_is_found_by_the_title(library):
    _app, browser, root, lookup = library

    class ByTitle(Brainz):
        def groups(self, album, artist=""):
            return [] if artist else super().groups(album)

        def words(self, text, limit=3):
            return []

    write_album(root, artist="30 Tides")
    scan(browser)
    run(lookup, ByTitle(edition(artist="Thirty Tides")))
    assert lookup.status()["found"] == 1  # six titles agree


def test_none_of_these_is_kept_and_not_found_by_a_search_later(library):
    browser, lookup, waiting = unsure(library)
    body = {"id": waiting[0]["id"], "choice": None}
    assert browser.post("/api/music/lookup/choose", json=body).json()["unknown"] == 1
    lookup.discogs = lambda token: Records()
    lookup.save_token(Records.token)
    assert lookup.status()["unknown"] == 1  # a new token does not undo the Owner's answer


def test_another_edition_can_be_searched_and_a_recognised_album_sent_back(library):
    browser, lookup, waiting = unsure(library)
    found = browser.post(
        "/api/music/lookup/search", json={"id": waiting[0]["id"], "query": "tides harbour"}
    ).json()["candidates"]
    assert {c["id"] for c in found} == {LONDON, GROUP}
    body = {"id": waiting[0]["id"], "choice": GROUP}
    assert browser.post("/api/music/lookup/choose", json=body).is_success
    row = albums_page(browser)["rows"][0]
    assert browser.post("/api/music/lookup/reopen", json={"id": row["id"]}).is_success
    assert browser.get("/api/music/lookup/check").json()["albums"][0]["why"] == "reopened"


def test_pictures_are_served_by_the_app_and_only_those_it_named(library):
    browser, lookup, waiting = unsure(library)
    out = BytesIO()
    Image.new("RGB", (900, 900), "navy").save(out, "PNG")
    lookup.fetch = lambda url: out.getvalue()
    address = f"/api/music/lookup/check/{waiting[0]['id']}"
    picture = browser.get(address).json()["candidates"][0]["images"][0]
    answer = browser.get("/" + picture)
    assert answer.headers["content-type"] == "image/jpeg"
    assert Image.open(BytesIO(answer.content)).size == (600, 600)
    assert browser.get("/api/music/lookup/picture/0123456789abcdef").status_code == 404


def test_an_overloaded_service_is_said_to_the_owner_not_an_error_page(library):
    browser, lookup, waiting = unsure(library)
    down = Brainz()
    down.down = True
    lookup._musicbrainz = down
    body = {"id": waiting[0]["id"], "query": "tides"}
    answer = browser.post("/api/music/lookup/search", json=body)
    assert answer.status_code == 503 and "MusicBrainz is busy" in answer.json()["detail"]


# -- Around it -----------------------------------------------------------------------------------


def test_a_follow_knows_the_albums_the_lookup_recognised(library):
    app, browser, root, lookup = library
    write_album(root)
    scan(browser)
    run(lookup, Brainz(edition()))
    assert lookup.groups() == {GROUP}
    lookup.save_config(on=False)
    assert lookup.groups() == set()


def test_a_member_sees_missing_tracks_but_not_the_lookup(tmp_path):
    app, root = media_app(tmp_path, members_enabled=True)
    write_album(root, titles=TITLES[:2], numbers=[1, 2], mbid=LONDON)
    app.state.agent_service.media.scan("default", threading.Event(), lambda _p: None)
    member(app, "lea", Permission.MUSIC)
    member(app, "tom", Permission.FILMS)
    app.state.music.fetch = no_picture
    run(app.state.music, Brainz(edition()))
    with TestClient(app) as browser:
        browser.headers["X-TorrentLinker"] = "1"
        login(browser)
        (row,) = [r for r in albums_page(browser)["rows"] if r.get("track_total")]
        sign_in(browser, "lea")
        assert browser.get(f"/api/music/albums/{row['id']}").json()["missing"] == 4
        assert browser.get("/api/music/lookup").status_code == 403
        assert browser.get("/api/music/lookup/check").status_code == 403
        body = {"id": row["id"]}
        assert browser.post("/api/music/lookup/reopen", json=body).status_code == 403
        sign_in(browser, "tom")
        assert browser.get(f"/api/music/albums/{row['id']}").status_code in (403, 404)


def test_the_settings_never_give_the_token_back(library):
    app, browser, root, lookup = library
    lookup.discogs = lambda token: Records()
    browser.post("/api/music/lookup", json={"on": True, "discogs_token": Records.token})
    assert Records.token not in json.dumps(browser.get("/api/music/lookup").json())


def test_the_shared_lookup_is_the_one_music_follows_read(library):
    app, browser, root, lookup = library
    assert app.state.agent_service.feed_control.follows.music.lookup is lookup
