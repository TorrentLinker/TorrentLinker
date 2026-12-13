"""Audiobooks in Médias (#271): an m4b, or the chapters of a book, are an audiobook, never music;
they play from the audio player and Médias resumes them where they stopped. Real tiny audio
fixtures, generated tags, no tracker and no Torrent Client."""

from __future__ import annotations

import shutil
from pathlib import Path

from fastapi.testclient import TestClient

from tests.test_media_api import login, scan
from torrentlinker.config import Settings
from torrentlinker.domain import ContentKind, LibraryFolder
from torrentlinker.web.app import create_app

FIXTURES = Path(__file__).parent / "fixtures/audio"


def tagged(source: str, target: Path, **tags: str) -> Path:
    """A copy of a fixture with these easy tags (artist, album, title, genre, tracknumber)."""
    import mutagen

    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy(FIXTURES / source, target)
    audio = mutagen.File(target, easy=True)
    if audio.tags is None:
        audio.add_tags()
    for key, value in tags.items():
        audio[key] = value
    audio.save()
    return target


def library(tmp_path: Path, kind: ContentKind = ContentKind.OTHER):
    root = tmp_path / "library"
    root.mkdir()
    config = tmp_path / "config"
    config.mkdir()
    settings = Settings()
    settings.library_folders = [LibraryFolder(root, kind=kind)]
    settings.save(config / "settings.json")
    app = create_app(
        config, password="test-password-long", roots=(root,), monitor_verifications=False
    )
    return app, root


def rows(browser, **query):
    answer = browser.get("/api/media", params={"client_id": "default", **query})
    assert answer.status_code == 200, answer.text
    return answer.json()["rows"]


BOOK = dict(artist="Antoine de Saint-Exupéry", album="Le Petit Prince", genre="Audiobook")


def test_an_m4b_is_recognised_as_an_audiobook_with_its_author_and_book(tmp_path):
    app, root = library(tmp_path)
    tagged("aac96.m4a", root / "Le Petit Prince.m4b", title="Le Petit Prince", **BOOK)
    with TestClient(app) as browser:
        login(browser)
        scan(browser)
        [item] = rows(browser, kind="audiobook")
        assert item["kind"] == "audiobook" and item["available"] is True
        assert item["author"] == "Antoine de Saint-Exupéry" and item["book"] == "Le Petit Prince"
        assert item["title"] == "Le Petit Prince" and item["duration"] > 0
        assert item["artist"] == "" and item["album"] == ""


def test_an_m4b_without_any_tag_is_still_an_audiobook(tmp_path):
    app, root = library(tmp_path)
    shutil.copy(FIXTURES / "aac96.m4a", root / "Mystery.m4b")
    with TestClient(app) as browser:
        login(browser)
        scan(browser)
        assert [r["kind"] for r in rows(browser)] == ["audiobook"]


def test_chapters_are_an_audiobook_by_their_genre_their_folder_or_their_library(tmp_path):
    app, root = library(tmp_path)
    for n in (1, 2):
        tagged("cbr128.mp3", root / "by tag" / f"{n:02}.mp3", title=f"Chapitre {n}",
               tracknumber=str(n), **BOOK)  # fmt: skip
    tagged("cbr128.mp3", root / "Livres audio" / "Hugo" / "01.mp3", title="Chapitre 1",
           artist="Hugo", album="Les Misérables", genre="Other")  # fmt: skip
    tagged("cbr128.mp3", root / "Rock" / "song.mp3", title="Song", artist="Band", album="Hits",
           genre="Rock")  # fmt: skip
    with TestClient(app) as browser:
        login(browser)
        scan(browser)
        books = rows(browser, kind="audiobook")
        assert sorted(b["title"] for b in books) == ["Chapitre 1", "Chapitre 1", "Chapitre 2"]
        by_tag = [b for b in books if b["author"] == "Antoine de Saint-Exupéry"]
        assert len({b["book_id"] for b in by_tag}) == 1 and by_tag[0]["book_id"]  # one book
        assert [r["title"] for r in rows(browser, kind="music")] == ["Song"]


def test_a_library_folder_of_the_audiobooks_kind_makes_every_audio_file_a_book(tmp_path):
    app, root = library(tmp_path, ContentKind.AUDIOBOOK)
    tagged("cbr128.mp3", root / "chapter.mp3", title="Chapitre", artist="Hugo", album="Livre")
    with TestClient(app) as browser:
        login(browser)
        scan(browser)
        assert [r["kind"] for r in rows(browser)] == ["audiobook"]


def test_audiobooks_never_appear_among_music_albums_artists_or_tracks(tmp_path):
    app, root = library(tmp_path)
    tagged("aac96.m4a", root / "Le Petit Prince.m4b", title="Le Petit Prince", **BOOK)
    tagged("cbr128.mp3", root / "song.mp3", title="Song", artist="Band", album="Hits",
           genre="Rock")  # fmt: skip
    with TestClient(app) as browser:
        login(browser)
        scan(browser)
        for view in ("albums", "artists", "tracks"):
            music = rows(browser, kind="music", view=view)
            assert [r["kind"] for r in music] == ["music"], view
            assert music[0]["artist"] == "Band"
        assert [r["kind"] for r in rows(browser, kind="video")] == []
        playlist = browser.post("/api/media/playlists", json={
            "client_id": "default", "name": "Books",
            "media_ids": [rows(browser, kind="audiobook")[0]["id"]],
        })  # fmt: skip
        assert playlist.status_code == 400  # music playlists accept tracks only


def test_an_m4b_streams_as_audio_and_supports_ranges(tmp_path):
    app, root = library(tmp_path)
    tagged("aac96.m4a", root / "Le Petit Prince.m4b", title="Le Petit Prince", **BOOK)
    with TestClient(app) as browser:
        login(browser)
        scan(browser)
        [item] = rows(browser, kind="audiobook")
        stream = browser.get(
            f"/api/media/items/{item['id']}/stream?client_id=default",
            headers={"Range": "bytes=0-3"},
        )
        assert stream.status_code == 206 and stream.headers["content-type"] == "audio/mp4"
        assert len(stream.content) == 4


def test_medias_resumes_an_audiobook_where_it_stopped(tmp_path):
    app, root = library(tmp_path)
    tagged("aac96.m4a", root / "Le Petit Prince.m4b", title="Le Petit Prince", **BOOK)
    with TestClient(app) as browser:
        login(browser)
        scan(browser)
        [item] = rows(browser, kind="audiobook")
        first = browser.post("/api/media/sessions", json={"client_id": "default"}).json()
        played = browser.post(
            "/api/media/sessions/" + first["id"],
            json={"token": first["token"], "action": "play", "media_ids": [item["id"]]},
        )
        assert played.status_code == 200, played.text
        report = {"current_id": item["id"], "queue": [item["id"]], "position": 1234.5,
                  "duration": 3600, "paused": True,
                  "command_ack": played.json()["commands"][0]["sequence"]}  # fmt: skip
        browser.post("/api/media/sessions/" + first["id"],
                     json={"token": first["token"], "report": report})  # fmt: skip
    # a restart: a new app on the same config
    with TestClient(
        create_app(
            tmp_path / "config",
            password="test-password-long",
            roots=(root,),
            monitor_verifications=False,
        )
    ) as browser:
        login(browser)
        resume = rows(browser, kind="audiobook", view="continue")
        assert [r["position"] for r in resume] == [1234.5]
        assert (
            rows(browser, kind="audiobook", view="continue", resume_shelf="true")[0]["id"]
            == (item["id"])
        )
        assert rows(browser, kind="music", view="continue") == []


def test_audiobook_resume_orders_partly_played_chapters_by_their_latest_report(tmp_path):
    app, root = library(tmp_path)
    for n in (1, 2):
        tagged("cbr128.mp3", root / f"{n}.mp3", title=f"Chapter {n}", tracknumber=str(n), **BOOK)
    with TestClient(app) as browser:
        login(browser)
        scan(browser)
        chapters = rows(browser, kind="audiobook")
        assert len(chapters) == 2 and all(r["progress_updated"] == 0 for r in chapters)
        first, second = [r["id"] for r in chapters]
        player = browser.post("/api/media/sessions", json={"client_id": "default"}).json()

        def report(identifier, position):
            response = browser.post(
                "/api/media/sessions/" + player["id"],
                json={
                    "token": player["token"],
                    "report": {
                        "current_id": identifier,
                        "queue": [identifier],
                        "position": position,
                        "duration": 900,
                        "paused": True,
                    },
                },
            )
            assert response.is_success, response.text

        def resume(**params):
            return rows(browser, kind="audiobook", view="continue", **params)

        report(first, 120)
        report(second, 45)
        recent, older = resume()
        assert [recent["id"], older["id"]] == [second, first]
        assert recent["progress_updated"] > older["progress_updated"] > 0
        # Both chapters are already in the resume shelf. Another device can change
        # the order without changing its size, even while the listing is cached.
        report(first, 125)
        [latest] = resume(resume_shelf="true", limit=1)
        assert latest["id"] == first and latest["position"] == 125
        assert latest["progress_updated"] > recent["progress_updated"]
