"""A copied picture with converted sound stays in sync wherever playback starts (#45).

The picture of a `sound` stream is copied, so it can only begin at a keyframe. The fixture is
an HEVC film with keyframes 10 s apart, a white flash and a beep at the same film time (13 s).
A stream started between keyframes must show the flash and play the beep together, at the film
time the stream reports as its real start plus their stream time."""

import shutil
import subprocess
from pathlib import Path

import pytest

from torrentlinker.media_conversion import (
    SOUND,
    PlaybackChoice,
    keyframe_at_or_before,
    playback_facts,
    within,
)

MARK = 13.0  # film time of the flash and the beep
KEYFRAMES = 10  # seconds between keyframes


@pytest.fixture(scope="module")
def film(tmp_path_factory) -> Path:
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg or not shutil.which("ffprobe"):
        pytest.skip("FFmpeg is needed for the sync fixture")
    if (
        "libx265"
        not in subprocess.run(
            [ffmpeg, "-hide_banner", "-encoders"], capture_output=True, text=True
        ).stdout
    ):
        pytest.skip("FFmpeg without libx265")
    path = tmp_path_factory.mktemp("sync") / "film.mkv"
    subprocess.run(
        [
            ffmpeg,
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            f"color=black:s=320x240:r=25:d=24,drawbox=c=white:t=fill:"
            f"enable='between(t,{MARK},{MARK + 0.039})'",
            "-f",
            "lavfi",
            "-i",
            f"aevalsrc='if(between(t,{MARK},{MARK + 0.1}),0.8*sin(2*PI*1000*t),0)'"
            ":s=48000:c=stereo:d=24",
            "-c:v",
            "libx265",
            "-pix_fmt",
            "yuv420p10le",
            "-x265-params",
            f"keyint={25 * KEYFRAMES}:min-keyint={25 * KEYFRAMES}:scenecut=0:log-level=error",
            "-c:a",
            "eac3",
            str(path),
        ],
        check=True,
    )
    return path


def first(path: Path, kind: str) -> float:
    """Stream time of the first bright picture or loud sound in a converted stream."""
    if kind == "video":
        graph, tag, loud = f"movie={path},signalstats", "lavfi.signalstats.YAVG", 128.0
    else:
        graph, tag, loud = f"amovie={path},astats=metadata=1:reset=1", None, -20.0
        tag = "lavfi.astats.Overall.RMS_level"
    rows = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            graph,
            "-show_entries",
            f"frame=pts_time:frame_tags={tag}",
            "-of",
            "csv=p=0",
        ],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split()
    for row in rows:
        when, value = (row.split(",") + [""])[:2]
        if value and value not in {"-inf", "inf", "nan"} and float(value) > loud:
            return float(when)
    raise AssertionError(f"No mark found in the {kind} of the stream")


def test_the_keyframe_at_or_before_a_position_is_found(film):
    assert keyframe_at_or_before(film, 0) == 0
    assert keyframe_at_or_before(film, 3.2) == pytest.approx(0, abs=0.002)
    assert keyframe_at_or_before(film, 12.5) == pytest.approx(KEYFRAMES, abs=0.002)
    assert keyframe_at_or_before(film, KEYFRAMES) == pytest.approx(KEYFRAMES, abs=0.002)
    assert keyframe_at_or_before(film, 23.9) == pytest.approx(2 * KEYFRAMES, abs=0.002)


def test_only_a_copied_picture_moves_its_start_to_a_keyframe(film):
    aligned = PlaybackChoice(SOUND, 12.5).aligned(film)
    # The stream begins at the keyframe's decoding time, a few frames before it is shown.
    assert KEYFRAMES - 0.3 < aligned.start <= KEYFRAMES
    assert aligned.seek is not None and KEYFRAMES < aligned.seek < KEYFRAMES + 0.2
    assert PlaybackChoice("720", 12.5).aligned(film) == PlaybackChoice("720", 12.5)
    assert PlaybackChoice(SOUND, 0).aligned(film).start == 0


@pytest.mark.parametrize("asked", [12.5, 11.0, KEYFRAMES])
def test_a_sound_stream_started_between_keyframes_keeps_picture_and_sound_together(
    film, tmp_path, asked
):
    facts = within(playback_facts(film), None)
    assert facts["sound"]
    choice = PlaybackChoice(SOUND, asked).aligned(film)
    out = tmp_path / "stream.mp4"
    with out.open("wb") as sink:
        subprocess.run(choice.command(film, facts), stdout=sink, check=True, timeout=120)
    picture, sound = first(out, "video"), first(out, "audio")
    # One frame of picture, plus the AAC encoder's own priming, is the tolerance.
    assert picture == pytest.approx(sound, abs=0.06)
    assert choice.start + picture == pytest.approx(MARK, abs=0.06)


def test_a_position_outside_the_film_is_left_for_the_choice_to_refuse(film):
    late = PlaybackChoice(SOUND, 30.0)
    assert late.aligned(film, duration=24.0) == late
    with pytest.raises(ValueError):
        late.aligned(film, duration=24.0).command(film, within(playback_facts(film), None))


def test_the_stream_says_where_it_begins(film, tmp_path):
    from fastapi.testclient import TestClient

    from tests.test_media_api import login, media_app, scan

    app, root = media_app(tmp_path)
    (root / "Sync.2024.mkv").write_bytes(film.read_bytes())
    with TestClient(app) as browser:
        login(browser)
        scan(browser)
        row = browser.get("/api/media?kind=video").json()["rows"][0]
        endpoint = f"/api/media/items/{row['id']}/playback/stream"
        ids = iter(["sync-sound", "sync-sound-0", "sync-720"])
        for quality, asked, begins in [
            ("sound", 12.5, None),
            ("sound", 0, 0.0),
            ("720", 12.5, 12.5),
        ]:
            with browser.stream(
                "GET",
                endpoint,
                params={"quality": quality, "start": asked, "playback_id": next(ids)},
            ) as response:
                assert response.status_code == 200
                found = float(response.headers["x-stream-start"])
            if begins is None:
                assert KEYFRAMES - 0.3 < found <= KEYFRAMES
            else:
                assert found == begins
