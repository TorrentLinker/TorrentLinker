"""Generate the episodes and season pack for the Sonarr release scenario."""

from __future__ import annotations

from pathlib import Path
from uuid import uuid4

import release_media


def build(case: Path) -> dict[str, dict]:
    """Build seeder payloads and metainfo. The test controls when each release appears."""
    torrents = case / "indexer/torrents"
    torrents.mkdir(parents=True, exist_ok=True)
    titles = {
        "main": ("The.Lighthouse.Keepers", "90001", "7000001"),
        "kids": ("Harbour.Lights", "90003", "7000003"),
    }
    run = uuid4().hex
    releases = {}
    for key, series, season, episodes in (
        ("old", "main", 1, (1,)),
        ("new_episode", "main", 1, (2,)),
        ("special", "main", 0, (1,)),
        ("kids", "kids", 1, (1,)),
        ("pack", "main", 1, (1, 2, 3)),
    ):
        title, tmdb, tvdb = titles[series]
        season_code = f"S{season:02d}"
        pack = len(episodes) > 1
        quality = "MULTi.1080p.BluRay.x264" if pack else "720p.WEB.x264"
        code = season_code if pack else f"{season_code}E{episodes[0]:02d}"
        name = f"{title}.{code}.{quality}-L3"
        folder = case / "seeder/complete" / name
        files = []
        for episode in episodes:
            episode_name = f"{title}.{season_code}E{episode:02d}.{quality}-L3.mkv"
            release_media.video(
                folder / episode_name,
                hue=episode + (10 if pack else 0),
                seconds=65,
                size="1920x1080" if pack else "1280x720",
            )
            files.append(episode_name)
        # Keep each run's torrents unique without changing episode identifiers.
        metadata = f"{name}.nfo"
        (folder / metadata).write_text(run)
        files.append(metadata)
        metainfo, infohash = release_media.make_torrent(folder)
        (torrents / f"{infohash}.torrent").write_bytes(metainfo)
        releases[key] = {
            "name": name,
            "tmdb": tmdb,
            "tvdb": tvdb,
            "category": release_media.SERIES,
            "seeders": 1,
            "size": sum((folder / f).stat().st_size for f in files),
            "infohash": infohash,
            "files": files,
        }
    return releases
