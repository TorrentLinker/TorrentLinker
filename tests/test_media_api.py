"""Media behavior through authenticated owner APIs and generated local fixtures."""

import json
import shutil
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from torrentlinker.config import Settings
from torrentlinker.domain import LibraryFolder
from torrentlinker.web.app import create_app


def media_app(tmp_path, *, members_enabled=False):
    root = tmp_path / "library"
    root.mkdir()
    shutil.copy(Path(__file__).parent / "fixtures/audio/track16.flac", root / "track.flac")
    config = tmp_path / "config"
    config.mkdir()
    settings = Settings()
    settings.library_folders = [LibraryFolder(root)]
    settings.save(config / "settings.json")
    return create_app(
        config,
        password="test-password-long",
        roots=(root,),
        monitor_verifications=False,
        members_enabled=members_enabled,
    ), root


def login(browser):
    browser.headers["X-TorrentLinker"] = "1"
    assert browser.post("/api/login", json={"password": "test-password-long"}).is_success


def scan(browser):
    response = browser.post("/api/media/scan", json={"client_id": "default"})
    assert response.status_code == 202, response.text
    for _ in range(200):
        result = browser.get("/api/jobs/" + response.json()["id"]).json()
        if result["status"] not in {"queued", "running"}:
            assert result["status"] == "completed", result
            return result
        time.sleep(0.01)
    raise AssertionError("Media scan did not finish")


def test_registered_audio_is_playable_without_tracker_or_torrent_client(tmp_path):
    app, root = media_app(tmp_path)
    with TestClient(app) as browser:
        login(browser)
        scan(browser)
        page = browser.get("/api/media", params={"client_id": "default", "kind": "music"})
        assert page.status_code == 200, page.text
        assert page.json()["total"] == 1
        item = page.json()["rows"][0]
        assert item["available"] is True
        assert item["size"] == (root / "track.flac").stat().st_size
        assert str(root) not in page.text
        stream = browser.get(
            f"/api/media/items/{item['id']}/stream?client_id=default",
            headers={"Range": "bytes=0-3"},
        )
        assert stream.status_code == 206, stream.text
        assert stream.content == b"fLaC"
        assert stream.headers["content-range"].startswith("bytes 0-3/")


def test_media_session_resume_and_playlists_persist_and_tokens_isolate_players(tmp_path):
    app, _ = media_app(tmp_path)
    with TestClient(app) as browser:
        login(browser)
        scan(browser)
        item = browser.get("/api/media?client_id=default").json()["rows"][0]
        first = browser.post("/api/media/sessions", json={"client_id": "default"}).json()
        second = browser.post("/api/media/sessions", json={"client_id": "default"}).json()
        response = browser.post(
            "/api/media/sessions/" + first["id"],
            json={"token": first["token"], "action": "play", "media_ids": [item["id"]]},
        )
        assert response.status_code == 200
        sequence = response.json()["commands"][0]["sequence"]
        wrong = browser.post("/api/media/sessions/" + first["id"], json={"token": second["token"]})
        assert wrong.status_code == 400
        browser.post(
            "/api/media/sessions/" + first["id"],
            json={
                "token": first["token"],
                "report": {
                    "current_id": item["id"],
                    "queue": [item["id"]],
                    "position": 12,
                    "duration": 100,
                    "paused": False,
                    "command_ack": sequence,
                },
            },
        )
        assert (
            browser.post(
                "/api/media/sessions/" + first["id"], json={"token": first["token"]}
            ).json()["commands"]
            == []
        )
        assert (
            browser.post(
                "/api/media/sessions/" + second["id"], json={"token": second["token"]}
            ).json()["state"]["current_id"]
            == ""
        )
        saved = browser.post(
            "/api/media/playlists",
            json={"client_id": "default", "name": "Evening", "media_ids": [item["id"]]},
        ).json()
    with TestClient(
        create_app(
            tmp_path / "config",
            password="test-password-long",
            roots=(tmp_path / "library",),
            monitor_verifications=False,
        )
    ) as browser:
        login(browser)
        assert (
            browser.get("/api/media?client_id=default&view=continue").json()["rows"][0]["position"]
            == 12
        )
        resume = browser.get("/api/media?client_id=default&view=continue&resume_shelf=true").json()
        assert resume["rows"][0]["position"] == 12
        assert browser.get("/api/media/playlists?client_id=default").json() == [saved]


def test_removed_folder_and_replaced_symlink_cannot_stream_saved_media(tmp_path):
    app, root = media_app(tmp_path)
    with TestClient(app) as browser:
        login(browser)
        scan(browser)
        item = browser.get("/api/media?client_id=default").json()["rows"][0]
        outside = tmp_path / "secret.flac"
        outside.write_bytes(b"private")
        (root / "track.flac").unlink()
        (root / "track.flac").symlink_to(outside)
        response = browser.get(f"/api/media/items/{item['id']}/stream?client_id=default")
        assert response.status_code == 409
        assert b"private" not in response.content
        app.state.agent_service.setup.settings.library_folders = []
        response = browser.get(f"/api/media/items/{item['id']}/stream?client_id=default")
        assert response.status_code == 409


def test_context_chat_binds_only_its_player_without_requiring_a_provider(tmp_path):
    app, _ = media_app(tmp_path)
    with TestClient(app) as browser:
        login(browser)
        first = browser.post("/api/media/sessions", json={"client_id": "default"}).json()
        second = browser.post("/api/media/sessions", json={"client_id": "default"}).json()
        chat = browser.post(
            "/api/media/sessions/" + first["id"] + "/chat", json={"token": first["token"]}
        )
        assert chat.status_code == 200, chat.text
        conversation = chat.json()["conversation_id"]
        rows = browser.get("/api/assistant/conversations").json()
        assert rows[0]["id"] == conversation
        assert rows[0]["folder"] == "Media"
        assert (
            browser.post(
                "/api/media/sessions/" + first["id"] + "/chat", json={"token": first["token"]}
            ).json()["conversation_id"]
            == conversation
        )
        assert (
            browser.post(
                "/api/media/sessions/" + second["id"] + "/chat", json={"token": first["token"]}
            ).status_code
            == 400
        )


def test_embedded_album_art_is_exposed_as_private_checked_artwork(tmp_path):
    from io import BytesIO

    from mutagen.flac import FLAC, Picture
    from PIL import Image

    app, root = media_app(tmp_path)
    picture = BytesIO()
    Image.new("RGB", (8, 8), "#cc5533").save(picture, format="PNG")
    audio = FLAC(root / "track.flac")
    cover = Picture()
    cover.type, cover.mime, cover.data = 3, "image/png", picture.getvalue()
    audio.add_picture(cover)
    audio.save()
    with TestClient(app) as browser:
        login(browser)
        scan(browser)
        item = browser.get("/api/media?client_id=default&kind=music").json()["rows"][0]
        assert item["artwork_url"]
        image = browser.get("/" + item["artwork_url"])
        assert image.status_code == 200
        # Stored as WebP: a poster is a photograph, and PNG kept it at ten times the size.
        assert image.headers["content-type"] == "image/webp"
        assert image.content.startswith(b"RIFF") and image.content[8:12] == b"WEBP"


def test_incomplete_torrent_paths_are_mapped_before_playback_check(tmp_path):
    from torrentlinker.domain import PathMapping, Torrent

    app, root = media_app(tmp_path)
    with TestClient(app) as browser:
        login(browser)
        scan(browser)
        agent = app.state.agent_service
        agent.setup.settings.path_mappings = [PathMapping(str(root), "/downloads")]
        target = agent.for_client("default")
        target.observed = [
            Torrent(
                "a" * 40,
                "track.flac",
                Path("/downloads"),
                {"track.flac": (root / "track.flac").stat().st_size},
                progress=0.5,
            )
        ]
        item = browser.get("/api/media?client_id=default").json()["rows"][0]
        assert item["available"] is False
        assert item["availability"] == "unfinished"
        assert (
            browser.get(f"/api/media/items/{item['id']}/stream?client_id=default").status_code
            == 409
        )


def test_subtitle_conversion_and_range_rejection_do_not_read_outside_library(tmp_path):
    app, root = media_app(tmp_path)
    (root / "Film.2026.mp4").write_bytes(b"generated-test-video")
    (root / "Film.2026.en.srt").write_text("1\n00:00:01,000 --> 00:00:02,000\nHello\n")
    with TestClient(app) as browser:
        login(browser)
        scan(browser)
        item = browser.get("/api/media?client_id=default&kind=video").json()["rows"][0]
        subtitle = item["subtitles"][0]
        endpoint = f"/api/media/items/{item['id']}/subtitles/{subtitle['id']}?client_id=default"
        response = browser.get(endpoint)
        assert response.status_code == 200
        assert response.text.startswith("WEBVTT")
        assert "00:00:01.000 --> 00:00:02.000" in response.text
        (root / "Film.2026.en.srt").unlink()
        (root / "Film.2026.en.srt").symlink_to("/etc/passwd")
        assert browser.get(endpoint).status_code == 404
        assert (
            browser.get(
                f"/api/media/items/{item['id']}/stream?client_id=default",
                headers={"Range": "bytes=900000-"},
            ).status_code
            == 416
        )


def test_a_refresh_says_whether_the_library_changed(tmp_path):
    app, root = media_app(tmp_path)
    with TestClient(app) as browser:
        login(browser)
        assert scan(browser)["result"]["changed"] is True
        assert scan(browser)["result"]["changed"] is False  # nothing new: no reload
        (root / "Film.2026.mp4").write_bytes(b"generated-test-video")
        assert scan(browser)["result"]["changed"] is True
        (root / "Film.2026.mp4").unlink()
        assert scan(browser)["result"]["changed"] is True


def test_refresh_picks_up_new_video_sidecars_without_changing_video(tmp_path):
    app, root = media_app(tmp_path)
    (root / "Film.2026.mp4").write_bytes(b"generated-test-video")
    with TestClient(app) as browser:
        login(browser)
        scan(browser)
        before = browser.get("/api/media?client_id=default&kind=video").json()["rows"][0]
        assert before["description"] == ""
        (root / "Film.2026.nfo").write_text(
            "<movie><title>Verified title</title><plot>A local story.</plot>"
            '<uniqueid type="tmdb">42</uniqueid></movie>'
        )
        (root / "Film.2026.en.srt").write_text("1\n00:00:01,000 --> 00:00:02,000\nHello\n")
        scan(browser)
        after = browser.get("/api/media?client_id=default&kind=video").json()["rows"][0]
        assert after["id"] == before["id"]
        assert after["title"] == "Verified title"
        assert after["description"] == "A local story."
        assert len(after["subtitles"]) == 1


def test_unavailable_mount_keeps_inventory_and_streams_require_owner_auth(tmp_path):
    app, root = media_app(tmp_path)
    with TestClient(app) as browser:
        assert browser.get("/api/media/items/missing/stream").status_code == 401
        login(browser)
        assert (
            browser.post(
                "/api/media/scan", json={"client_id": "default"}, headers={"X-TorrentLinker": "0"}
            ).status_code
            == 403
        )
        scan(browser)
        item = browser.get("/api/media?client_id=default").json()["rows"][0]
        head = browser.head(f"/api/media/items/{item['id']}/stream?client_id=default")
        assert head.status_code == 200
        assert head.content == b""
        root.rename(tmp_path / "offline-library")
        scan(browser)
        page = browser.get("/api/media?client_id=default").json()
        assert page["total"] == 1
        assert page["rows"][0]["available"] is False
        assert page["errors"]


@pytest.mark.parametrize("partial_suffix", ["", ".!qB"])
def test_explicit_sequential_preview_never_serves_download_gaps(tmp_path, partial_suffix):
    from torrentlinker.domain import Torrent

    app, root = media_app(tmp_path)
    logical_name = "Film.2026.mp4"
    source = root / (logical_name + partial_suffix)
    source.write_bytes(b"V" * 16384 + b"UNVERIFIED" * 2000)
    total = 65536

    class SequentialQbit:
        sequential = True
        pieces = [2, 0, 2, 0]

        def torrents(self, **_kwargs):
            return [self.torrent("a" * 40)]

        def torrent(self, _hash, **_kwargs):
            return Torrent("a" * 40, logical_name, root, {logical_name: total}, progress=0.4)

        def media_preview_state(self, _hash):
            return {
                "sequential": self.sequential,
                "files": [{"name": logical_name, "size": total, "piece_range": [0, 3]}],
                "piece_size": 16384,
                "piece_states": self.pieces,
            }

    client = SequentialQbit()
    # External Torrent Client adapter fixture, while every observation is through owner APIs.
    app.state.agent_service.setup._client = client
    app.state.agent_service.setup.configured = True
    with TestClient(app) as browser:
        login(browser)
        scan(browser)
        item = browser.get("/api/media?client_id=default&kind=video").json()["rows"][0]
        assert not item["available"]
        assert (
            browser.get(f"/api/media/items/{item['id']}/stream?client_id=default").status_code
            == 409
        )
        preview = browser.post(
            f"/api/media/items/{item['id']}/preview", json={"client_id": "default"}
        )
        assert preview.status_code == 200, preview.text
        data = preview.json()
        assert data["verified_bytes"] == 16384
        endpoint = f"/api/media/previews/{data['preview_id']}/stream?client_id=default"
        assert browser.get(endpoint, headers={"Range": "bytes=0-3"}).content == b"VVVV"
        assert browser.get(endpoint, headers={"Range": "bytes=16384-16390"}).status_code == 416
        assert b"UNVERIFIED" not in browser.get(endpoint).content
        player = browser.post("/api/media/sessions", json={"client_id": "default"}).json()
        browser.post(
            "/api/media/sessions/" + player["id"],
            json={
                "token": player["token"],
                "report": {
                    "queue": [item["id"]],
                    "current_id": item["id"],
                    "position": 100,
                    "duration": 100,
                    "paused": True,
                },
                "context": {"preview_id": data["preview_id"]},
            },
        )
        progress = browser.get(f"/api/media/items/{item['id']}?client_id=default").json()
        assert progress["position"] == 100
        assert progress["watched"] is False
        client.sequential = False
        assert browser.get(endpoint).status_code == 409


def test_movie_group_chooses_an_accessible_release_and_availability_filter_is_current(tmp_path):
    app, root = media_app(tmp_path)
    for name in ("A", "B"):
        (root / f"{name}.mp4").write_bytes(b"generated-test-video")
        (root / f"{name}.nfo").write_text(
            '<movie><title>One film</title><uniqueid type="tmdb">42</uniqueid></movie>'
        )
    with TestClient(app) as browser:
        login(browser)
        scan(browser)
        original = browser.get("/api/media?client_id=default&kind=video").json()["rows"][0]
        (root / original["release"]).unlink()
        grouped = browser.get("/api/media?client_id=default&kind=video").json()["rows"]
        assert len(grouped) == 1
        assert grouped[0]["available"] is True
        assert grouped[0]["id"] != original["id"]
        available = browser.get(
            "/api/media?client_id=default&kind=video&availability=available"
        ).json()
        assert all(row["available"] for row in available["rows"])
        unavailable = browser.get(
            "/api/media?client_id=default&kind=video&availability=unavailable"
        ).json()
        assert len(unavailable["rows"]) == 1
        assert unavailable["rows"][0]["available"] is False


def test_overlapping_season_editions_share_a_card_and_keep_both_files(tmp_path):
    app, root = media_app(tmp_path)
    for folder, count in (("original", 2), ("complete", 3)):
        directory = root / folder
        directory.mkdir()
        for number in range(1, count + 1):
            (directory / f"Show.S04E{number:02}.mkv").write_bytes(folder.encode())
    with TestClient(app) as browser:
        login(browser)
        scan(browser)
        series = browser.get("/api/media?client_id=default&kind=video&view=series").json()
        card = next(row for row in series["rows"] if row["series"] == "Show")
        assert card["episode_count"] == 3
        endpoint = "/api/media/items/{}?client_id=default&indexed=true"
        detail = browser.get(endpoint.format(card["id"])).json()
        assert [row["episode"] for row in detail["episodes"]] == [1, 2, 3]
        for episode, copies in zip(detail["episodes"], (2, 2, 1), strict=True):
            versions = browser.get(endpoint.format(episode["id"])).json()["releases"]
            assert len({version["id"] for version in versions}) == copies
            assert all(version["episode"] == episode["episode"] for version in versions)


def test_episode_details_have_explicit_pagination(tmp_path):
    app, root = media_app(tmp_path)
    for episode in range(1, 6):
        (root / f"Show.S01E{episode:02}.mp4").write_bytes(b"generated-test-video")
    with TestClient(app) as browser:
        login(browser)
        scan(browser)
        item = browser.get("/api/media?client_id=default&kind=video").json()["rows"][0]
        endpoint = f"/api/media/items/{item['id']}?client_id=default&limit=2"
        first = browser.get(endpoint).json()
        assert first["episodes_total"] == 5
        assert len(first["episodes"]) == 2
        assert first["episodes_next_offset"] == 2
        second = browser.get(endpoint + "&episodes_offset=2").json()
        assert second["episodes"][0]["episode"] == 3


def test_series_details_read_only_their_series_with_each_episode_watched_state(
    tmp_path, monkeypatch
):
    from torrentlinker.media import MediaLibrary

    built = []
    row = MediaLibrary.row

    def counted(self, record, **options):
        built.append(record["path"])
        return row(self, record, **options)

    app, root = media_app(tmp_path)
    for episode in range(1, 4):
        (root / f"Show.S01E{episode:02}.mp4").write_bytes(b"generated-test-video")
        (root / f"Other.S01E{episode:02}.mp4").write_bytes(b"generated-test-video")
    (root / "Film.2020.mp4").write_bytes(b"generated-test-video")
    with TestClient(app) as browser:
        login(browser)
        scan(browser)
        rows = browser.get("/api/media?client_id=default&kind=video&view=series").json()["rows"]
        card = next(row for row in rows if row["series"] == "Show")
        endpoint = "/api/media/items/{}?client_id=default&indexed=true"
        monkeypatch.setattr(MediaLibrary, "row", counted)
        episodes = browser.get(endpoint.format(card["id"])).json()["episodes"]
        assert {row["series"] for row in episodes} == {"Show"}
        # Opening a series builds its own episodes only, never the rest of the library.
        assert built and all("Show." in path for path in built)
        second = next(row for row in episodes if row["episode"] == 2)
        browser.post(
            f"/api/media/items/{second['id']}/watched",
            json={"client_id": "default", "watched": True},
        ).raise_for_status()
        again = browser.get(endpoint.format(card["id"])).json()["episodes"]
        assert [row["watched"] for row in again] == [False, True, False]


def test_a_dated_series_edition_opens_with_all_its_seasons(tmp_path):
    # Doctor Who (1963) and Doctor Who (2005): each folder is its own card, named with its year,
    # while the files keep the plain series name.
    app, root = media_app(tmp_path)
    for folder, seasons in (("Show (1963)", {1: 2}), ("Show (2005)", {1: 3, 2: 1})):
        for season, count in seasons.items():
            directory = root / folder / f"Saison {season:02}"
            directory.mkdir(parents=True)
            for episode in range(1, count + 1):
                path = directory / f"Show S{season:02}E{episode:02}.mkv"
                path.write_bytes(b"generated-test-video")
    with TestClient(app) as browser:
        login(browser)
        scan(browser)
        rows = browser.get("/api/media?client_id=default&kind=video&view=series").json()["rows"]
        card = next(row for row in rows if row["series"] == "Show (2005)")
        endpoint = "/api/media/items/{}?client_id=default&indexed=true"
        episodes = browser.get(endpoint.format(card["id"])).json()["episodes"]
        assert [(row["season"], row["episode"]) for row in episodes] == [
            (1, 1), (1, 2), (1, 3), (2, 1)
        ]  # fmt: skip
        # Marking its season 1 leaves the other edition's season 1 alone.
        browser.post(
            f"/api/media/items/{card['id']}/season-watched",
            json={"client_id": "default", "season": 1, "watched": True},
        ).raise_for_status()
        old = next(row for row in rows if row["series"] == "Show (1963)")
        for shown, watched in ((card, [True, True, True, False]), (old, [False, False])):
            again = browser.get(endpoint.format(shown["id"])).json()["episodes"]
            assert [row["watched"] for row in again] == watched


def test_invalid_player_command_does_not_poison_later_commands(tmp_path):
    app, _ = media_app(tmp_path)
    with TestClient(app) as browser:
        login(browser)
        player = browser.post("/api/media/sessions", json={"client_id": "default"}).json()
        endpoint = "/api/media/sessions/" + player["id"]
        assert (
            browser.post(endpoint, json={"token": player["token"], "action": "seek"}).status_code
            == 400
        )
        assert (
            browser.post(
                endpoint, json={"token": player["token"], "report": {"index": "not-an-index"}}
            ).status_code
            == 400
        )
        result = browser.post(endpoint, json={"token": player["token"], "action": "pause"}).json()
        assert [command["action"] for command in result["commands"]] == ["pause"]


def test_refresh_removes_moved_files_from_available_folder(tmp_path):
    app, root = media_app(tmp_path)
    with TestClient(app) as browser:
        login(browser)
        scan(browser)
        (root / "track.flac").rename(tmp_path / "moved.flac")
        scan(browser)
        page = browser.get("/api/media?client_id=default&kind=music").json()
        assert page["total"] == 0
        assert page["rows"] == []


@pytest.mark.parametrize(
    "kind", ["qbittorrent", "transmission", "deluge", "rtorrent", "utorrent", "bittorrent"]
)
def test_partial_preview_capability_follows_selected_client(tmp_path, kind):
    app, root = media_app(tmp_path)
    (root / "Downloading.mp4.!qB").write_bytes(b"incomplete fixture")
    settings = app.state.agent_service.setup.settings
    settings.client = kind
    settings.capture_client()
    with TestClient(app) as browser:
        login(browser)
        scan(browser)
        rows = browser.get("/api/media?client_id=default&kind=video").json()["rows"]
        assert len(rows) == 1
        assert rows[0]["availability"] == "unfinished"
        assert rows[0]["preview_supported"] is (kind == "qbittorrent")
        detail = browser.get(f"/api/media/items/{rows[0]['id']}?client_id=default").json()
        assert detail["preview_supported"] is (kind == "qbittorrent")


def test_a_replaced_library_folder_leaves_the_index_and_its_watch_state_follows(tmp_path):
    """Ranger emptied a Library Folder and Settings now name its organised library: the old
    folder's cards leave the index (they made the player report "no longer registered"), and
    a file's watch state follows it to its new place, by its exact size (#223)."""
    import threading

    app, root = media_app(tmp_path)
    media = app.state.agent_service.media
    with TestClient(app) as browser:
        login(browser)
        scan(browser)
        [(old_id,)] = media.db.execute("SELECT id FROM media_items").fetchall()
        with media.lock, media.db:
            media.db.execute(
                "INSERT INTO media_progress (client, item, position, duration, watched)"
                " VALUES ('default', ?, 50, 100, 0)",
                (old_id,),
            )
        new_root = tmp_path / "organised"
        new_root.mkdir()
        shutil.move(str(root / "track.flac"), new_root / "Track.flac")
        setup = media.setup("default")
        setup.settings.library_folders = [LibraryFolder(new_root)]
        media.setup = lambda client_id: setup
        setup.roots = (*setup.roots, new_root)
        media.scan("default", threading.Event(), lambda _p: None)
        folders = {r[0] for r in media.db.execute("SELECT folder FROM media_items")}
        assert folders == {str(new_root.absolute())}
        [(new_id,)] = media.db.execute("SELECT id FROM media_items").fetchall()
        [(item, position)] = media.db.execute(
            "SELECT item, position FROM media_progress"
        ).fetchall()
        assert (item, position) == (new_id, 50)


def test_a_move_the_app_makes_is_followed_without_reading_the_disk_again(tmp_path, monkeypatch):
    """Ranger renames a folder: its items keep their facts, progress and playlists under the
    new path, no file is read again; a file arriving from outside the libraries is read
    alone (#223)."""
    app, root = media_app(tmp_path)
    media = app.state.agent_service.media
    album = root / "Album"
    album.mkdir()
    shutil.move(str(root / "track.flac"), album / "track.flac")
    with TestClient(app) as browser:
        login(browser)
        scan(browser)
        [(old_id, body)] = media.db.execute("SELECT id, body FROM media_items").fetchall()
        with media.lock, media.db:
            media.db.execute(
                "INSERT INTO media_progress (client, item, position, duration, watched)"
                " VALUES ('default', ?, 50, 100, 0)",
                (old_id,),
            )
            media.db.execute(
                "INSERT INTO media_playlists (id, client, name, items) VALUES ('p', 'default',"
                " 'Mine', ?)",
                (f'["{old_id}"]',),
            )
        read: list = []
        inspect = media.inspect
        monkeypatch.setattr(media, "inspect", lambda *a: read.append(a) or inspect(*a))
        (root / "Album").rename(root / "Album (2026)")
        assert media.follow(root / "Album", root / "Album (2026)") == 1
        [(path, new_id, new_body)] = media.db.execute(
            "SELECT path, id, body FROM media_items"
        ).fetchall()
        assert path == str(root / "Album (2026)" / "track.flac") and read == []
        assert json.loads(new_body)["title"] == json.loads(body)["title"]
        assert [tuple(r) for r in media.db.execute("SELECT item FROM media_progress")] == [
            (new_id,)
        ]
        assert json.loads(media.db.execute("SELECT items FROM media_playlists").fetchone()[0]) == [
            new_id
        ]
        outside = tmp_path / "downloads" / "new.flac"
        outside.parent.mkdir()
        shutil.copy(root / "Album (2026)" / "track.flac", outside)
        landed = root / "new.flac"
        outside.rename(landed)
        assert media.follow(outside, landed) == 1  # read alone
        assert len(read) == 1
        assert media.db.execute("SELECT COUNT(*) FROM media_items").fetchone()[0] == 2


def test_a_films_record_never_names_a_series_episode():
    """c411's "The X-Files" season releases link the 1998 film's TMDB record: the episodes
    keep their series' name, and a name it wrote before is undone (#223)."""
    from torrentlinker.media import MediaLibrary as Media

    film = {"id": "846", "type": "movie", "title": "The X-Files : le film", "year": "1998"}
    body = {"series": "The X Files", "title": "The X Files", "release": "The X Files S01E01.mkv",
            "description": "", "identity_source": "filename", "year": ""}  # fmt: skip
    Media._apply_release_details(body, film, "r")
    assert body["series"] == "The X Files" and "tmdb_id" not in body
    stained = {**body, "series": "The X-Files : le film", "tmdb_id": "846",
               "release_details": "r"}  # fmt: skip
    Media._apply_release_details(stained, film, "r")
    assert stained["series"] == "The X Files" and "tmdb_id" not in stained


def test_a_bracket_that_opens_a_film_title_stays_in_medias():
    from guessit import guessit

    from torrentlinker.media import film_title

    name = Path("[REC]⁴ - Apocalypse (2014) [tmdbid-185341].mkv")
    assert film_title(guessit(name.name, {"type": "movie"}), name).startswith("[REC]⁴")


def test_a_series_stamped_by_a_films_record_gets_its_name_back_from_its_torrent(tmp_path):
    """Renamed after the stamp, the file says "The X-Files - le film S01E01": its torrent,
    "The.X.Files.1993.S01…", still names the series."""
    import json as j

    app, _root = media_app(tmp_path)
    media = app.state.agent_service.media
    film = {"id": "846", "type": "movie", "title": "The X-Files : le film"}
    body = {"kind": "video", "series": "The X-Files : le film", "tmdb_id": "846",
            "release_details": "r", "release": "The X-Files - le film S01E01.mkv"}  # fmt: skip
    with media.lock, media.db:
        media.db.execute("INSERT INTO media_options VALUES ('c411-details:r', ?)", (j.dumps(film),))
        media.db.execute(
            "INSERT INTO media_items VALUES ('i','default','/x.mkv','/',1,1,1,?)", (j.dumps(body),)
        )
    media._unstain("default", "i", body, "The.X.Files.1993.S01.MULTI.1080p.WEB-TyHD")
    saved = j.loads(media.db.execute("SELECT body FROM media_items").fetchone()[0])
    assert saved["series"] == "The X Files" and "tmdb_id" not in saved
    assert saved["release"] == "The X-Files - le film S01E01.mkv"


def test_an_organised_series_is_its_folder_for_every_season():
    """Rings of Power S01 named "Le Seigneur des anneaux - Les Anneaux de pouvoir S01E01"
    and S02 named by c411's French record: one folder, one series (#223)."""
    from torrentlinker.media import MediaLibrary, series_folder

    show = Path("/library/Séries/The Lord of the Rings The Rings of Power (2022) [tmdbid-84773]")
    first = show / "Saison 01" / "Le Seigneur des anneaux - Les Anneaux de pouvoir S01E01.mkv"
    assert series_folder(first) == "The Lord of the Rings The Rings of Power"
    assert series_folder(Path("/x/Some.Release.S01/E01.mkv")) == ""
    body = {"series": "The Lord of the Rings The Rings of Power", "series_from_folder": True}
    record = {
        "id": "84773",
        "type": "tv",
        "title": "Le Seigneur des anneaux : Les Anneaux de pouvoir",
    }
    MediaLibrary._apply_release_details(body, record, "r")
    assert body["series"] == "The Lord of the Rings The Rings of Power"


def test_a_series_folder_renamed_by_the_app_renames_the_series_in_medias(tmp_path):
    import json as j

    app, root = media_app(tmp_path)
    media = app.state.agent_service.media
    old = root / "The X-Files - le film (1993)" / "Saison 01"
    old.mkdir(parents=True)
    body = {"kind": "video", "series": "The X-Files - le film", "series_from_folder": True}
    with media.lock, media.db:
        media.db.execute(
            "INSERT INTO media_items VALUES ('i','default',?,?,1,1,1,?)",
            (str(old / "E01.mkv"), str(root.absolute()), j.dumps(body)),
        )
    (root / "The X-Files - le film (1993)").rename(root / "The X-Files (1993)")
    media.follow(root / "The X-Files - le film (1993)", root / "The X-Files (1993)")
    saved = j.loads(media.db.execute("SELECT body FROM media_items").fetchone()[0])
    assert saved["series"] == "The X-Files"


def test_a_films_poster_and_synopsis_leave_a_series_episode():
    """The X Files' episodes kept the 1998 film's poster and synopsis after their name was
    given back: they go too (#223)."""
    from torrentlinker.media import MediaLibrary

    film = {"id": "846", "type": "movie", "title": "The X-Files : le film",
            "overview": "Pour le grand écran.", "posterUrl": "https://p/x.jpg"}  # fmt: skip
    body = {"series": "The X-Files", "description": film["overview"], "genre": "Thriller",
            "remote_artwork": film["posterUrl"], "artwork": "asset:1"}  # fmt: skip
    assert MediaLibrary._strip_record(body, film)
    assert body["description"] == "" and body["remote_artwork"] == "" and body["artwork"] == ""
    assert "genre" not in body
    other = {"series": "Lost", "description": "Its own.", "remote_artwork": "https://p/lost.jpg"}
    assert not MediaLibrary._strip_record(other, film)


def test_an_upgrade_whose_library_film_was_renamed_still_gets_a_poster():
    """The tracker list keeps the library film's id; renamed since, that id is gone: the
    release's own poster shows instead of nothing (#223)."""
    from torrentlinker.media_tracker import TrackerRows

    class Library(TrackerRows):
        def artwork(self, client_id, identifier, *, for_variant=False):
            raise ValueError("Media item is unavailable. Refresh the media library.")

    entry = {"library_id": "gone", "facts": {"poster_url": "http://elsewhere/p.jpg"}}
    assert Library.tracker_artwork(Library.__new__(Library), "default", "h", entry) is None


def test_an_upgrade_finds_its_renamed_library_film_by_its_size(tmp_path):
    import sqlite3
    import threading

    from torrentlinker.media_tracker import TrackerRows

    class Library(TrackerRows):
        lock = threading.RLock()

        def artwork(self, client_id, identifier, *, for_variant=False):
            assert for_variant
            if identifier == "gone":
                raise ValueError("Media item is unavailable.")
            return tmp_path / f"{identifier}.webp"

    library = Library.__new__(Library)
    library.db = sqlite3.connect(":memory:")
    library.db.execute("CREATE TABLE media_items (id, client, size)")
    library.db.execute("INSERT INTO media_items VALUES ('renamed', 'default', 3389744672)")
    entry = {"library_id": "gone", "files": [{"name": "Nope.mkv", "size": 3389744672}]}
    assert (
        library.tracker_artwork("default", "h", entry, for_variant=True)
        == tmp_path / "renamed.webp"
    )


def test_indexed_shelves_do_not_resolve_library_files_and_stream_still_checks(
    tmp_path, monkeypatch
):
    app, root = media_app(tmp_path)
    (root / "Example.2020.mp4").write_bytes(b"fixture video")
    with TestClient(app) as browser:
        login(browser)
        scan(browser)
        media = app.state.agent_service.media
        with monkeypatch.context() as patch:

            def unexpected(*args, **kwargs):
                raise AssertionError("Shelf browsing touched the library filesystem")

            patch.setattr(media, "checked_path", unexpected)
            listing = browser.get("/api/media?client_id=default&indexed=true").json()
            assert listing["rows"]
            item = listing["rows"][0]
            assert (
                browser.get("/api/media/home?client_id=default&include=library").status_code == 200
            )
            assert (
                browser.get(
                    f"/api/media/items/{item['id']}?client_id=default&indexed=true"
                ).status_code
                == 200
            )
        (root / item["release"]).unlink()
        assert (
            browser.get(f"/api/media/items/{item['id']}/stream?client_id=default").status_code
            == 409
        )


def test_ranger_rename_recovers_numbered_episode_and_reopens_existing_index(tmp_path):
    app, root = media_app(tmp_path)
    media = app.state.agent_service.media
    old = root / "30 - First title - Second title.mkv"
    new = root / "Some Show" / "Saison 04" / "Some Show S04E30.mkv"
    body = dict(
        kind="video",
        title="30",
        series="",
        identity_source="filename",
        release=old.name,
        codec="HEVC",
        duration=5095,
    )
    media.db.execute(
        "INSERT INTO media_items VALUES (?,?,?,?,?,?,?,?)",
        ("old", "default", str(old), str(root), 123, 123, 123, json.dumps(body)),
    )
    assert media.follow(old, new) == 1

    def check():
        [(p, raw)] = media.db.execute("SELECT path, body FROM media_items")
        episode = json.loads(raw)
        assert p == str(new)
        assert (episode["series"], episode["season"], episode["episode"]) == ("Some Show", 4, 30)
        assert episode["episode_title"] == "First title - Second title"
        assert episode["codec"] == "HEVC" and episode["duration"] == 5095

    check()
    with media.db:
        media.db.execute("UPDATE media_items SET body=?", (json.dumps(body),))
        media.db.execute("DELETE FROM media_options WHERE key='migration-library-index-facts-v7'")
    media._restore_indexed_library_facts()
    check()


@pytest.mark.parametrize(
    ("release", "organized", "numbers"),
    [
        ("Loki.S01E06v2.FiNAL.MULTi.mkv", "Loki/Saison 01/Loki S01E06.mkv", [6]),
        (
            "The.Simpsons.S28E12E13.CUSTOM.MULTi.mkv",
            "The Simpsons/Saison 28/The Simpsons S28E12E13.mkv",
            [12, 13],
        ),
    ],
)
def test_version_and_double_episode_survive_arrival_scan_and_ranger(
    tmp_path, release, organized, numbers
):
    from torrentlinker.media import is_episode

    app, root = media_app(tmp_path)
    media = app.state.agent_service.media
    path = root / release
    path.touch()
    assert is_episode(path)
    body = media.inspect(path, ".mkv", "default", str(root))
    assert body["series"] and body["episode"] == numbers[0]
    assert body.get("episode_numbers", [body["episode"]]) == numbers
    legacy = dict(kind="video", identity_source="filename", series="", release=release)
    media._follow_episode(legacy, root / organized)
    assert legacy["series"] == organized.split("/")[0]
    assert legacy["episode"] == numbers[0]
    assert legacy.get("episode_numbers", [legacy["episode"]]) == numbers


def test_organised_series_match_pack_size_and_catalogue_aliases_after_move(tmp_path):
    app, root = media_app(tmp_path)
    media = app.state.agent_service.media
    db = media.db

    def facts(alias, title, year):
        key = json.dumps([alias.lower(), year])
        db.execute(
            "INSERT INTO series_c411(tkey,title,original_title,year,overview,genres,poster,fetched)"
            " VALUES (?,?,?,?,?,?,?,1)",
            (
                key,
                title,
                title,
                year,
                "Series overview",
                '["Mystère"]',
                f"https://image.tmdb.org/{year}.jpg",
            ),
        )
        return key

    def episode(folder, number, size):
        path = root / folder / "Saison 01" / f"show S01E{number:02}.mkv"
        body = dict(
            kind="video",
            title="Pilot",
            episode_title="Pilot",
            season=1,
            episode=number,
            series=folder,
            description="Episode synopsis",
            identity_source="filename",
        )
        db.execute(
            "INSERT INTO media_items VALUES (?,?,?,?,?,?,?,?)",
            (str(path), "default", str(path), str(root), size, 1, 1, json.dumps(body)),
        )
        return path

    with db:
        modern = facts("the signal", "The Signal", "2014")
        classic = facts("the signal", "The Signal", "1970")
        db.execute(
            "INSERT INTO series_release(tracker,infohash,name,tkey,size,pack)"
            " VALUES ('c411','one','The Signal',?,30,'complete')",
            (modern,),
        )
        first = episode("The Signal", 1, 11)
        second = episode("The Signal", 2, 19)
        other = episode("Unknown Signal", 1, 30)
        archive = facts(
            "foreign archive alternate name integrale custom", "Foreign Archive", "1999"
        )
        db.execute(
            "INSERT INTO series_release(tracker,infohash,name,tkey,size,pack)"
            " VALUES ('c411','two',?, ?,22,'season')",
            ("Foreign Archive S02 (Another Language: Arc / Foreign Archive: Arc)", archive),
        )
        aliases = [episode(n, 1, 14) for n in ("Alternate Name Integral", "Another Language")]
        db.execute("DELETE FROM media_options WHERE key GLOB 'migration-catalogue-aliases-*'")
        media._restore_catalogue_aliases()

    def read(path):
        return json.loads(
            db.execute("SELECT body FROM media_items WHERE path=?", (str(path),)).fetchone()[0]
        )

    for path in (first, second):
        assert read(path)["remote_artwork"].endswith("/2014.jpg")
        assert read(path)["description"] == "Episode synopsis"
    assert all(read(path)["remote_artwork"].endswith("/1999.jpg") for path in aliases)
    assert "remote_artwork" not in read(other)
    # A second edition with the same title AND the same byte count stays ambiguous.
    db.execute(
        "INSERT INTO series_release(tracker,infohash,name,tkey,size,pack)"
        " VALUES ('c411','three','The Signal',?,30,'season')",
        (classic,),
    )
    for path in (first, second):
        b = read(path)
        del b["remote_artwork"]
        db.execute("UPDATE media_items SET body=? WHERE path=?", (json.dumps(b), str(path)))
    media._resolve_series_folders("default")
    assert all("remote_artwork" not in read(path) for path in (first, second))


def test_collection_move_and_existing_index_use_film_title_instead_of_month(tmp_path):
    app, root = media_app(tmp_path)
    media = app.state.agent_service.media
    release = "1964-04 - First film (原題) - Director - VOSTFR.mkv"
    old = root / "Collection" / release
    new = root / "First film (1964)" / "First film (1964).mkv"
    stale = dict(
        kind="video",
        title="04",
        year="1964",
        series="",
        identity_source="filename",
        release=release,
    )
    media.db.execute(
        "INSERT INTO media_items VALUES (?,?,?,?,?,?,?,?)",
        ("prior", "default", str(old), str(root), 123, 123, 123, json.dumps(stale)),
    )
    assert media.follow(old, new) == 1

    def title():
        return media.db.execute(
            "SELECT json_extract(body,'$.title') FROM media_items WHERE path=?", (str(new),)
        ).fetchone()[0]

    assert title() == "First film"
    with media.db:
        media.db.execute(
            "UPDATE media_items SET body=? WHERE path=?", (json.dumps(stale), str(new))
        )
        media.db.execute(
            "DELETE FROM media_options WHERE key='migration-dated-collection-films-v1'"
        )
    media._restore_collection_films()
    assert title() == "First film"


def _embedded_mkv(path, *, french=True):
    import shutil
    import subprocess

    if shutil.which("ffmpeg") is None:
        pytest.skip("ffmpeg is not installed")
    srt = path.with_name("cue.srt.txt")
    srt.write_text("1\n00:00:00,500 --> 00:00:01,500\nBonjour le monde\n")
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=black:s=64x64:d=2"]
        + ["-f", "srt", "-i", str(srt), "-map", "0", "-map", "1", "-c:v", "libx264"]
        + ["-c:s", "srt", "-metadata:s:s:0", "language=fre", str(path)],
        check=True,
    )
    srt.unlink()


def test_an_embedded_text_subtitle_is_offered_and_served_as_webvtt(tmp_path):
    app, root = media_app(tmp_path)
    _embedded_mkv(root / "Film.2026.mkv")
    with TestClient(app) as browser:
        login(browser)
        scan(browser)
        item = browser.get("/api/media?client_id=default&kind=video").json()["rows"][0]
        assert [(s["id"], s["label"], s["language"]) for s in item["subtitles"]] == [
            ("embedded-0", "Français", "fr")
        ]
        endpoint = f"/api/media/items/{item['id']}/subtitles/embedded-0?client_id=default"
        response = browser.get(endpoint)
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/vtt")
        assert response.text.startswith("WEBVTT") and "Bonjour le monde" in response.text
        assert browser.get(endpoint).content == response.content  # from the disk cache
        assert any((tmp_path).rglob("media-subtitles/*.vtt"))
        bad = f"/api/media/items/{item['id']}/subtitles/embedded-7?client_id=default"
        assert browser.get(bad).status_code == 404


def test_picture_subtitles_are_not_offered_but_still_count_in_the_ordinal():
    from torrentlinker import media

    rows = media.embedded_subtitle_rows(
        {
            "embedded_subtitles": [
                {"label": "fr", "format": "PGS", "language": "fr"},
                {"label": "en", "format": "UTF-8", "language": "en", "sdh": True},
                {"label": "fr", "format": "ASS", "language": "fr", "forced": True},
            ]
        }
    )
    assert rows == [
        {"id": "embedded-1", "label": "Anglais SDH", "language": "en"},
        {"id": "embedded-2", "label": "Français forcés", "language": "fr"},
    ]


def test_no_ffmpeg_offers_no_embedded_subtitles(monkeypatch):
    from torrentlinker import media

    monkeypatch.setattr(media, "ffmpeg_available", lambda: False)
    assert media.embedded_subtitle_rows({"embedded_subtitles": [{"format": "UTF-8"}]}) == []


def test_sidecar_subtitles_keep_their_label_and_gain_a_language(tmp_path):
    app, root = media_app(tmp_path)
    (root / "Film.2026.mp4").write_bytes(b"generated-test-video")
    (root / "Film.2026.fr.srt").write_text("1\n00:00:01,000 --> 00:00:02,000\nSalut\n")
    with TestClient(app) as browser:
        login(browser)
        scan(browser)
        item = browser.get("/api/media?client_id=default&kind=video").json()["rows"][0]
        assert item["subtitles"] == [
            {"id": item["subtitles"][0]["id"], "label": "Film.2026.fr", "language": "fr"}
        ]


def _mkv_with_two_tracks(path):
    import shutil
    import subprocess

    if shutil.which("ffmpeg") is None:
        pytest.skip("ffmpeg is not installed")
    srt = path.with_name("cue.srt.txt")
    srt.write_text("1\n00:00:00,500 --> 00:00:01,500\nBonjour le monde\n")
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=black:s=64x64:d=2"]
        + ["-f", "srt", "-i", str(srt), "-map", "0", "-map", "1", "-c:v", "libx264"]
        + ["-c:s", "srt", "-metadata:s:s:0", "language=fre", str(path)],
        check=True,
    )
    srt.unlink()


def test_an_embedded_text_track_is_extracted_to_a_sidecar_srt_never_over_a_file(tmp_path):
    app, root = media_app(tmp_path)
    video = root / "Film.2026.mkv"
    _mkv_with_two_tracks(video)
    before = video.read_bytes()
    with TestClient(app) as browser:
        login(browser)
        scan(browser)
        item = browser.get("/api/media?client_id=default&kind=video").json()["rows"][0]
        base = f"/api/media/items/{item['id']}/embedded-subtitles"
        tracks = browser.get(base + "?client_id=default").json()["tracks"]
        assert [(t["number"], t["language"], t["extractable"]) for t in tracks] == [(0, "fr", True)]
        done = browser.post(base + "/0/extract", json={"client_id": "default"})
        assert done.status_code == 200, done.text
        assert (root / "Film.2026.fr.srt").read_text().count("Bonjour le monde") == 1
        again = browser.post(base + "/0/extract", json={"client_id": "default"})
        assert again.status_code == 200
        assert (root / "Film.2026.fr.2.srt").exists()
        assert len(again.json()["subtitles"]) == 2  # the two sidecars
        assert video.read_bytes() == before
        assert browser.post(base + "/5/extract", json={"client_id": "default"}).status_code == 409


def test_a_picture_track_is_listed_as_not_extractable():
    from torrentlinker import media

    tracks = media.embedded_subtitle_tracks(
        {
            "embedded_subtitles": [
                {"format": "HDMV PGS", "language": "en"},
                {"format": "SubRip", "language": "fr"},
            ]
        }
    )
    assert [t["extractable"] for t in tracks] == [False, media.ffmpeg_available()]


def test_a_series_reads_its_episodes_through_the_indexes(tmp_path):
    import sqlite3

    from torrentlinker.media import SIBLINGS, SIBLINGS_SERIES

    app, root = media_app(tmp_path)
    (root / "Show.S01E01.mp4").write_bytes(b"generated-test-video")
    with TestClient(app) as browser:
        login(browser)
        scan(browser)
    db = sqlite3.connect(tmp_path / "config" / "media.sqlite")
    plan = db.execute("EXPLAIN QUERY PLAN " + SIBLINGS + SIBLINGS_SERIES, ("c", "i") * 3).fetchall()
    steps = [row[3] for row in plan if row[3].startswith(("SEARCH", "SCAN"))]
    assert steps and all(step.startswith("SEARCH") for step in steps), steps
    assert any("media_items_series" in step for step in steps), steps
