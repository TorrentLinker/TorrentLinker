"""A real Whisparr v2 gives no StashDB or TPDB id through its API (#47): an episode carries only
Whisparr's own metadata id, `tvdbId`. Only the metadata server Whisparr reads
(api.whisparr.com, `/v3/site/<studio tvdbId>`) gives TPDB's id: a scene's `ForeignGuid`, as a
real TPDB lookup confirmed. Its numeric `ExternalId`, also in Whisparr's database, is not TPDB's id
and is never used.

Shapes come from a real Whisparr 2.3 fed by its real metadata server: field names only, every
value here is invented."""

# ruff: noqa: F811
from __future__ import annotations

import httpx
import pytest

from tests.test_arr_import_whisparr import adult_follows, build, records, run
from tests.test_follows import world  # noqa: F401
from torrentlinker import net

STUDIO = 25001
SCENES = {9001: "510001", 9002: "510002", 9004: "510004"}  # Whisparr's id -> ExternalId
GUIDS = {  # Whisparr's id -> TPDB's id
    9001: "0f0e0d0c-0b0a-4909-8807-060504030201",
    9002: "1f1e1d1c-1b1a-4919-8817-161514131211",
    9004: "3f3e3d3c-3b3a-4939-8837-363534333231",
}

GUIDS_SERVED: dict[int, str] = {}  # what the server gives; a test may drop one


def site() -> dict:
    """What api.whisparr.com answers for one studio: the fields the import reads."""
    return {
        "ForeignId": STUDIO,
        "ForeignGuid": "2f2e2d2c-2b2a-4929-8827-262524232221",
        "Title": "Invented Studio",
        "Episodes": [
            {"ForeignId": tvdb, "ForeignGuid": GUIDS_SERVED.get(tvdb, ""), "ExternalId": ext,
             "Type": "Scene", "Title": f"Scene {tvdb}"}
            for tvdb, ext in SCENES.items()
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
    GUIDS_SERVED.clear()
    GUIDS_SERVED.update(GUIDS)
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


def test_the_scene_ids_are_tpdbs_ids_from_whisparrs_metadata_server(real):
    result = run(real)
    assert result["status"] == "waiting"
    assert identities(real) == {
        "101": f"tpdb:{GUIDS[9001]}", "102": f"tpdb:{GUIDS[9002]}", "104": f"tpdb:{GUIDS[9004]}",
    }  # fmt: skip
    assert real.metadata["asked"] == [f"/v3/site/{STUDIO}"]  # once per studio
    assert set(adult_follows(real)) == {GUIDS[9001], GUIDS[9002], GUIDS[9004]}


def test_the_dry_run_identifies_the_scenes_the_same_way(real):
    answer = real.browser.post("/api/arr/whisparr/preview")
    assert answer.status_code == 200, answer.text
    assert f"tpdb:{GUIDS[9001]}" in answer.text and f"tpdb:{GUIDS[9002]}" in answer.text


def test_a_scenes_numeric_external_id_is_never_taken_for_its_tpdb_id(real):
    del GUIDS_SERVED[9004]
    result = run(real)
    assert result["status"] == "waiting"
    assert "104" not in identities(real)
    assert not any(v.endswith("510004") for v in identities(real).values())


def test_an_unreachable_metadata_server_leaves_the_scenes_conflicted(real):
    real.metadata["up"] = False
    result = run(real)
    assert result["status"] == "waiting"
    assert identities(real) == {}  # never matched by name
    assert result["reasons"]["conflicted"]["missing_stash_or_tpdb_id"] >= 3
