"""L19: import a bounded inventory from a native, isolated Radarr and observe committed films."""

from __future__ import annotations

import os
import sqlite3
import threading
import time
from contextlib import closing
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path

import arr_sandbox
import httpx
import release_arr
import release_radarr
import release_sandbox as sandbox
from release_completion_client import checked

FIRST_ID = 910_000_000


def seed_titles(db: Path, profile: int, *, count: int) -> None:
    with closing(sqlite3.connect(db.as_uri() + "?mode=rw", uri=True)) as conn, conn:
        assert conn.execute("SELECT COUNT(*) FROM Movies").fetchone()[0] == 0
        for n in range(count):
            release_radarr.add_movie(
                conn,
                profile,
                {
                    "tmdb": FIRST_ID + n,
                    "imdb": f"tt{FIRST_ID + n}",
                    "year": 2000 + n % 25,
                    "title": f"L19 Radarr film {n + 1:04d}",
                },
            )


@dataclass
class ImportLoad:
    database: Path
    url: str
    native: dict[str, int]  # The Radarr API's actual TMDb/movie id pairs.
    cookies: httpx.Cookies = field(repr=False)

    @property
    def count(self) -> int:
        return len(self.native)

    def progress(self) -> int:
        """A separate SQLite reader sees only titles the importer has actually committed."""
        with closing(sqlite3.connect(self.database.as_uri() + "?mode=ro", uri=True)) as conn:
            return conn.execute(
                "SELECT COUNT(*) FROM arr_record WHERE source='radarr' AND kind='movie' "
                "AND tmdb BETWEEN ? AND ?",
                (str(FIRST_ID), str(FIRST_ID + self.count - 1)),
            ).fetchone()[0]

    def _checked_pass(self, http: httpx.Client, first_run: str) -> dict:
        start = time.monotonic_ns()
        response = http.post("/api/arr/radarr/import", json={})
        finish = time.monotonic_ns()
        response.raise_for_status()
        journal = response.json()
        assert journal["source"] == "radarr" and journal["status"] == "waiting", journal.get(
            "error"
        )
        assert journal["reasons"]["imported"]["wanted_film"] == self.count
        run = journal["run_id"]
        # These synthetic titles stay monitored and missing throughout the measurement. Each
        # subsequent import rereads native Radarr and commits its new run ID on every match.
        expected = {"created": 0, "updated": 0, "unchanged": 0}
        expected["unchanged" if first_run else "created"] = self.count
        assert journal["records"] == expected, journal["records"]
        original = first_run or run
        with closing(sqlite3.connect(self.database.as_uri() + "?mode=ro", uri=True)) as conn:
            rows = conn.execute(
                "SELECT a.tmdb, a.source_id, f.held_by FROM arr_record a "
                "JOIN follow f ON a.follow=f.id AND a.tmdb=f.tmdb "
                "WHERE a.source='radarr' AND a.kind='movie' AND a.created_run=? AND a.run=?",
                (original, run),
            ).fetchall()
        assert len(rows) == self.count and {who for _, _, who in rows} == {f"radarr:{original}"}
        assert {tmdb: int(identifier) for tmdb, identifier, _ in rows} == self.native
        return {
            "run_id": run,
            "start_ns": start,
            "finish_ns": finish,
            "records": journal["records"],
            "persisted": len(rows),
        }

    def run(self, stop: threading.Event) -> dict:
        if self.progress() != 0:
            raise RuntimeError("The L19 films have already been imported")
        windows: list[dict] = []
        seen = set()
        deadline = time.monotonic() + 240
        with httpx.Client(
            base_url=self.url,
            cookies=self.cookies,
            headers={"X-TorrentLinker": "1"},
            trust_env=False,
            timeout=httpx.Timeout(240, connect=5),
        ) as http:
            while not windows or not stop.is_set():
                if time.monotonic() >= deadline or len(windows) >= 1024:
                    raise RuntimeError(
                        "Reached the L19 import workload limit before its stop event"
                    )
                result = self._checked_pass(http, windows[0]["run_id"] if windows else "")
                assert result["run_id"] not in seen
                seen.add(result["run_id"])
                windows.append(result)
        return {
            "run_id": windows[0]["run_id"],
            "count": self.count,
            "native_count": len(self.native),
            "held_follows": windows[-1]["persisted"],
            "status": "waiting",
            "start_ns": windows[0]["start_ns"],
            "finish_ns": windows[-1]["finish_ns"],
            "windows": windows,
        }


def prepare_radarr(
    case: Path, radarr_role: str, transmission_role: str, owner, count: int = 256
) -> ImportLoad:
    case = case.resolve(strict=True)
    if (
        case.parent != Path(os.environ["TL_REL_DATA"]).resolve() / "scenarios"
        or (radarr_role, transmission_role) != ("l19-radarr", "l19-transmission")
        or not 1 <= count <= 1024
    ):
        raise ValueError("Expected bounded films and an isolated L19 release case")
    dirs = sandbox.folders(case)
    for role, mounts in [
        (radarr_role, {"/config": dirs["radarr"], "/data": dirs["data"]}),
        (transmission_role, {"/config": dirs["transmission"], "/downloads": dirs["data"]}),
        ("l19-tl", {"/config": dirs["tl"], "/data": dirs["data"]}),
    ]:
        checked(sandbox.name(role), role, mounts)
    url = f"http://{sandbox.ip('l19-tl')}:8787"
    if str(owner.http.base_url).rstrip("/") != url:
        raise ValueError("Expected the authenticated owner of this L19 case")
    release_arr.seed_instance(
        case,
        "radarr",
        radarr_role,
        transmission_role,
        ("/data/Movies",),
        "movieCategory",
        "release-movies",
        partial(seed_titles, count=count),
    )
    key = arr_sandbox.api_key(case, "radarr")
    with httpx.Client(
        base_url=f"http://{sandbox.ip(radarr_role)}:7878/api/v3/",
        headers={"X-Api-Key": key},
        trust_env=False,
        timeout=30,
    ) as api:
        rows = api.get("movie").raise_for_status().json()
        native = {str(r["tmdbId"]): r["id"] for r in rows}
        assert len(rows) == count and set(native) == {str(FIRST_ID + n) for n in range(count)}
        assert all(r["monitored"] and not r["hasFile"] for r in rows)
    owner.post(
        "/api/arr/radarr/connect",
        {"url": f"http://{sandbox.name(radarr_role)}:7878", "api_key": key},
    )
    load = ImportLoad(dirs["tl"] / "feeds.sqlite", url, native, httpx.Cookies(owner.http.cookies))
    assert load.progress() == 0
    return load
