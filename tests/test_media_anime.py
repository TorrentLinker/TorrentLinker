"""Anime is a filter of Films and Séries: the Animés and OAV chips, no panel of its own."""

import json
import threading
from pathlib import Path

from torrentlinker.media import anime_episode, is_anime_details


def test_anime_file_names_give_episode_numbers_and_tell_oavs_apart():
    assert anime_episode(Path("Cowboy.Bebop.Session.01.DVDRip.[x264].mkv")) == (1, False)
    assert anime_episode(Path("oki-tenjo.tenge.e24m.final.mkv")) == (24, False)
    assert anime_episode(Path("oki-tenjo.tenge.oav02m..mkv")) == (2, True)
    assert anime_episode(Path("[Grp] Naruto OVA 2 [1080p].mkv")) == (2, True)
    for film in ("Star.Wars.Episode.4.mkv", "Movie.2019.HDR10.EAC3.x265.mkv", "E.T.1982.mkv"):
        assert anime_episode(Path(film)) is None


def test_c411_details_call_japanese_animation_anime():
    assert is_anime_details({"genres": ["Animation"], "countries": ["Japan"]})
    assert is_anime_details({"genres": ["Horreur"], "keywords": ["anime"]})
    assert not is_anime_details(
        {"genres": ["Animation"], "countries": ["United States of America"]}
    )


def test_anime_and_oav_chips_filter_films_and_series_and_their_rows(tmp_path):
    from torrentlinker.config import Settings
    from torrentlinker.domain import LibraryFolder
    from torrentlinker.web.app import create_app

    root = tmp_path / "videos"
    anime = root / "Anime"
    (anime / "Tenjou.Tenge").mkdir(parents=True)
    names = [
        "Anime/Tenjou.Tenge/oki-tenjo.tenge.e01m..mkv",
        "Anime/Tenjou.Tenge/oki-tenjo.tenge.e02m..mkv",
        "Anime/Tenjou.Tenge/oki-tenjo.tenge.oav01m..mkv",
        "Anime/Akira.1988.1080p.mkv",
        "Show.S01E01.mkv",
        "The Revenant 2015 VOSTFR 1080 Bluray.mkv",
    ]
    for name in names:
        (root / name).write_bytes(b"\0" * 64)
    config = tmp_path / "config"
    config.mkdir()
    settings = Settings()
    settings.library_folders = [LibraryFolder(root)]
    settings.save(config / "settings.json")
    app = create_app(
        config, password="test-password-long", roots=(root,), monitor_verifications=False
    )
    media = app.state.assistant.agent.media
    media.scan("default", threading.Event(), lambda _p: None)

    with media.db:
        media.db.execute("UPDATE media_items SET body=json_set(body, '$.genre', 'Adventure')")

    def shelf_contents(scope, include, **chips):
        return [
            (s["key"], s["title"], s["filters"], s["total"], [r["id"] for r in s["rows"]])
            for s in media.home_rows("default", scope=scope, include=include, **chips)["rows"]
        ]

    # The first paint (opening) and the full rows agree, with and without chips.
    for scope in ("films", "series"):
        for chips in ({}, {"anime": True}, {"oav": True}, {"anime": True, "oav": True}):
            assert shelf_contents(scope, "opening", **chips) == shelf_contents(
                scope, "library", **chips
            )

    def titles(**filters):
        return sorted(r["title"] for r in media.listing("default", kind="video", **filters)["rows"])

    # No chip: everything is in Films and Séries, Japanese animation included.
    assert titles(view="films") == ["Akira", "The Revenant"]
    assert titles(view="series") == ["Show", "tenjo tenge", "tenjo tenge (OAV)"]
    # Animés keeps Japanese animation, OAV the OAV only.
    assert titles(view="series", anime=True) == ["tenjo tenge", "tenjo tenge (OAV)"]
    assert titles(view="series", anime=True, oav=True) == ["tenjo tenge (OAV)"]
    assert titles(view="series", oav=True) == ["tenjo tenge (OAV)"]
    assert titles(view="films", anime=True) == ["Akira"]
    assert titles(view="series", anime=False) == ["Show"]
    # The rows of a view carry the chips into the "see all" filters.
    rows = {r["key"]: r for r in media.home_rows("default", scope="series", anime=True)["rows"]}
    assert rows["recent"]["filters"] == {"view": "series", "anime": True}
    assert sorted(r["title"] for r in rows["recent"]["rows"]) == [
        "tenjo tenge",
        "tenjo tenge (OAV)",
    ]
    films = media.home_rows("default", scope="films", anime=True)["rows"]
    assert {r["title"] for row in films for r in row["rows"]} == {"Akira"}
    everything = media.home_rows("default", scope="films")["rows"]
    assert {r["title"] for row in everything for r in row["rows"]} == {"Akira", "The Revenant"}
    # The Reprendre row narrows too.
    for item in media.listing("default", kind="video", view="series")["rows"]:
        media.save_progress("default", item["id"], 5, 60, False, account="owner", viewer="")
    resumed = media.home_rows("default", scope="home", oav=True)["rows"]
    assert {r["title"] for row in resumed if row["key"] == "continue" for r in row["rows"]} <= {
        "tenjo tenge (OAV)"
    }
    oav = next(r for r in rows["recent"]["rows"] if r["title"].endswith("(OAV)"))
    episodes = media.detail("default", oav["id"])["episodes"]
    assert [(e["season"], e["episode"]) for e in episodes] == [(0, 1)]


def test_c411_details_decide_over_the_anime_folder(tmp_path):
    from torrentlinker.config import Settings
    from torrentlinker.domain import LibraryFolder
    from torrentlinker.web.app import create_app

    root = tmp_path / "Anime"
    root.mkdir()
    (root / "Futurama.S01E01.mkv").write_bytes(b"\0" * 64)
    config = tmp_path / "config"
    config.mkdir()
    settings = Settings()
    settings.library_folders = [LibraryFolder(root)]
    settings.save(config / "settings.json")
    app = create_app(
        config, password="test-password-long", roots=(root,), monitor_verifications=False
    )
    media = app.state.assistant.agent.media
    media.scan("default", threading.Event(), lambda _p: None)
    assert media.listing("default", anime=True)["total"] == 1
    with media.db:
        row = media.db.execute("SELECT id, body FROM media_items").fetchone()
        body = json.loads(row["body"])
        body["release_details"] = "f" * 40
        media.db.execute(
            "INSERT INTO media_options VALUES (?,?)",
            (
                "c411-details:" + "f" * 40,
                json.dumps({"genres": ["Animation"], "countries": ["United States of America"]}),
            ),
        )
        media.db.execute("UPDATE media_items SET body=? WHERE id=?", (json.dumps(body), row["id"]))

    class Setup:
        def indexer(self):
            raise RuntimeError("no indexer")

    media.enrich("default", Setup(), threading.Event(), lambda _p: None)
    assert media.listing("default", anime=True)["total"] == 0


def test_flat_numbered_series_and_special_are_grouped_without_confusing_numbered_films(tmp_path):
    from torrentlinker.config import Settings
    from torrentlinker.domain import LibraryFolder
    from torrentlinker.web.app import create_app

    root = tmp_path / "library"
    for folder, files in (
        ("Example", ["01. First.mkv", "02. Second.mkv", "OAV - Reunion.mkv"]),
        ("Classics", ["01. Film One.mkv", "02. Film Two.mkv"]),
    ):
        (root / folder).mkdir(parents=True)
        for name in files:
            (root / folder / name).write_bytes(b"fixture")
    config = tmp_path / "config"
    config.mkdir()
    settings = Settings()
    settings.library_folders = [LibraryFolder(root)]
    settings.save(config / "settings.json")
    app = create_app(
        config, password="test-password-long", roots=(root,), monitor_verifications=False
    )
    media = app.state.assistant.agent.media
    for _ in range(2):
        media.scan("default", threading.Event(), lambda _: None)
        rows = [json.loads(r[0]) for r in media.db.execute("SELECT body FROM media_items")]
        assert sorted(
            (r["season"], r["episode"], r["episode_title"])
            for r in rows
            if r.get("series") == "Example"
        ) == [(0, 1, "Reunion"), (1, 1, "First"), (1, 2, "Second")]
        assert sum(not r.get("series") for r in rows) == 2


def test_repaired_library_entries_use_their_own_catalogue_metadata(tmp_path):
    from torrentlinker.config import Settings
    from torrentlinker.domain import LibraryFolder
    from torrentlinker.media_tracker import film_key
    from torrentlinker.web.app import create_app

    root = tmp_path / "library"
    root.mkdir()
    config = tmp_path / "config"
    config.mkdir()
    settings = Settings()
    settings.library_folders = [LibraryFolder(root)]
    settings.save(config / "settings.json")
    app = create_app(
        config, password="test-password-long", roots=(root,), monitor_verifications=False
    )
    media = app.state.assistant.agent.media
    poster = "https://image.tmdb.org/t/p/w500/wrong.jpg"
    with media.db:
        media.db.executemany(
            "INSERT OR REPLACE INTO series_c411 VALUES (?,?,?,?,?,?,?,?,?)",
            [
                (
                    film_key("2", ""),
                    "Unrelated Show",
                    "Other title",
                    "2026",
                    "Wrong synopsis",
                    '["Animation"]',
                    poster,
                    1,
                    "",
                ),
                (
                    film_key("Recovered Show", "1963"),
                    "Recovered Show",
                    "Correct original",
                    "1963",
                    "Right synopsis",
                    '["Drama"]',
                    "",
                    1,
                    "",
                ),
            ],
        )
        media.db.execute(
            "INSERT OR REPLACE INTO film_c411 (tkey,title,original_title,year,overview,"
            "genres,runtime,poster,artwork,fetched) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (
                film_key("Example: A Feature, Part 2", "2013"),
                "Example: A Feature, Part 2",
                "Example: A Feature, Part 2",
                "2013",
                "Second film",
                '["Action"]',
                80,
                "",
                "",
                1,
            ),
        )
    body = dict(
        kind="video", series="2", release="2.01 - An episode.mkv", identity_source="filename"
    )
    media._fill_indexed_library_facts(body)
    assert not body.get("description")
    body.update(
        description="Wrong synopsis",
        original_title="Other title",
        genre="Animation",
        remote_artwork=poster,
    )
    path = root / "Recovered Show (1963)" / "Saison 02" / "Recovered Show S02E01.mkv"
    media._follow_episode(body, path)
    media._fill_indexed_library_facts(body, path)
    assert (
        body["original_title"],
        body["description"],
        body["genre"],
        body["season"],
        body["episode"],
    ) == ("Correct original", "Right synopsis", "Drama", 2, 1)
    assert not body.get("remote_artwork")
    film = dict(
        kind="video",
        series="",
        identity_source="film index",
        title="Example: A Feature, Part 1",
        original_title="Example: A Feature, Part 1",
        release="Example - A Feature, Part 2 2012 MULTI.mkv",
        year="2012",
        description="First film",
        remote_artwork=poster,
        genre="Drama",
    )
    media._fill_indexed_library_facts(film)
    assert (film["title"], film["year"], film["description"]) == (
        "Example: A Feature, Part 2",
        "2013",
        "Second film",
    )
    assert not film.get("remote_artwork")


def test_repaired_editions_stay_separate_on_series_cards_and_in_episode_details(tmp_path):
    from torrentlinker.config import Settings
    from torrentlinker.domain import LibraryFolder
    from torrentlinker.web.app import create_app

    root = tmp_path / "Series"
    config = tmp_path / "config"
    config.mkdir()
    original = root / "Example" / "Saison 01" / "Example S01E01.mp4"
    remake = root / "Example (2026)" / "Saison 01" / "Example S01E01.mkv"
    for path in (original, remake):
        path.parent.mkdir(parents=True)
        path.write_bytes(b"fixture")
    settings = Settings()
    settings.library_folders = [LibraryFolder(root)]
    settings.save(config / "settings.json")
    app = create_app(
        config, password="test-password-long", roots=(root,), monitor_verifications=False
    )
    media = app.state.assistant.agent.media
    media.scan("default", threading.Event(), lambda _: None)
    cards = media.listing("default", kind="video", view="series")["rows"]
    assert {row["title"] for row in cards} == {"Example", "Example (2026)"}
    for card in cards:
        detail = media.detail("default", card["id"])
        assert [row["id"] for row in detail["episodes"]] == [card["id"]]
