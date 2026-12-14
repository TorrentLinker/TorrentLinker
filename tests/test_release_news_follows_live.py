"""L9: a verified Newznab film follow downloads the posted article through each native client."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from tests.release_evidence import release_screen
from tests.release_news_case import news_case  # noqa: F401
from tests.test_release_indexers_live import record
from tests.test_release_live import ENV, LIVE, torrents
from tests.test_release_sandbox import load
from torrentlinker.release_score.estimate import estimate
from torrentlinker.release_score.service import score

pytestmark = pytest.mark.skipif(not LIVE, reason="requires the isolated release sandbox")


@pytest.mark.parametrize("kind", ["sabnzbd", "nzbget"])
def test_a_film_follow_downloads_its_newznab_release_from_inn(news_case, kind):  # noqa: F811
    case = news_case
    owner = case.owner
    posted = case.posted
    row = case.release
    with load("release_news_clients").downloader(
        case.case, kind, case.news.host, case.news.port
    ) as client:
        client_id = client.register(owner, category="movies")
        assert not torrents(case.native)
        assert not list((case.case / "data").rglob(posted.filename))
        made = owner.post("/api/follows", {"tmdb": row["tmdb"], "auto": False})
        follow = owner.post(f"/api/follows/{made['id']}/search")
        found = follow["found"]
        assert follow["state"] == "found" and found["verified"]
        assert (found["protocol"], found["indexer"], found["seeders"]) == (
            "usenet",
            case.indexer,
            0,
        )
        assert (found["name"], found["size"]) == (row["name"], posted.size)
        preferences = owner.get("/api/settings")["release_score"]
        catalogue = load("release_tmdb").Catalogue()
        film = catalogue.film_details(catalogue.film(int(row["tmdb"])), "fr")
        facts = {
            "title": follow["title"],
            "year": follow["year"],
            "runtime": film["runtime"],
            "kind": "movie",
        }
        standard = score(estimate(row["name"], row["size"], facts), preferences)
        assert isinstance(found["score"], int)
        assert (found["score"], found["color"]) == (standard["score"], standard["color"])
        assert not client.api.jobs()
        owner.post(f"/api/follows/{made['id']}/validate")
        [sent] = [r for r in owner.get("/api/follows")["follows"] if r["id"] == made["id"]]
        assert sent["state"] == "sent"
        receipt = sent["sent"]["usenet"]
        assert (receipt["client_id"], receipt["category"]) == (client_id, "movies")
        history = client.completed(receipt["job_id"])
        assert history["name"] == row["name"] and history["bytes"] > 0
        assert Path(history["path"]).is_relative_to("/downloads/complete")
        destination = client.local_path(history["path"])
        files = [destination] if destination.is_file() else list(destination.rglob(posted.filename))
        [file] = files
        assert file.name == posted.filename
        assert file.stat().st_size == posted.size
        digest = hashlib.sha256(file.read_bytes()).hexdigest()
        assert digest == posted.sha256
        transfers = [
            r
            for line in (case.case / "indexer/http.jsonl").read_text().splitlines()
            if (r := json.loads(line))["operation"] == "download"
        ]
        [transfer] = transfers
        assert transfer["source"] == "usenet"
        assert transfer["path"].split("?")[0] == f"/usenet/dl/{row['guid']}.nzb"
        assert owner.get("/api/queue") == [] and not torrents(case.native)
        record(
            case.proof,
            f"{kind}-follow",
            {
                "selected": {
                    k: found[k]
                    for k in (
                        "name",
                        "indexer",
                        "protocol",
                        "verified",
                        "score",
                        "color",
                        "seeders",
                    )
                },
                "threshold": preferences["threshold"],
                "score_criteria": standard["criteria"],
                "descriptor_get": transfer["path"].split("?")[0],
                "nzb_sha256": hashlib.sha256(posted.nzb).hexdigest(),
                "client_version": client.api.check(),
                "submission": {k: receipt[k] for k in ("client_id", "job_id", "category")},
                "history": history,
                "downloaded_file": str(file.relative_to(case.case / "data")),
                "file_bytes": file.stat().st_size,
                "sha256": digest,
                "torrent_jobs": 0,
            },
        )

        def ready(page):
            feeds = page.frame_locator("#feeds-frame")
            feeds.get_by_role("tab", name="Suivis", exact=True).click()
            feeds.locator("#follows-body tbody tr").filter(has_text=follow["title"]).wait_for()

        release_screen(
            case.url, ENV["TL_REL_PASSWORD"], case.proof / f"{kind}-suivi.png", "feeds", ready
        )
