"""One monitored, missing film in the release sandbox's real Radarr for scenario L2.

Run release_sandbox.py up radarr, then release_sandbox.py seed-radarr. The
database seed substitutes only for Radarr's internet metadata lookup. Both
download-client setup and takeover use the real application's APIs.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import arr_sandbox
import release_arr
import release_sandbox as sandbox


def seed_movie(db: Path, profile_id: int) -> None:
    film = sandbox.release_media.FILM
    title, year = str(film["title"]), int(str(film["year"]))
    with sqlite3.connect(f"file:{db}?mode=rw", uri=True) as conn:
        meta = conn.execute(
            "SELECT Id FROM MovieMetadata WHERE TmdbId=?", (film["tmdb"],)
        ).fetchone()
        meta_id = (
            meta[0]
            if meta
            else arr_sandbox.insert(
                conn,
                "MovieMetadata",
                TmdbId=film["tmdb"],
                ImdbId=film["imdb"],
                Title=title,
                CleanTitle=title.lower(),
                SortTitle=title.lower(),
                OriginalTitle=title,
                OriginalLanguage=1,
                Status=3,
                Runtime=90,
                Year=year,
                Images="[]",
                Recommendations="[]",
            )
        )
        if not conn.execute("SELECT 1 FROM Movies WHERE MovieMetadataId=?", (meta_id,)).fetchone():
            arr_sandbox.insert(
                conn,
                "Movies",
                MovieMetadataId=meta_id,
                Path=f"/data/Movies/{title} ({year})",
                Monitored=1,
                MovieFileId=0,
                QualityProfileId=profile_id,
                MinimumAvailability=0,
                Tags="[]",
                Added=arr_sandbox.NOW,
            )


def seed_radarr(base: Path, *, role: str = "radarr", downloader: str = "transmission") -> None:
    release_arr.seed_instance(
        base,
        "radarr",
        role,
        downloader,
        ("/data/Movies",),
        "movieCategory",
        "release-movies",
        seed_movie,
    )
