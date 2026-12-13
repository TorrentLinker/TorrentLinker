"""The Radarr used by L2 is private to the release sandbox."""

from __future__ import annotations

import sqlite3

from tests.test_release_sandbox import load, sandbox


def test_radarr_has_no_published_ports_and_only_sees_the_release_library(tmp_path):
    cmd = sandbox.command("radarr", tmp_path)
    assert cmd[cmd.index("--name") + 1] == "tlrel-radarr"
    assert cmd[cmd.index("--network") + 1] == sandbox.NETWORK
    assert sandbox.LABEL in cmd and "-p" not in cmd and "--publish" not in cmd
    assert f"{tmp_path}/config/radarr:/config" in cmd
    assert f"{tmp_path}/data:/data" in cmd


def test_seeding_the_missing_movie_twice_retains_one_monitored_film(tmp_path):
    fixture = load("release_radarr")
    db = tmp_path / "radarr.db"
    with sqlite3.connect(db) as conn:
        conn.executescript(
            "CREATE TABLE MovieMetadata(Id INTEGER PRIMARY KEY, TmdbId INTEGER UNIQUE,"
            " Title TEXT, Year INTEGER);"
            "CREATE TABLE Movies(Id INTEGER PRIMARY KEY, MovieMetadataId INTEGER UNIQUE,"
            " Path TEXT, Monitored INTEGER, MovieFileId INTEGER, QualityProfileId INTEGER);"
        )
    fixture.seed_movie(db, 3)
    fixture.seed_movie(db, 3)
    with sqlite3.connect(db) as conn:
        assert conn.execute(
            "SELECT Title, Year, TmdbId, Path, Monitored, MovieFileId, QualityProfileId"
            " FROM Movies JOIN MovieMetadata ON MovieMetadata.Id=Movies.MovieMetadataId"
        ).fetchall() == [("Nosferatu", 1922, 653, "/data/Movies/Nosferatu (1922)", 1, 0, 3)]
