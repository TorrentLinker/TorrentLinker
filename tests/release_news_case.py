"""An isolated Newznab catalogue with one real news article for L9 downloads."""

import hashlib
import json
from contextlib import ExitStack
from dataclasses import dataclass
from email.utils import formatdate
from pathlib import Path
from typing import Any

import pytest

from tests.release_members import local_service
from tests.test_release_live import ENV, LIVE, TMDB_KEY, Owner, sandbox
from tests.test_release_sandbox import load
from tests.test_release_upgrade_live import app_boot


@dataclass
class NewsCase:
    case: Path
    proof: Path
    owner: Owner
    url: str
    native: str
    indexer: str
    news: Any
    posted: Any
    release: dict


def publish_news(case, news):
    name = "Nosferatu.1922.MULTi.1080p.WEB-DL.H264-L9"
    video = sandbox.release_media.video(case / "articles" / (name + ".mkv"), seconds=5)
    posted = news.post_file(video)
    assert posted.size == video.stat().st_size
    assert posted.sha256 == hashlib.sha256(video.read_bytes()).hexdigest()
    guid = hashlib.sha256(posted.message_id.encode()).hexdigest()[:32]
    row = {
        "name": name,
        "category": 2040,
        "guid": guid,
        "tmdb": "653",
        "imdb": "tt0013442",
        "size": posted.size,
        "pubdate": formatdate(usegmt=True),
    }
    directory = case / "indexer/usenet"
    (directory / "nzbs").mkdir(parents=True, exist_ok=True)
    (directory / "nzbs" / (guid + ".nzb")).write_bytes(posted.nzb)
    (directory / "releases.json").write_text(json.dumps([row]))
    return posted, row


def configure(owner, case):
    owner.post(
        "/api/setup/client", {"client": "transmission", "host": "http://tlrel-l9-transmission:9091"}
    )
    with load("release_failure_client").folder_sample(case, downloader="l9-transmission") as sample:
        folder = owner.post(
            "/api/setup/folder",
            {
                "purpose": "download",
                "local": "/data/complete",
                "client_path": "/downloads/complete",
            },
        )
        assert folder["verification"] == "existing-file" and folder["sample"]["local"] == sample
    for name, kind in (("Movies", "movie"), ("TV", "series")):
        owner.post(
            "/api/setup/folder", {"purpose": "library", "local": f"/data/{name}", "kind": kind}
        )
    settings = owner.get("/api/settings")
    client = settings["connections"]["client"]
    owner.post(
        "/api/settings/connections",
        {
            "value": {
                "client": {k: client[k] for k in ("client", "name", "host", "username")},
                "indexer": {
                    "url": "http://tlrel-l9-indexer:9117/api",
                    "api_key": sandbox.INDEXER_KEY,
                },
                "tmdb_api_key": TMDB_KEY,
                "proxy": {"address": "", "username": "", "torrent_client": False},
            }
        },
    )
    owner.post(
        "/api/settings/release_score", {"value": {**settings["release_score"], "threshold": 0}}
    )
    indexer = owner.post(
        "/api/indexers",
        {
            "name": "Harbour Newznab",
            "protocol": "usenet",
            "url": "http://tlrel-l9-indexer:9117/usenet/api",
            "api_key": sandbox.INDEXER_KEY,
        },
    )
    assert owner.post(f"/api/indexers/{indexer['id']}/test")["ok"]
    return indexer["id"]


@pytest.fixture
def news_case(tmp_path):
    if not LIVE:
        pytest.skip("requires the isolated release sandbox")
    base = Path(ENV["TL_REL_DATA"]).resolve()
    case = base / "scenarios" / (tmp_path.parent.name + "-" + tmp_path.name)
    case.mkdir()
    proof = Path(ENV["TL_REL_EVIDENCE"]) / "usenet" / case.name
    proof.mkdir(parents=True)
    network = json.loads(sandbox.run("docker", "network", "inspect", sandbox.NETWORK))[0]
    assert network["Internal"] and network["Labels"]["tl.throwaway"] == "release-beta52"
    sandbox.prepare(case)
    sandbox.make_pki(case / "pki")
    for folder in ("Movies", "TV", "complete"):
        (case / "data" / folder).mkdir(exist_ok=True)
    (case / "indexer/releases.json").write_text("[]")
    with ExitStack() as stack:
        native = stack.enter_context(local_service(case, "transmission", prefix="l9"))
        news = stack.enter_context(load("release_inn").news_server(case))
        posted, row = publish_news(case, news)
        stack.enter_context(local_service(case, "indexer", prefix="l9"))
        catalogue = stack.enter_context(local_service(case, "catalogue", prefix="l9"))
        owner, url, image = stack.enter_context(
            app_boot(
                case,
                sandbox.IMAGE,
                role="l9-tl",
                hosts={name: catalogue for name in sandbox.CATALOGUE_HOSTS},
            )
        )
        indexer = configure(owner, case)
        (proof / "article.json").write_text(
            json.dumps(
                {
                    "image": image,
                    "threshold": 0,
                    "message_id": posted.message_id,
                    "article_bytes": posted.article_bytes,
                    "file_bytes": posted.size,
                    "sha256": posted.sha256,
                    "nzb_sha256": hashlib.sha256(posted.nzb).hexdigest(),
                },
                indent=2,
            )
        )
        yield NewsCase(case, proof, owner, url, native, indexer, news, posted, row)
