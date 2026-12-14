"""An isolated native Radarr library and Transmission client for the L12 file checks."""

import json
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path

import pytest

from tests.release_members import local_service
from tests.test_release_live import ENV, LIVE, Owner, sandbox
from tests.test_release_sandbox import load
from tests.test_release_upgrade_live import app_boot

BOARD = "/api/files/organisation"


@dataclass
class FilesCase:
    case: Path
    proof: Path
    owner: Owner
    url: str
    native: str
    announce: str
    client: str = "default"


@pytest.fixture
def files_case(tmp_path):
    if not LIVE:
        pytest.skip("requires the isolated release sandbox")
    base = Path(ENV["TL_REL_DATA"]).resolve()
    case = base / "scenarios" / (tmp_path.parent.name + "-" + tmp_path.name)
    case.mkdir()
    proof = Path(ENV["TL_REL_EVIDENCE"]) / "files" / case.name
    proof.mkdir(parents=True)
    network = json.loads(sandbox.run("docker", "network", "inspect", sandbox.NETWORK))[0]
    assert network["Internal"] and network["Labels"]["tl.throwaway"] == "release-beta52"
    sandbox.prepare(case)
    sandbox.make_pki(case / "pki")
    for folder in ("complete", "Movies", "Archive"):
        (case / "data" / folder).mkdir(exist_ok=True)
    (case / "indexer/releases.json").write_text("[]")
    with ExitStack() as stack:
        stack.enter_context(local_service(case, "tracker", prefix="l12"))
        native = stack.enter_context(local_service(case, "transmission", prefix="l12"))
        stack.enter_context(local_service(case, "radarr", prefix="l12"))
        radarr = load("release_radarr")
        radarr.seed_radarr(case, role="l12-radarr", downloader="l12-transmission")
        stack.enter_context(local_service(case, "indexer", prefix="l12"))
        catalogue = stack.enter_context(local_service(case, "catalogue", prefix="l12"))
        owner, url, image = stack.enter_context(
            app_boot(
                case,
                sandbox.IMAGE,
                role="l12-tl",
                hosts={name: catalogue for name in sandbox.CATALOGUE_HOSTS},
            )
        )
        owner.post(
            "/api/setup/client",
            {"client": "transmission", "host": "http://tlrel-l12-transmission:9091"},
        )
        with load("release_failure_client").folder_sample(
            case, downloader="l12-transmission"
        ) as sample:
            mapped = owner.post(
                "/api/setup/folder",
                {
                    "purpose": "download",
                    "local": "/data/complete",
                    "client_path": "/downloads/complete",
                },
            )
            assert mapped["verification"] == "existing-file" and mapped["sample"]["local"] == sample
        owner.post(
            "/api/setup/indexer",
            {"url": "http://tlrel-l12-indexer:9117/api", "api_key": sandbox.INDEXER_KEY},
        )
        for feature in ("files", "organisation", "ranger"):
            owner.post(f"/api/settings/features/{feature}", {"enabled": True})
        for folder in ("Movies", "Archive"):
            owner.post(
                "/api/setup/folder",
                {"purpose": "library", "local": f"/data/{folder}", "kind": "movie", "depth": 2},
            )
            owner.post(BOARD + "/role", {"path": f"/data/{folder}", "role": "lib", "kind": "films"})
        owner.post(BOARD + "/role", {"path": "/data/complete", "role": "prov"})
        owner.post(BOARD + "/link", {"path": "/data/complete", "to": "/data/Archive"})
        owner.post(
            "/api/arr/radarr/connect",
            {
                "url": "http://tlrel-l12-radarr:7878",
                "api_key": radarr.arr_sandbox.api_key(case, "radarr"),
            },
        )
        (proof / "candidate.json").write_text(
            json.dumps(
                {
                    "image": image,
                    "managed_root": "/data/Movies",
                    "independent_library": "/data/Archive",
                }
            )
        )
        yield FilesCase(case, proof, owner, url, native, "http://tlrel-l12-tracker:6969/announce")
