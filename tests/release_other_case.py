"""One native import source, its real downloaders and case-local metadata providers for L7."""

import json
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from tests.release_members import local_service
from tests.test_release_live import ENV, LIVE, Owner, sandbox
from tests.test_release_sandbox import load
from tests.test_release_upgrade_live import app_boot


@dataclass
class OtherCase:
    case: Path
    proof: Path
    owner: Owner
    url: str
    native: Any
    transmission: str  # IPs for sandbox.rpc and the standard release helpers
    seeder: str
    announce: str
    catalogue: str


@pytest.fixture
def other_case_factory(tmp_path):
    if not LIVE:
        pytest.skip("requires the isolated release sandbox")

    @contextmanager
    def open_case(app):
        assert app in {"lidarr", "readarr", "whisparr", "mylar", "kapowarr"}
        case = (
            Path(ENV["TL_REL_DATA"]).resolve()
            / "scenarios"
            / (tmp_path.parent.name + "-" + tmp_path.name + "-" + app)
        )
        proof = Path(ENV["TL_REL_EVIDENCE"]) / "other-apps" / case.name
        network = json.loads(sandbox.run("docker", "network", "inspect", sandbox.NETWORK))[0]
        assert network["Internal"] and network["Labels"]["tl.throwaway"] == "release-beta52"
        case.mkdir()
        proof.mkdir(parents=True)
        sandbox.prepare(case)
        sandbox.make_pki(case / "pki", other_apps=True)
        (case / "data/complete").mkdir(exist_ok=True)
        (case / "indexer/torrents").mkdir(exist_ok=True)
        (case / "indexer/releases.json").write_text("[]")
        announce = "http://tlrel-l7-tracker:6969/announce"
        with ExitStack() as stack:
            stack.enter_context(local_service(case, "tracker", prefix="l7"))
            seeder = stack.enter_context(local_service(case, "seeder", prefix="l7"))
            transmission = stack.enter_context(local_service(case, "transmission", prefix="l7"))
            stack.enter_context(local_service(case, "indexer", prefix="l7"))
            metadata = stack.enter_context(
                local_service(case, "catalogue", prefix="l7", other_apps=True)
            )
            native = stack.enter_context(load("release_other_apps").other_app(case, app))
            owner, url, image = stack.enter_context(
                app_boot(
                    case,
                    sandbox.IMAGE,
                    role="l7-tl",
                    hosts={
                        host: metadata
                        for host in (*sandbox.CATALOGUE_HOSTS, *sandbox.OTHER_APP_HOSTS)
                    },
                )
            )
            owner.post(
                "/api/setup/client",
                {"client": "transmission", "host": "http://tlrel-l7-transmission:9091"},
            )
            with load("release_failure_client").folder_sample(
                case, downloader="l7-transmission"
            ) as sample:
                mapped = owner.post(
                    "/api/setup/folder",
                    {
                        "purpose": "download",
                        "local": "/data/complete",
                        "client_path": "/downloads/complete",
                    },
                )
                assert (
                    mapped["verification"] == "existing-file"
                    and mapped["sample"]["local"] == sample
                )
            owner.post(
                "/api/setup/indexer",
                {"url": "http://tlrel-l7-indexer:9117/api", "api_key": sandbox.INDEXER_KEY},
            )
            for feature in ("files", "organisation", "ranger"):
                owner.post(f"/api/settings/features/{feature}", {"enabled": True})
            owner.post("/api/files/organisation/role", {"path": "/data/complete", "role": "prov"})
            (proof / "candidate.json").write_text(json.dumps({"image": image, "source": app}))
            yield OtherCase(
                case,
                proof,
                owner,
                url,
                native,
                transmission,
                seeder,
                announce,
                f"http://{metadata}:{sandbox.CONTROL_PORT}",
            )

    return open_case
