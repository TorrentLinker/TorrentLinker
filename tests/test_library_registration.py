"""Existing indexed files keep local identities; registered packs repair derived matches."""

import json
import threading
from pathlib import Path
from types import SimpleNamespace

from torrentlinker.domain import Torrent, TorrentFile
from torrentlinker.library_registration import apply, reconcile
from torrentlinker.media import MediaLibrary


def library(tmp_path):
    agent = SimpleNamespace(setup=SimpleNamespace(path=tmp_path / "settings.json"))
    return MediaLibrary(agent)


def add_row(media, path, title, *, season=None, episode=None, source="filename", **fields):
    body = dict(
        kind="video",
        title=title,
        series=title if season is not None else "",
        identity_source=source,
        year="",
        season=season,
        episode=episode,
        **fields,
    )
    with media.db:
        media.db.execute(
            "INSERT INTO media_items VALUES (?,?,?,?,?,?,?,?)",
            (str(path), "default", str(path), "/library", 10, 1, 0, json.dumps(body)),
        )
    return media.db.execute(
        "SELECT id,path,folder,size,body FROM media_items WHERE id=?", (str(path),)
    ).fetchone()


def test_registered_seasons_extras_and_bundled_feature(tmp_path):
    media = library(tmp_path)
    rows, matches = {}, {}
    for folder, season, original, label in [
        ("My Hero Academia (2017)", 2, "S02E02.mkv", "My Hero Academia"),
        ("My Hero Academia (2018)", 3, "S03E01.mkv", "My Hero Academia"),
        ("My Hero Academia (2017)", None, "Bonus/NCOP1 Peace Sign.mkv", "Peace Sign"),
        ("My Hero Academia (2018)", None, "Feature Film.2018.mkv", "Feature Film"),
    ]:
        path = (
            Path("/library")
            / folder
            / ("Extras" if season is None else f"Saison {season}")
            / Path(original).name
        )
        rows[path] = add_row(
            media,
            path,
            label,
            season=season,
            episode=1 if season else None,
            series_display_year=folder[-5:-1],
            description="Episode-specific synopsis",
        )
        matches[path] = (
            {
                "media": {
                    "kind": "tv",
                    "title": "My Hero Academia",
                    "year": 2016,
                    "overview": "Series synopsis",
                }
            },
            Path(original),
            "1" * 40,
        )
    event = threading.Event()
    assert apply(media, "default", rows, matches, event) == 3
    data = {
        Path(p).name: json.loads(b)
        for p, b in media.db.execute("SELECT path,body FROM media_items")
    }
    assert all(
        data[k]["series"] == "My Hero Academia" and not data[k].get("series_display_year")
        for k in ("S02E02.mkv", "S03E01.mkv")
    )
    assert data["S02E02.mkv"]["description"] == "Episode-specific synopsis"
    assert (
        data["NCOP1 Peace Sign.mkv"]["season"] == 0
        and data["NCOP1 Peace Sign.mkv"]["episode"] is None
    )
    assert data["Feature Film.2018.mkv"]["series"] == ""
    media.close()


def test_reconcile_renamed_film_by_registered_path_and_size(tmp_path):
    media = library(tmp_path)
    path = Path("/library/MM91 (2007)/MM91.mkv")
    add_row(media, path, "MM91")
    h = "1" * 40
    registered = Torrent(h, "[Rec] (2007) MULTi x265-MM91.mkv", Path("/library"))
    files = [TorrentFile(0, "MM91 (2007)/MM91.mkv", 11)]
    setup = SimpleNamespace(
        settings=SimpleNamespace(path_mappings=[]),
        store=SimpleNamespace(
            catalogue_metadata=lambda _: {
                h: {"media": {"kind": "movie", "title": "[REC]", "year": 2007}}
            }
        ),
        client=lambda: SimpleNamespace(file_listing=lambda _: files),
    )

    def title():
        return json.loads(media.db.execute("SELECT body FROM media_items").fetchone()[0])["title"]

    reconcile(media, "default", setup, [registered], threading.Event())
    assert title() == "MM91"
    files[0] = TorrentFile(0, "MM91 (2007)/MM91.mkv", 10)
    assert reconcile(media, "default", setup, [registered], threading.Event()) == 1
    assert title() == "[REC]"
    assert reconcile(media, "default", setup, [registered], threading.Event()) == 0
    media.close()


def test_season_number_from_original_file_in_mixed_pack(tmp_path):
    media = library(tmp_path)
    names = (
        "SAISON 1/01-More.Than.Meets.The.Eye.part.01.mkv",
        "SAISON 2/35. La Cible.mkv",
        "Le.Film.mkv",
    )
    rows, matches = {}, {}
    for i, original in enumerate(names):
        path = Path("/library/Transformers (1987)") / f"part{i + 1}.mkv"
        rows[path] = add_row(media, path, "Transformers" if i < 2 else "Le Film", season=None)
        matches[path] = (
            {"media": {"kind": "tv", "title": "Transformers", "year": 1984}},
            Path(original),
            "a" * 40,
        )
    apply(media, "default", rows, matches, threading.Event())
    actual = [
        json.loads(b) for (b,) in media.db.execute("SELECT body FROM media_items ORDER BY path")
    ]
    assert [(b["series"], b["season"], b["episode"]) for b in actual] == [
        ("Transformers", 1, 1),
        ("Transformers", 2, 35),
        ("", None, None),
    ]
    media.close()


def test_series_card_uses_known_genre_from_another_episode():
    rows = [
        {
            "id": str(i),
            "series": "Monty Python's Flying Circus",
            "oav": False,
            "title": "Episode",
            "season": 1,
            "episode": i,
            "genre": genre,
            "description": "",
        }
        for i, genre in enumerate(("", "Comédie"), start=1)
    ]
    assert MediaLibrary._series_cards(rows)[0]["genre"] == "Comédie"


def test_unregistered_episodes_reuse_only_the_siblings_verified_series_record(tmp_path):
    media = library(tmp_path)
    root = Path("/library/Monty Python's Flying Circus")
    show = root.name
    h = "a" * 40
    add_row(
        media,
        root / "Saison 03" / "S03E01.mp4",
        show,
        season=3,
        episode=1,
        tmdb_id="849",
        release_details=h,
        description="Specific episode synopsis",
    )
    path = root / "Saison 01" / "S01E01.mp4"
    add_row(media, path, show, season=1, episode=1)
    with media.db:
        media.db.execute(
            "INSERT INTO media_options VALUES (?,?)",
            (
                "c411-details:" + h,
                json.dumps(
                    dict(
                        type="tv",
                        id=849,
                        title=show,
                        genres=["Comédie"],
                        overview="Series synopsis",
                    )
                ),
            ),
        )
    reconcile(media, "default", SimpleNamespace(), [], threading.Event())
    b = json.loads(
        media.db.execute("SELECT body FROM media_items WHERE path=?", (str(path),)).fetchone()[0]
    )
    assert (b["genre"], b["description"], b["tmdb_id"]) == ("Comédie", "Series synopsis", "849")
    media.close()
