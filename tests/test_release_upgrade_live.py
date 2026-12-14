"""L1: boot the tagged release and the candidate twice on one synthetic configuration."""

from __future__ import annotations

import ipaddress
import json
import shutil
import time
from contextlib import contextmanager
from pathlib import Path

import pytest

from tests.release_evidence import release_screen
from tests.release_upgrade_state import media_receipts, snapshot
from tests.test_release_live import ENV, LIVE, Owner, listing, sandbox, torrents
from tests.test_release_sandbox import load
from torrentlinker.features import ACTING

data_fixture = load("release_upgrade_data")
pytestmark = pytest.mark.skipif(not LIVE, reason="requires the isolated release sandbox")

BASELINE = "torrentlinker:sandbox-beta51-c15c22d2fa7d1eabb1c01f5cffe128a7c6367ed8"
APP = "l1-app"
CLIENT = "l1-transmission"
OLD_RECEIPTS = {
    "migration-tracker-v1",
    "migration-library-index-facts-v7",
    "migration-catalogue-aliases-v1",
}
NEW_RECEIPTS = {
    "migration-flat-anime-v1",
    "migration-dated-collection-films-v1",
    "migration-library-numbered-film-parts-v1",
    "migration-catalogue-aliases-v2",
}
REPAIR = "migration-registered-media-v2:default"
PRESERVED = {"files", "organisation", "ranger", "disks"}


@contextmanager
def app_boot(case: Path, image: str, *, role: str = APP, hosts: dict[str, str] | None = None):
    command = sandbox.command("tl", case, instance=role)
    assert command.pop() == sandbox.IMAGE
    for name, address in (hosts or {}).items():
        assert name in (
            *sandbox.CATALOGUE_HOSTS,
            *sandbox.OTHER_APP_HOSTS,
            *sandbox.SUBTITLE_HOSTS,
            "c411.org",
        )
        assert (
            ipaddress.IPv4Address(address).is_private
            and not ipaddress.IPv4Address(address).is_loopback
        )
        command.extend(["--add-host", f"{name}:{address}"])

    expected = sandbox.run("docker", "image", "inspect", "-f", "{{.Id}}", image)
    identifier = sandbox.run(*command, "-e", "TL_WEB_MEMBERS=on", expected)
    try:
        inspection = json.loads(sandbox.run("docker", "inspect", identifier))[0]
        assert inspection["Image"] == expected
        assert inspection["Config"]["Labels"]["tl.throwaway"] == "release-beta52"
        assert set(inspection["NetworkSettings"]["Networks"]) == {sandbox.NETWORK}
        mounts = {m["Destination"]: Path(m["Source"]) for m in inspection["Mounts"]}
        assert mounts["/config"] == case / "tl/config" and mounts["/data"] == case / "data"
        assert {k: mounts[k] for k in ("/tmp", "/dev/shm")} == sandbox.runtime_mounts(case, "tl")
        sandbox.wait(["tl"], instances={"tl": role})
        url = f"http://{sandbox.ip(role)}:8787"
        owner = Owner(url)
        try:
            assert owner.get("/healthz")["status"] == "ok"
            assert owner.get("/api/setup")["members_enabled"]
            yield owner, url, expected
        finally:
            owner.http.close()
    finally:
        # Only the container created by this invocation is stopped. Its data mounts survive.
        sandbox.run("docker", "stop", identifier)
        sandbox.run("docker", "rm", identifier)


def write_json(path: Path, value) -> None:
    path.write_text(json.dumps(value, indent=2, sort_keys=True), encoding="utf-8")


def inspect_boot(owner, url, case, evidence, *, candidate):
    assert any(r["id"] == data_fixture.MEMBER for r in owner.get("/api/members")["members"])
    media = owner.get("/api/media", params={"q": data_fixture.TITLE, "kind": "video"})
    assert any(r["id"] == data_fixture.ITEM and r["available"] for r in media["rows"]), media
    features = {}
    cross_seed = owner.get("/api/indexers")["cross_seed"]
    if candidate:
        assert cross_seed["on_completion"] is False
        features = owner.get("/api/settings/features")
        for name in ACTING:
            assert features[name]["enabled"] == (name in PRESERVED), (name, features[name])
            assert features[name]["choice"] == (name in PRESERVED), (name, features[name])
        end = time.monotonic() + 100
        while REPAIR not in media_receipts(case / "tl/config") and time.monotonic() < end:
            time.sleep(1)
        assert REPAIR in media_receipts(case / "tl/config"), (
            "registered media repair did not finish"
        )

    # A real successful job produces a durable record and makes an empty/failed UI detectable.
    refresh = owner.job(owner.post("/api/jobs", {"kind": "refresh"})["id"])
    assert refresh["status"] == "completed", refresh
    jobs = owner.get("/api/jobs")
    assert jobs and all(j["status"] == "completed" for j in jobs), jobs

    def jobs_ready(page):
        with page.expect_response(
            lambda response: response.url == url + "/api/jobs" and response.status == 200
        ):
            page.locator("#jobs-refresh").click()
        cards = page.locator("#job-list .card.job p")
        cards.first.wait_for()
        assert all(text.startswith("Terminé") for text in cards.all_text_contents())

    release_screen(url, ENV["TL_REL_PASSWORD"], evidence / "jobs.png", "jobs", jobs_ready)
    return {
        "health": owner.get("/healthz"),
        "features": features,
        "cross_seed": cross_seed,
        "jobs": [{"id": j["id"], "kind": j["kind"], "status": j["status"]} for j in jobs],
        "http": owner.calls,
        "client": torrents(sandbox.ip(CLIENT), "status", "percentDone"),
        "files": listing(case / "data"),
    }


def test_beta51_configuration_survives_two_candidate_boots(tmp_path):
    base = Path(ENV["TL_REL_DATA"]).resolve()
    network = json.loads(sandbox.run("docker", "network", "inspect", sandbox.NETWORK))[0]
    assert network["Internal"] and network["Labels"]["tl.throwaway"] == "release-beta52"
    case = base / "scenarios" / tmp_path.parent.name
    case.mkdir(parents=True, exist_ok=False)
    proof = Path(ENV["TL_REL_EVIDENCE"]) / "upgrade" / case.name
    proof.mkdir(parents=True, exist_ok=False)
    sandbox.prepare(case)
    shutil.copyfile(base / "pki/bundle.pem", case / "pki/bundle.pem")
    data = case / "data"
    (data / "Movies").mkdir()
    config = case / "tl/config"
    identifier = sandbox.run(*sandbox.command("transmission", case, instance=CLIENT))
    try:
        sandbox.wait(["transmission"], instances={"transmission": CLIENT})
        with app_boot(case, BASELINE) as (owner, _, _):
            owner.post(
                "/api/setup/client",
                {"client": "transmission", "host": f"http://{sandbox.name(CLIENT)}:9091"},
            )
            owner.post(
                "/api/setup/folder",
                {
                    "purpose": "library",
                    "local": "/data/Movies",
                    "client_path": "",
                    "depth": 2,
                    "kind": "movie",
                },
            )
        data_fixture.seed(config, data)
        records, states, job_ids = [], [], set()
        for stage, image in (
            ("01-beta51", BASELINE),
            ("02-candidate", sandbox.IMAGE),
            ("03-restart", sandbox.IMAGE),
        ):
            folder = proof / stage
            folder.mkdir()
            with app_boot(case, image) as (owner, url, image_id):
                if image == BASELINE:
                    scan = owner.job(owner.post("/api/media/scan", {"client_id": "default"})["id"])
                    assert scan["status"] == "completed", scan
                observations = inspect_boot(owner, url, case, folder, candidate=image != BASELINE)
                observed_ids = {j["id"] for j in observations["jobs"]}
                assert job_ids <= observed_ids
                job_ids = observed_ids
                write_json(folder / "service.json", {"image": image_id, **observations})
            # No writers are running while database structure and historical values are compared.
            state = snapshot(config)
            record = data_fixture.verify(config, data)
            write_json(folder / "storage.json", {"migrations": state, "fixture": record})
            states.append(state)
            records.append(record)
            if image == BASELINE:
                settings = json.loads((config / "settings.json").read_text())
                assert "feature_choices" not in settings
                assert not settings["cross_seed"]["enabled"]
                assert OLD_RECEIPTS <= state["receipts"].keys()
                assert not (NEW_RECEIPTS | {REPAIR}) & state["receipts"].keys()
            else:
                receipts = state["receipts"]
                assert all(receipts[key][1] == "true" for key in NEW_RECEIPTS)
                assert receipts[REPAIR][1] == "0"
                for key, value in states[0]["receipts"].items():
                    assert receipts[key] == value, key
                assert records[-1] == records[0]
        assert states[1] == states[2], (
            "a second candidate boot replayed a migration or schema change"
        )
    finally:
        sandbox.run("docker", "rm", "-f", identifier)
