"""One monitored, missing film in the release sandbox's real Radarr for scenario L2.

Run release_sandbox.py up radarr, then release_sandbox.py seed-radarr. The
database seed substitutes only for Radarr's internet metadata lookup. Both
download-client setup and takeover use the real application's APIs.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import arr_sandbox
import httpx
import release_sandbox as sandbox


def seed_movie(db: Path, profile_id: int) -> None:
    film = sandbox.release_media.FILM
    title, year = str(film["title"]), int(str(film["year"]))
    with sqlite3.connect(f"file:{db}?mode=rw", uri=True) as conn:
        meta = conn.execute(
            "SELECT Id FROM MovieMetadata WHERE TmdbId=?", (film["tmdb"],)
        ).fetchone()
        meta_id = (
            meta[0]
            if meta
            else arr_sandbox.insert(
                conn,
                "MovieMetadata",
                TmdbId=film["tmdb"],
                ImdbId=film["imdb"],
                Title=title,
                CleanTitle=title.lower(),
                SortTitle=title.lower(),
                OriginalTitle=title,
                OriginalLanguage=1,
                Status=3,
                Runtime=90,
                Year=year,
                Images="[]",
                Recommendations="[]",
            )
        )
        if not conn.execute("SELECT 1 FROM Movies WHERE MovieMetadataId=?", (meta_id,)).fetchone():
            arr_sandbox.insert(
                conn,
                "Movies",
                MovieMetadataId=meta_id,
                Path=f"/data/Movies/{title} ({year})",
                Monitored=1,
                MovieFileId=0,
                QualityProfileId=profile_id,
                MinimumAvailability=0,
                Tags="[]",
                Added=arr_sandbox.NOW,
            )


def seed_radarr(base: Path, *, role: str = "radarr", downloader: str = "transmission") -> None:
    if sandbox.name(role) not in sandbox.containers():
        raise SystemExit("Start the release sandbox Radarr before seeding it")
    mount = sandbox.run(
        "docker",
        "inspect",
        "-f",
        '{{range .Mounts}}{{if eq .Destination "/config"}}{{.Source}}{{end}}{{end}}',
        sandbox.name(role),
    )
    if Path(mount) != sandbox.folders(base)["radarr"].resolve():
        raise SystemExit("Radarr's config does not belong to this sandbox")
    key = arr_sandbox.api_key(base, "radarr")
    if not key:
        raise SystemExit("Radarr has not created its sandbox API key")
    (sandbox.folders(base)["data"] / "Movies").mkdir(exist_ok=True)
    with httpx.Client(
        base_url=f"http://{sandbox.ip(role)}:7878/api/v3/",
        headers={"X-Api-Key": key},
        trust_env=False,
        timeout=30,
    ) as api:
        roots = api.get("rootfolder").raise_for_status().json()
        if not any(r["path"] == "/data/Movies" for r in roots):
            api.post("rootfolder", json={"path": "/data/Movies"}).raise_for_status()
        clients = api.get("downloadclient").raise_for_status().json()
        client = next((c for c in clients if c["name"] == "Release Transmission"), None)
        if client is None:
            schemas = api.get("downloadclient/schema").raise_for_status().json()
            client = next(c for c in schemas if c["implementation"] == "Transmission")
            fields = {f["name"]: f for f in client["fields"]}
            fields["host"]["value"] = sandbox.name(downloader)
            fields["movieCategory"]["value"] = "release-movies"
            api.post(
                "downloadclient", json={**client, "name": "Release Transmission", "enable": True}
            ).raise_for_status()
        elif not client["enable"]:
            api.put(
                f"downloadclient/{client['id']}", json={**client, "enable": True}
            ).raise_for_status()
        profiles = api.get("qualityprofile").raise_for_status().json()
        profile = next(p for p in profiles if p["name"] == "Any")
    sandbox.run("docker", "stop", sandbox.name(role))
    try:
        seed_movie(Path(mount) / "radarr.db", int(profile["id"]))
    finally:
        sandbox.run("docker", "start", sandbox.name(role))
        sandbox.wait(["radarr"], instances={"radarr": role})
