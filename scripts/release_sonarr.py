"""Seed L3's real Sonarr with the invented series from the local TMDb fixture."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import arr_sandbox
import release_arr
import release_tmdb

# A single download client feeds two library roots.
ROOTS = {90001: "/data/TV", 90003: "/data/Kids TV"}


def seed_series(db: Path, profile_id: int) -> None:
    catalogue = release_tmdb.Catalogue()
    with sqlite3.connect(f"file:{db}?mode=rw", uri=True) as conn:
        for tmdb, root in ROOTS.items():
            show = catalogue.show(tmdb)
            assert show is not None
            _, title, date, _, tvdb, _, _ = show
            seasons = [
                {"seasonNumber": s["season_number"], "monitored": s["season_number"] == 1}
                for s in catalogue.seasons(show)
            ]
            existing = conn.execute("SELECT Id FROM Series WHERE TvdbId=?", (tvdb,)).fetchone()
            if existing:
                series = existing[0]
            else:
                series = arr_sandbox.series_row(
                    conn, "sonarr", f"{root}/{title}", title, tvdb, tmdb
                )
                conn.execute(
                    "UPDATE Series SET Seasons=?, QualityProfileId=?, Year=? WHERE Id=?",
                    (json.dumps(seasons), profile_id, int(date[:4]), series),
                )
            for season in seasons:
                number = season["seasonNumber"]
                details = catalogue.season_details(show, number, "en-US")
                assert details is not None
                for ep in details["episodes"]:
                    n = ep["episode_number"]
                    if conn.execute(
                        "SELECT 1 FROM Episodes WHERE SeriesId=? AND SeasonNumber=?"
                        " AND EpisodeNumber=?",
                        (series, number, n),
                    ).fetchone():
                        continue
                    arr_sandbox.insert(
                        conn,
                        "Episodes",
                        SeriesId=series,
                        SeasonNumber=number,
                        EpisodeNumber=n,
                        Title=ep["name"],
                        Monitored=int(season["monitored"]),
                        EpisodeFileId=0,
                        Runtime=ep["runtime"],
                        UnverifiedSceneNumbering=0,
                        AirDate=ep["air_date"],
                        AirDateUtc=f"{ep['air_date']}T00:00:00Z",
                    )


def seed_sonarr(base: Path, *, role: str = "sonarr", downloader: str = "transmission") -> None:
    release_arr.seed_instance(
        base,
        "sonarr",
        role,
        downloader,
        ROOTS.values(),
        "tvCategory",
        "release-series",
        seed_series,
    )
