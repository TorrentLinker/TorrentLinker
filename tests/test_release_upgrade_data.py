"""L1 must detect lost records even if the candidate starts healthy."""

from __future__ import annotations

import sqlite3

import pytest

from tests.test_release_sandbox import load
from torrentlinker.web.app import create_app

fixture = load("release_upgrade_data")


def test_upgrade_landmarks_cover_the_member_data_draft_and_media_on_disk(tmp_path):
    directory, data = tmp_path / "config", tmp_path / "data"
    data.mkdir()
    create_app(
        directory,
        roots=(data,),
        password="local-l1-test-password",
        members_enabled=True,
        monitor_verifications=False,
    )
    fixture.seed(directory, data)
    baseline = fixture.verify(directory, data)
    assert baseline["library"]["path"] == fixture.LIBRARY_PATH
    assert baseline["media_progress"][0] == baseline["member"][0] == baseline["follow"][0]
    assert baseline["draft"]["payload"]["path"] == fixture.LIBRARY_PATH
    film = data / fixture.MOVIE
    film.write_bytes(b"x" * film.stat().st_size)
    assert fixture.verify(directory, data)["library"]["sha256"] != baseline["library"]["sha256"]
    with sqlite3.connect(directory / "accounts.sqlite") as db:
        db.execute("DELETE FROM series_follow WHERE account=?", (fixture.MEMBER,))
    with pytest.raises(AssertionError):
        fixture.verify(directory, data)
