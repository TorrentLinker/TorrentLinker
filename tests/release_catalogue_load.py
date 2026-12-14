"""L19: a full, changing Torznab catalogue for measuring the release candidate under load."""

from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from tests.test_release_completion_live import sql
from tests.test_release_live import Owner, until
from tests.test_release_sonarr_live import publish
from torrentlinker.catalogue import PAGE
from torrentlinker.catalogue_sync import SNAPSHOT_NAME, snapshot_rows
from torrentlinker.store import FeedState, Store
from torrentlinker.trackers import DEFAULT_TRACKER

# Each top-level category in the sandbox indexer's real caps contains one of these leaves.
CATEGORIES = {2000: 2040, 3000: 3040, 5000: 5040, 7000: 7020}
PER_ROOT = 5120  # 52 requests per root, paced by the candidate’s normal API budget.
SNAPSHOT_HASH = hashlib.sha1(b"L19 offline catalogue seed").hexdigest()


def release(category: int, number: int) -> dict:
    name = f"Harbour.Collection.{category}.Volume.{number:04d}"
    return {
        "name": name,
        "category": category,
        "infohash": hashlib.sha1(name.encode()).hexdigest(),
        "size": 20_000_000 + category * number,
        "seeders": 1 + number % 91,
    }


def seed_catalogue(case: Path) -> None:
    """Import one synthetic offline row with its completed snapshot marker before app startup."""
    now = time.time()
    snapshot = {
        "stored": 1,
        "hash": [SNAPSHOT_HASH],
        "title": ["Harbour Archive. Offline Reference"],
        "sizeBytes": [45678],
        "seeders": [1],
        "category": [7020],
    }
    store = Store(case / "tl/config/catalogue.sqlite")
    try:
        assert store.catalogue_size() == 0
        store.save_catalogue(snapshot_rows(snapshot, now))
        store.save_feed_state(FeedState(SNAPSHOT_NAME, updated_at=now, count=1))
    finally:
        store._db.close()
    publish(
        case,
        [
            release(category, number)
            for category in CATEGORIES.values()
            for number in range(PER_ROOT)
        ],
    )


class CatalogueLoad:
    def __init__(self, case: Path, owner: Owner):
        self.case = case
        self.owner = owner
        self.job_id = ""
        self.started = 0.0
        self.added = release(CATEGORIES[7000], PER_ROOT)

    def start(self) -> str:
        """Submit a normal whole-catalogue job. Publish one new release during its first root."""
        assert not self.job_id
        setup = self.owner.get("/api/setup")
        assert setup["indexer_url"] == "http://tlrel-l19-indexer:9117/api"
        self.started = time.time()
        self.job_id = self.owner.post("/api/jobs", {"kind": "catalogue"})["id"]
        until(self.progress, "The catalogue job did not read its first local Torznab page", 25)
        before = self.pages()
        assert {category for category, _ in before} == {2000}
        path = self.case / "indexer/releases.json"
        rows = json.loads(path.read_text())
        assert len(rows) == PER_ROOT * len(CATEGORIES)
        publish(self.case, [*rows, self.added])
        return self.job_id

    def pages(self) -> list[tuple[int, int]]:
        path = self.case / "indexer/http.jsonl"
        pages: list[tuple[int, int]] = []
        if not path.exists():
            return pages
        for line in path.read_bytes().splitlines(keepends=True):
            if not line.endswith(b"\n"):
                continue
            entry = json.loads(line)
            if (
                entry["time"] < self.started
                or entry["source"] != "default"
                or entry["operation"] != "search"
                or entry["status"] != 200
            ):
                continue
            query = parse_qs(urlsplit(entry["path"]).query)
            if query.get("limit") == [str(PAGE)] and not query.get("q") and "cat" in query:
                pages.append((int(query["cat"][0]), int(query.get("offset", ["0"])[0])))
        return pages

    def progress(self) -> int:
        """Count distinct full-crawl pages the local Torznab server actually served."""
        return len(set(self.pages()))

    def finish(self) -> dict:
        job = self.owner.job(self.job_id, seconds=180)
        assert job["status"] == "completed", (job["status"], job.get("error"))
        result = job["result"]
        total = len(CATEGORIES) * PER_ROOT + 2  # initial snapshot and a newly published release
        assert result["count"] == total and result["snapshot_imported_at"]
        assert not result["paused"] and not result["limited_categories"]
        pages = self.pages()
        offsets = {
            root: [offset for category, offset in pages if category == root] for root in CATEGORIES
        }
        for category_offsets in offsets.values():
            assert category_offsets == list(range(0, PER_ROOT, PAGE)), category_offsets
        crawls = sql(
            self.case,
            "catalogue.sqlite",
            "SELECT category, next_offset, complete, limited FROM catalogue_crawl "
            "WHERE tracker=? ORDER BY category",
            (DEFAULT_TRACKER,),
        )
        assert crawls == [(root, 0, 1, 0) for root in CATEGORIES], crawls
        found = sql(
            self.case,
            "catalogue.sqlite",
            "SELECT infohash, title, source FROM catalogue "
            "WHERE tracker=? AND infohash IN (?,?) ORDER BY source",
            (DEFAULT_TRACKER, SNAPSHOT_HASH, self.added["infohash"]),
        )
        assert found == [
            (self.added["infohash"], self.added["name"], "indexer"),
            (SNAPSHOT_HASH, "Harbour Archive. Offline Reference", SNAPSHOT_NAME),
        ], found
        return {
            "job_id": self.job_id,
            "status": job["status"],
            "total_rows": total,
            "snapshot_rows": 1,
            "initial_live_rows": PER_ROOT * len(CATEGORIES),
            "published_during_crawl": self.added["infohash"],
            "full_pages_and_final_short_pages": len(pages),
            "offsets_by_root": offsets,
            "completed_roots": list(CATEGORIES),
        }
