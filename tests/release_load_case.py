"""A local player, native Radarr library and paginated catalogue for L19 latency checks."""

import json
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from tests.release_members import local_service
from tests.release_playback import LONG_MOVIE, MOVIE, generate
from tests.test_release_live import ENV, LIVE, Owner, sandbox
from tests.test_release_sandbox import load
from tests.test_release_upgrade_live import app_boot


@dataclass
class LoadCase:
    case: Path
    proof: Path
    owner: Owner
    url: str
    movie: dict
    long_movie: dict
    catalogue: Any
    importing: Any


@pytest.fixture
def load_case(tmp_path):
    if not LIVE:
        pytest.skip("requires the isolated release sandbox")
    from tests.release_catalogue_load import CatalogueLoad, seed_catalogue

    base = Path(ENV["TL_REL_DATA"]).resolve()
    case = base / "scenarios" / (tmp_path.parent.name + "-" + tmp_path.name)
    case.mkdir()
    proof = Path(ENV["TL_REL_EVIDENCE"]) / "responsiveness" / case.name
    proof.mkdir(parents=True)
    network = json.loads(sandbox.run("docker", "network", "inspect", sandbox.NETWORK))[0]
    assert network["Internal"] and network["Labels"]["tl.throwaway"] == "release-beta52"
    sandbox.prepare(case)
    sandbox.make_pki(case / "pki")
    (case / "data/complete").mkdir(exist_ok=True)
    media_files = generate(case / "data", direct_seconds=165)
    seed_catalogue(case)
    with ExitStack() as stack:
        stack.enter_context(local_service(case, "transmission", prefix="l19"))
        stack.enter_context(local_service(case, "radarr", prefix="l19"))
        stack.enter_context(local_service(case, "indexer", prefix="l19"))
        metadata = stack.enter_context(local_service(case, "catalogue", prefix="l19"))
        owner, url, image = stack.enter_context(
            app_boot(
                case,
                sandbox.IMAGE,
                role="l19-tl",
                hosts={k: metadata for k in sandbox.CATALOGUE_HOSTS},
            )
        )
        owner.post(
            "/api/setup/client",
            {"client": "transmission", "host": "http://tlrel-l19-transmission:9091"},
        )
        with load("release_failure_client").folder_sample(
            case, downloader="l19-transmission"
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
            "/api/setup/folder",
            {"purpose": "library", "local": "/data/Movies", "kind": "movie", "depth": 2},
        )
        owner.post(
            "/api/setup/indexer",
            {"url": "http://tlrel-l19-indexer:9117/api", "api_key": sandbox.INDEXER_KEY},
        )
        for feature in ("files", "organisation", "ranger"):
            owner.post(f"/api/settings/features/{feature}", {"enabled": True})
        owner.post(
            "/api/files/organisation/role", {"path": "/data/Movies", "role": "lib", "kind": "films"}
        )
        scan = owner.job(owner.post("/api/media/scan", {"client_id": "default"})["id"])
        assert scan["status"] == "completed"
        films = owner.get(
            "/api/media", params={"client_id": "default", "kind": "video", "view": "films"}
        )["rows"]
        movies = {
            r["title"]: {**r, "path": str(Path("/data/Movies") / r["release"])} for r in films
        }
        assert all(
            movies[t]["available"] and movies[t]["release"] == media_files[t].name
            for t in (MOVIE, LONG_MOVIE)
        )
        importing = load("release_import_load").prepare_radarr(
            case, "l19-radarr", "l19-transmission", owner
        )
        catalogue = CatalogueLoad(case, owner)
        (proof / "candidate.json").write_text(json.dumps({"image": image, "scan": scan["status"]}))
        yield LoadCase(
            case, proof, owner, url, movies[MOVIE], movies[LONG_MOVIE], catalogue, importing
        )
