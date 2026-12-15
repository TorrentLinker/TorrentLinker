"""#14 story 25: a Radarr import cut by a real restart resumes where it stopped.

Run only with the seeded release sandbox (the L2 Radarr scenario). Radarr is paused so the
import hangs while it reads it; TorrentLinker's container is then killed, as a power cut
would, and started again. The next Import click must carry on with the same run, and a
further click must change nothing.
"""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path

import httpx
import pytest

from tests.test_release_live import ENV, FILM, LIVE, Owner, sandbox
from tests.test_release_radarr_live import INSTANCES, radarr, scenario  # noqa: F401

pytestmark = pytest.mark.skipif(not LIVE, reason="requires the seeded release sandbox")


def connect(owner: Owner, key: str) -> None:
    owner.post(
        "/api/setup/client", {"client": "transmission", "host": "http://tlrel-l2-transmission:9091"}
    )
    owner.post(
        "/api/setup/folder",
        {"local": "/data/complete", "client_path": "/downloads/complete", "purpose": "download"},
    )
    owner.post(
        "/api/setup/folder",
        {"local": "/data/Movies", "client_path": "", "purpose": "library", "kind": "movie"},
    )
    owner.post("/api/arr/radarr/connect", {"url": "http://tlrel-l2-radarr:7878", "api_key": key})


def test_an_import_cut_by_a_restart_resumes_the_same_run(scenario):  # noqa: F811
    case, _old, _better = scenario
    proof = Path(ENV["TL_REL_EVIDENCE"]) / "arr-resume" / case.parent.name
    proof.mkdir(parents=True, exist_ok=True)
    tl, old_app = sandbox.name(INSTANCES["tl"]), sandbox.name(INSTANCES["radarr"])
    app = f"http://{sandbox.ip(INSTANCES['tl'])}:8787"
    owner = Owner(app)
    connect(owner, radarr.arr_sandbox.api_key(case, "radarr"))
    assert owner.get("/api/arr/radarr/import").get("status") in (None, "")

    answers: list[object] = []

    def click() -> None:
        try:
            with httpx.Client(
                base_url=app, trust_env=False, timeout=60, cookies=owner.http.cookies
            ) as http:
                answers.append(
                    http.post(
                        "/api/arr/radarr/import", json={}, headers={"X-TorrentLinker": "1"}
                    ).status_code
                )
        except httpx.HTTPError as error:  # the server dies under the request
            answers.append(type(error).__name__)

    sandbox.run("docker", "pause", old_app)
    paused = True
    try:
        clicked = threading.Thread(target=click, daemon=True)
        clicked.start()
        end = time.monotonic() + 10
        cut = None
        while time.monotonic() < end and cut is None:
            state = owner.get("/api/arr/radarr/import")
            if state.get("status") == "running":
                cut = state
            else:
                time.sleep(0.2)
        assert cut is not None, "the import never started"
        sandbox.run("docker", "kill", tl)  # a power cut while it reads Radarr
        clicked.join(30)
        sandbox.run("docker", "unpause", old_app)
        paused = False
    finally:
        if paused:
            sandbox.run("docker", "unpause", old_app)
    sandbox.run("docker", "start", tl)
    sandbox.wait(["tl"], instances={"tl": INSTANCES["tl"]})
    app = f"http://{sandbox.ip(INSTANCES['tl'])}:8787"
    owner = Owner(app)

    left = owner.get("/api/arr/radarr/import")
    assert left["run_id"] == cut["run_id"] and left["status"] in ("running", "interrupted"), left
    resumed = owner.post("/api/arr/radarr/import")
    assert resumed["run_id"] == cut["run_id"] and resumed["status"] == "waiting", resumed
    follows = [f for f in owner.get("/api/follows")["follows"] if f["tmdb"] == FILM["tmdb"]]
    assert len(follows) == 1 and follows[0]["held_source"] == "radarr", follows

    again = owner.post("/api/arr/radarr/import")
    assert again["records"]["created"] == 0, again
    assert [f["id"] for f in owner.get("/api/follows")["follows"] if f["tmdb"] == FILM["tmdb"]] == [
        follows[0]["id"]
    ]
    (proof / "resume.json").write_text(
        json.dumps(
            {
                "cut": cut,
                "click_during_cut": answers,
                "after_restart": left,
                "resumed": resumed,
                "again": again,
                "follows": follows,
            },
            indent=2,
        )
    )
