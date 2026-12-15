"""A real Whisparr v2 gives no StashDB or TPDB id through its API (#47): an episode carries only
Whisparr's own metadata id, `tvdbId`. The TPDB id is in Whisparr's database (`ExternalId`) and on
the metadata server Whisparr reads (api.whisparr.com, `/v3/site/<studio tvdbId>`). The import
reads the database when its config folder is given, else that server.

Shapes come from a real Whisparr 2.3 fed by its real metadata server: field names only, every
value here is invented."""

# ruff: noqa: F811
from __future__ import annotations

import sqlite3
from contextlib import closing

import httpx
import pytest

from tests.test_arr_import_whisparr import adult_follows, build, records, run
from tests.test_follows import world  # noqa: F401
from torrentlinker import net

STUDIO = 25001
SCENES = {9001: "510001", 9002: "510002", 9004: "510004"}  # Whisparr's id -> TPDB number
GUIDS = {9001: "0f0e0d0c-0b0a-4909-8807-060504030201", 9002: "1f1e1d1c-1b1a-4919-8817-161514131211"}


def site() -> dict:
    """What api.whisparr.com answers for one studio: the fields the import reads."""
    return {
        "ForeignId": STUDIO,
        "ForeignGuid": "2f2e2d2c-2b2a-4929-8827-262524232221",
        "Title": "Invented Studio",
        "Episodes": [
            {"ForeignId": tvdb, "ForeignGuid": GUIDS.get(tvdb, ""), "ExternalId": tpdb,
             "Type": "Scene", "Title": f"Scene {tvdb}"}
            for tvdb, tpdb in SCENES.items()
        ],
    }  # fmt: skip


@pytest.fixture
def real(request, monkeypatch):
    """The v2 fake, reshaped as a real Whisparr 2.3 answers, and the metadata server."""
    w = build(request, monkeypatch, 2)
    fake = w.whisparr
    fake.resources["series"][0]["tvdbId"] = STUDIO
    for episode, tvdb in zip(fake.resources["episode"], (9001, 9002, 9003, 9004), strict=True):
        for name in ("stashId", "tpdbId", "foreignId"):
            episode.pop(name, None)
        episode["tvdbId"] = tvdb
    fake.resources["importlistexclusion"] = []
    w.metadata = {"up": True, "asked": []}
    inner = net.client

    def client(**kw):
        wrapped = inner(**kw)

        def route(request: httpx.Request) -> httpx.Response:
            if request.url.host == "api.whisparr.com":
                w.metadata["asked"].append(request.url.path)
                if not w.metadata["up"]:
                    raise httpx.ConnectError("refused")
                if request.url.path == f"/v3/site/{STUDIO}" and request.method == "GET":
                    return httpx.Response(200, json=site())
                return httpx.Response(404)
            return wrapped._transport.handle_request(request)

        return httpx.Client(transport=httpx.MockTransport(route))

    monkeypatch.setattr(net, "client", client)
    yield w
    assert w.whisparr.unexpected == [], "Whisparr received a write nothing allowed"


def identities(w) -> dict[str, str]:
    return {k: v["tmdb"] for k, v in records(w).items()}


def test_without_its_database_the_scene_ids_come_from_whisparrs_metadata_server(real):
    result = run(real)
    assert result["status"] == "waiting"
    assert identities(real) == {"101": "tpdb:510001", "102": "tpdb:510002", "104": "tpdb:510004"}
    assert real.metadata["asked"] == [f"/v3/site/{STUDIO}"]  # once per studio
    assert set(adult_follows(real)) == {"510001", "510002", "510004"}


def test_the_dry_run_identifies_the_scenes_the_same_way(real):
    answer = real.browser.post("/api/arr/whisparr/preview")
    assert answer.status_code == 200, answer.text
    text = answer.text
    assert "tpdb:510001" in text and "tpdb:510002" in text


def test_with_its_config_folder_the_database_answers_and_the_server_is_not_asked(real, tmp_path):
    config = tmp_path / "whisparr-config"
    config.mkdir()
    (config / "config.xml").write_text("<Config></Config>")
    with closing(sqlite3.connect(config / "whisparr2.db")) as db:
        db.execute(
            "CREATE TABLE Episodes (Id INTEGER PRIMARY KEY, TvdbId INTEGER, ExternalId TEXT)"
        )
        db.executemany(
            "INSERT INTO Episodes (TvdbId, ExternalId) VALUES (?, ?)",
            [(9001, "610001"), (9002, "610002")],
        )
        db.commit()
    real.metadata["up"] = False
    result = run(real, config=str(config))
    assert result["status"] == "waiting"
    # Scene 104 is not in this database: the server is asked for it, and is down.
    assert identities(real) == {"101": "tpdb:610001", "102": "tpdb:610002"}


def test_a_config_folder_without_whisparrs_database_is_refused(real, tmp_path):
    answer = real.browser.post("/api/arr/whisparr/import", json={"config": str(tmp_path)})
    assert answer.status_code in (400, 422) and "database" in answer.text.lower()


def test_an_unreachable_metadata_server_leaves_the_scenes_conflicted(real):
    real.metadata["up"] = False
    result = run(real)
    assert result["status"] == "waiting"
    assert identities(real) == {}  # never matched by name
    assert result["reasons"]["conflicted"]["missing_stash_or_tpdb_id"] >= 3
