"""Generated playback library on a fresh instance of the release candidate."""

from __future__ import annotations

import json
import os
import shutil
from dataclasses import dataclass
from pathlib import Path

import pytest

from tests.test_release_live import ENV, LIVE, Owner, sandbox
from tests.test_release_sandbox import load
from tests.test_release_upgrade_live import app_boot

media = load("release_media")
MOVIE = "Night Walk"
SERIES = "The Lighthouse Keepers"
LONG_MOVIE = "Breakwater"
BOOK = "Beacon Journal"


@dataclass
class Playback:
    case: Path
    proof: Path
    owner: Owner
    url: str
    client: str
    episodes: list[dict]
    movie: dict
    long_movie: dict
    book: dict


def generate(data: Path, *, direct_seconds: int = 60) -> dict[str, Path]:
    movies = data / "Movies"
    tv = data / "TV"
    books = data / "Audiobooks"
    for folder in (movies, tv, books):
        folder.mkdir()
    files = {
        MOVIE: movies / f"{MOVIE} (2024).webm",
        LONG_MOVIE: movies / f"{LONG_MOVIE} (2024).mkv",
        BOOK: books / f"{BOOK}.m4b",
    }
    durations = {files[MOVIE]: direct_seconds}
    for episode, seconds in enumerate((4, 15), start=1):
        name = f"{SERIES} S01E{episode:02d}"
        files[name] = tv / f"{name}.webm"
        durations[files[name]] = seconds
    for path, seconds in durations.items():
        media.ffmpeg(
            "-f", "lavfi", "-i", f"testsrc2=size=320x180:rate=12:duration={seconds}",
            "-f", "lavfi", "-i", f"sine=frequency=330:duration={seconds}",
            "-c:v", "libvpx", "-deadline", "realtime", "-cpu-used", "8",
            "-threads", "2", "-b:v", "220k", "-c:a", "libopus", str(path),
        )  # fmt: skip
    files[MOVIE].with_suffix(".en.srt").write_text(
        "1\n00:00:00,000 --> 00:00:59,000\nNight falls over the harbour.\n", encoding="utf-8"
    )
    # PCM asks the player to copy the H.264 picture and convert its sound to AAC over MSE.
    # The encoded picture exceeds a small Chromium video quota before two minutes elapse.
    media.ffmpeg(
        "-f", "lavfi", "-i", "testsrc2=size=480x270:rate=24:duration=165",
        "-f", "lavfi", "-i", "sine=frequency=440:duration=165",
        "-c:v", "libx264", "-threads", "2", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
        "-g", "24", "-b:v", "1600k", "-minrate", "1600k", "-maxrate", "1600k",
        "-bufsize", "1600k", "-x264-params", "nal-hrd=cbr", "-c:a", "pcm_s16le",
        str(files[LONG_MOVIE]),
    )  # fmt: skip
    media.ffmpeg(
        "-f", "lavfi", "-i", "sine=frequency=220:duration=90",
        "-metadata", f"title={BOOK}", "-metadata", f"album={BOOK}", "-metadata",
        "artist=Harbour Reader", "-metadata", "genre=Audiobook", "-c:a", "aac",
        "-f", "ipod", str(files[BOOK]),
    )  # fmt: skip
    return files


@pytest.fixture(scope="module")
def playback(request, tmp_path_factory):
    if not LIVE or os.getenv("TL_WEB_BROWSER") != "1":
        pytest.skip("requires Chromium and the isolated release sandbox")
    network = json.loads(sandbox.run("docker", "network", "inspect", sandbox.NETWORK))[0]
    assert network["Internal"] and network["Labels"]["tl.throwaway"] == "release-beta52"
    base = Path(ENV["TL_REL_DATA"]).resolve()
    case = (
        base
        / "scenarios"
        / f"{tmp_path_factory.getbasetemp().name}-{request.module.__name__.split('.')[-1]}"
    )
    case.mkdir()
    proof = Path(ENV["TL_REL_EVIDENCE"]) / "playback" / case.name
    proof.mkdir(parents=True)
    sandbox.prepare(case)
    shutil.copyfile(base / "pki/bundle.pem", case / "pki/bundle.pem")
    data = case / "data"
    files = generate(data)
    client = "default"
    with app_boot(case, sandbox.IMAGE, role="l16-tl") as (owner, url, image):
        owner.post(
            "/api/setup/client", {"client": "transmission", "host": ENV["TL_REL_CLIENT_FOR_TL"]}
        )
        for folder, kind in (("Movies", "movie"), ("TV", "series"), ("Audiobooks", "audiobook")):
            owner.post(
                "/api/setup/folder",
                {
                    "purpose": "library",
                    "local": f"/data/{folder}",
                    "kind": kind,
                    "depth": 2,
                    "client_path": "",
                },
            )
        job = owner.job(owner.post("/api/media/scan", {"client_id": client})["id"])
        assert job["status"] == "completed", job

        def rows(kind, view):
            return owner.get(
                "/api/media", params={"client_id": client, "kind": kind, "view": view}
            )["rows"]

        def with_path(row, title):
            assert row["id"] and row["available"] and row["release"] == files[title].name, row
            return {**row, "path": str(Path("/data") / files[title].relative_to(data))}

        films = rows("video", "films")
        movie = with_path(next(r for r in films if r["title"] == MOVIE), MOVIE)
        long_movie = with_path(next(r for r in films if r["title"] == LONG_MOVIE), LONG_MOVIE)
        (series,) = rows("video", "series")
        assert series["series"] == SERIES
        details = owner.get(
            f"/api/media/items/{series['id']}", params={"client_id": client, "indexed": "true"}
        )
        episodes = [with_path(r, f"{SERIES} S01E{r['episode']:02d}") for r in details["episodes"]]
        assert [r["episode"] for r in episodes] == [1, 2]
        (audio,) = rows("audiobook", "all")
        assert audio["title"] == BOOK and audio["duration"] >= 89
        book = with_path(audio, BOOK)
        (proof / "candidate.json").write_text(json.dumps({"image": image, "scan": job["status"]}))
        yield Playback(case, proof, owner, url, client, episodes, movie, long_movie, book)
