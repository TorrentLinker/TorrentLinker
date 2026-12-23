"""Médias › Musique: the library read at once, plays, favourites and automatic playlists."""

import json

import pytest
from fastapi.testclient import TestClient

from tests.test_members_signin import member, sign_in
from tests.test_web_jobs import login
from torrentlinker.accounts import OWNER_ACTOR, Permission
from torrentlinker.domain import ContentKind
from torrentlinker.library import LibraryFolder
from torrentlinker.music_shelf import checked_rules, quality_of
from torrentlinker.web.app import create_app

CLIENT = "default"


def track(media, root, item, path, title, artist, album, *, n=1, year="", genre="", seconds=200,
          size=5_000_000, added=1.0, codec="MP3"):  # fmt: skip
    body = {
        "kind": "music", "title": title, "artist": artist, "album": album, "track": n,
        "album_id": f"{artist}|{album}" if artist and album else "", "year": year,
        "genre": genre, "duration": seconds, "codec": codec, "series": "",
    }  # fmt: skip
    with media.lock, media.db:
        media.db.execute(
            "INSERT INTO media_items (id, client, path, folder, size, modified, added, body)"
            " VALUES (?,?,?,?,?,1,?,?)",
            (item, CLIENT, str(root / path), str(root), size, added, json.dumps(body)),
        )


@pytest.fixture
def server(tmp_path):
    root = tmp_path / "Musique"
    root.mkdir()
    app = create_app(
        tmp_path / "data",
        members_enabled=True,
        password="test-password-long",
        monitor_verifications=False,
    )
    agent = app.state.agent_service
    settings = agent.setup.settings
    settings.library_folders = [LibraryFolder(root, ContentKind.MUSIC)]
    media = agent.media
    media._setups.clear()
    hebron = {"year": "2003", "genre": "Reggae", "added": 5.0}
    track(
        media,
        root,
        "h1",
        "Hebron/CD1/01.mp3",
        "Silver Tongue",
        "Groundation",
        "Hebron Gate",
        **hebron,
    )
    track(
        media,
        root,
        "h2",
        "Hebron/CD2/01.mp3",
        "Freedom",
        "Groundation",
        "Hebron Gate",
        **hebron,
    )
    alive = {"year": "2007", "genre": "Electronic", "codec": "FLAC", "added": 9.0}
    track(media, root, "a1", "Alive/01.flac", "Robot Rock", "Daft Punk", "Alive 2007", **alive)
    for n, who in enumerate(("Toots", "The Skatalites", "Desmond Dekker"), 1):
        track(media, root, f"v{n}", f"Ska/{n}.mp3", f"Titre {n}", who, "100 % Ska", n=n,
              year="1998", genre="Reggae", added=2.0)  # fmt: skip
    track(media, root, "x1", "Divers/seul.mp3", "Seul", "Fabe", "")
    with TestClient(app) as browser:
        browser.headers["X-TorrentLinker"] = "1"
        yield app, browser, media


@pytest.mark.parametrize(
    ("facts", "expected"),
    [
        (("FLAC", ".flac", 30_000_000, 200), "FLAC"),
        (("MP3", ".mp3", 8_050_000, 200), "MP3 320"),
        (("", ".ogg", 3_100_000, 200), "OGG 128"),
        (("MP3", ".mp3", 0, 200), "MP3"),
    ],
)
def test_the_quality_shown_comes_from_the_file(facts, expected):
    assert quality_of(*facts) == expected


def test_the_library_is_read_once_as_albums(server):
    _, browser, media = server
    login(browser)
    page = browser.get("/api/media/music").json()
    albums = {a["album"]: a for a in page["albums"]}
    assert list(albums) == ["Alive 2007", "Hebron Gate", "100 % Ska", "Divers"]  # newest first
    # Two disc folders are one album, in the order of the discs.
    assert [t[0] for t in albums["Hebron Gate"]["tracks"]] == ["h1", "h2"]
    # A compilation is one album too, and each track says who plays it.
    ska = albums["100 % Ska"]
    assert ska["several"] and ska["artist"] == ""
    assert [t[4] for t in ska["tracks"]] == ["Toots", "The Skatalites", "Desmond Dekker"]
    assert albums["Divers"]["loose"] and albums["Alive 2007"]["quality"] == "FLAC"

    same = browser.get("/api/media/music", params={"revision": page["revision"]}).json()
    assert "albums" not in same and same["revision"] == page["revision"]
    media.album_totals = lambda: {"Groundation|Hebron Gate": (2, 12)}
    changed = browser.get("/api/media/music", params={"revision": page["revision"]}).json()
    hebron = next(a for a in changed["albums"] if a["album"] == "Hebron Gate")
    assert (hebron["matched"], hebron["total"]) == (2, 12)


def report(media, session, item, position, *, index=0, duration=200, queue=("h1", "h2")):
    media.session(
        session["id"],
        session["token"],
        report={
            "current_id": item, "queue": list(queue), "index": index, "position": position,
            "duration": duration, "paused": False, "shuffle": False, "repeat": "off",
        },
    )  # fmt: skip


def plays(browser):
    return {k: v[0] for k, v in browser.get("/api/media/music").json()["plays"].items()}


def test_a_play_counts_once_at_half_the_track(server):
    _, browser, media = server
    login(browser)
    session = media.open_session(CLIENT)
    report(media, session, "h1", 10)
    report(media, session, "h1", 90)
    assert plays(browser) == {}
    for position in (101, 150, 199):
        report(media, session, "h1", position)
    assert plays(browser) == {"h1": 1}
    report(media, session, "h1", 0)  # repeated: started again
    report(media, session, "h1", 120)
    assert plays(browser) == {"h1": 2}
    report(media, session, "h2", 199, index=1)
    report(media, session, "h2", 250, index=1, duration=3000)
    assert plays(browser) == {"h1": 2, "h2": 1}


def test_a_long_piece_counts_after_four_minutes(server):
    _, browser, media = server
    login(browser)
    session = media.open_session(CLIENT)
    report(media, session, "a1", 200, duration=3000, queue=("a1",))
    assert plays(browser) == {}
    report(media, session, "a1", 241, duration=3000, queue=("a1",))
    assert plays(browser) == {"a1": 1}


def test_plays_and_favourites_are_each_ones_own_and_follow_a_renamed_file(server):
    app, browser, media = server
    login(browser)
    assert (
        browser.post(
            "/api/media/music/favourites", json={"kind": "track", "id": "h1", "on": True}
        ).status_code
        == 200
    )
    browser.post("/api/media/music/favourites", json={"kind": "album", "id": "x", "on": True})
    assert browser.get("/api/media/music").json()["favourites"] == {
        "tracks": ["h1"],
        "albums": ["x"],
    }
    lea = member(app, "lea", Permission.MUSIC)
    sign_in(browser, "lea")
    assert browser.get("/api/media/music").json()["favourites"] == {"tracks": [], "albums": []}
    browser.post("/api/media/music/favourites", json={"kind": "track", "id": "a1", "on": True})
    with media.lock, media.db:
        media.db.execute("UPDATE media_items SET id='a9' WHERE id='a1'")
        media._carry(CLIENT, "a1", "a9")
    assert browser.get("/api/media/music").json()["favourites"]["tracks"] == ["a9"]
    media.forget_account(lea)
    assert media.db.execute("SELECT count(*) FROM media_favourites").fetchone()[0] == 2
    login(browser)
    off = {"kind": "track", "id": "h1", "on": False}
    browser.post("/api/media/music/favourites", json=off)
    assert browser.get("/api/media/music").json()["favourites"]["tracks"] == []


def test_a_member_sees_music_only_with_its_permission(server):
    app, browser, _ = server
    member(app, "tom", Permission.FILMS)
    sign_in(browser, "tom")
    assert browser.get("/api/media/music").status_code == 403


def test_a_playlist_keeps_its_description_and_order(server):
    _, browser, _ = server
    login(browser)
    made = browser.post(
        "/api/media/playlists",
        json={"name": "Route", "media_ids": ["h2", "a1"], "description": "Pour la voiture"},
    ).json()
    # The player's own panel saves a playlist without these fields: they stay.
    browser.post(
        "/api/media/playlists",
        json={"id": made["id"], "name": "Route", "media_ids": ["a1", "h2"], "sort": "title"},
    )
    browser.post(
        "/api/media/playlists", json={"id": made["id"], "name": "Voiture", "media_ids": ["a1"]}
    )
    (row,) = browser.get("/api/media/playlists").json()
    assert (row["name"], row["description"], row["sort"]) == ("Voiture", "Pour la voiture", "title")
    assert row["media_ids"] == ["a1"] and row["rules"] is None and row["updated"] > 0
    wrong = {"id": made["id"], "name": "V", "media_ids": [], "sort": "hasard"}
    assert browser.post("/api/media/playlists", json=wrong).status_code == 400


def test_an_automatic_playlist_fills_itself(server):
    _, browser, media = server
    login(browser)

    def match(*rules, **values):
        body = {"rules": {"rules": [{"field": r[0], "value": r[1]} for r in rules], **values}}
        answer = browser.post("/api/media/playlists/match", json=body)
        assert answer.status_code == 200, answer.text
        return answer.json()["media_ids"]

    assert match(("genre", "reggae")) == ["v1", "v2", "v3", "h1", "h2"]
    assert match(("genre", "Reggae"), ("after", "2000")) == ["h1", "h2"]
    assert match(("artist", "daft"), ("artist", "ground"), match="any") == ["a1", "h1", "h2"]
    assert match(("artist", "toots")) == ["v1"]  # one track of a compilation
    assert match(("before", "2000")) == ["v1", "v2", "v3"]  # without a year is not "before"
    assert match(("genre", "Reggae"), limit=2) == ["v1", "v2"]
    rules = {"rules": [{"field": "heart", "value": ""}]}
    made = browser.post(
        "/api/media/playlists", json={"name": "Coups de cœur", "media_ids": [], "rules": rules}
    )
    assert made.status_code == 200, made.text
    assert browser.get("/api/media/playlists").json()[0]["media_ids"] == []
    browser.post("/api/media/music/favourites", json={"kind": "track", "id": "a1", "on": True})
    (row,) = browser.get("/api/media/playlists").json()
    assert row["media_ids"] == ["a1"] and row["rules"]["rules"][0]["field"] == "heart"
    # The assistant and the desktop read the same answer.
    assert media.playlists(CLIENT)[0]["media_ids"] == ["a1"]


@pytest.mark.parametrize(
    "rules",
    [
        {},
        {"rules": []},
        {"rules": [{"field": "path", "value": "x"}]},
        {"rules": [{"field": "after", "value": "hier"}]},
        {"rules": [{"field": "artist", "value": " "}]},
        {"rules": [{"field": "heart"}], "limit": 5000},
    ],
)
def test_wrong_rules_are_refused(rules):
    with pytest.raises(ValueError):
        checked_rules(rules)


def test_an_older_database_gains_the_playlist_columns(server):
    _, _, media = server
    columns = {r[1] for r in media.db.execute("PRAGMA table_info(media_playlists)")}
    assert {"description", "rules", "sort", "updated"} <= columns
    assert media.shelf.albums(CLIENT, OWNER_ACTOR) is media.shelf.albums(CLIENT, OWNER_ACTOR)


def test_a_playlist_file_goes_out_and_comes_back(server, tmp_path):
    _, _, media = server
    ids = ["v2", "h2", "a1"]
    text = media.shelf.export(CLIENT, OWNER_ACTOR, [*ids, "gone"])
    assert text.splitlines()[:3] == [
        "#EXTM3U",
        "#EXTINF:200,The Skatalites - Titre 2",
        "Ska/2.mp3",
    ]
    assert str(tmp_path) not in text
    assert media.shelf.imported(CLIENT, OWNER_ACTOR, text) == {"media_ids": ids, "missing": []}


def test_another_players_playlist_is_read_by_path_then_by_name(server):
    _, _, media = server
    text = "\ufeff" + "\r\n".join([
        "#EXTM3U",
        "D:\\Musique\\Hebron\\CD2\\01.mp3",  # the disc's folder tells the two 01.mp3 apart
        "/ailleurs/01.mp3",  # any of three
        "#EXTINF:200,daft punk - Robot Rock",
        "/ailleurs/robot.flac",
        "file:///mnt/Divers/seul.mp3",
        "#EXTINF:100,Inconnu - Rien",
        "x/rien.mp3",
    ])  # fmt: skip
    found = media.shelf.imported(CLIENT, OWNER_ACTOR, text)
    assert found == {"media_ids": ["h2", "a1", "x1"], "missing": ["01.mp3", "Inconnu - Rien"]}


def test_a_track_that_is_gone_does_not_lock_its_playlist(server):
    _, browser, media = server
    login(browser)
    new = {"name": "Route", "media_ids": ["h1", "a1", "v1"]}
    saved = browser.post("/api/media/playlists", json=new).json()
    with media.lock, media.db:
        media.db.execute("DELETE FROM media_items WHERE id='a1'")
    changed = {"id": saved["id"], "name": "Route", "media_ids": ["v1", "a1", "h1"]}
    answer = browser.post("/api/media/playlists", json=changed)
    assert answer.status_code == 200 and answer.json()["media_ids"] == ["v1", "h1"]
    changed["media_ids"] = ["v1", "never-there"]
    assert browser.post("/api/media/playlists", json=changed).status_code >= 400
