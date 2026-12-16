"""Bounded, cancellable compatible playback. Original files are read, never changed.

Both hosts resolve an authorized library item before calling this module. No caller
can pass FFmpeg switches, output paths or network URLs. Output stays in a pipe.
"""

from __future__ import annotations

import functools
import io
import json
import math
import os
import re
import shutil
import subprocess
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from torrentlinker.media_hardware import VideoDevice
from torrentlinker.media_tracks import language

SOURCE = "source"
# The picture copied as it is, only the sound converted: for a film whose AC-3, DTS or TrueHD
# a device cannot play. Only H.264 and HEVC can be copied into the stream the browser reads.
SOUND = "sound"
# FFmpeg starts reading 3/23 s before -ss when a picture has reordered frames: asking just past a
# keyframe lands on that keyframe whether or not the film has them.
KEYFRAME_MARGIN = 0.135
PRESETS = {
    "360": (640, 360, 500, 64),
    "480": (854, 480, 900, 96),
    "720": (1280, 720, 1800, 128),
    "1080": (1920, 1080, 4000, 192),
}


def inspect(path: Path) -> dict[str, Any]:
    executable = shutil.which("ffprobe")
    if not executable or not shutil.which("ffmpeg"):
        return {"available": False, "qualities": ["original"], "audio": []}
    try:
        result = subprocess.run(
            [
                executable,
                "-v",
                "error",
                "-protocol_whitelist",
                "file,pipe",
                "-show_streams",
                "-show_format",
                "-of",
                "json",
                str(path),
            ],
            capture_output=True,
            timeout=15,
            check=True,
        )
        data = json.loads(result.stdout)
        video = next(s for s in data["streams"] if s.get("codec_type") == "video")
        duration = float(data["format"].get("duration", 0))
        if not math.isfinite(duration) or not 0 < duration <= 86400:
            raise ValueError
        audio: list[dict[str, Any]] = []
        for stream in data["streams"]:
            if stream.get("codec_type") != "audio":
                continue
            tags = stream.get("tags", {})
            lang = language(str(tags.get("language", "")))
            audio.append(
                {
                    "id": len(audio),
                    "codec": str(stream.get("codec_name") or ""),
                    "language": lang,
                    "label": str(tags.get("title") or lang or f"Audio {len(audio) + 1}")[:100],
                }
            )
        return {
            "available": True,
            "qualities": ["original", *PRESETS],
            "audio": audio,
            "duration": duration,
            "rotated": any(entry.get("rotation") for entry in video.get("side_data_list", ()))
            or str(video.get("tags", {}).get("rotate", "0")) not in ("0", "0.0", ""),
            "width": int(video.get("width", 0)),
            "height": int(video.get("height", 0)),
            "hdr": video.get("color_transfer") in {"smpte2084", "arib-std-b67"},
            "video_codec": str(video.get("codec_name") or ""),
            "bit_depth": _bit_depth(video),
            "container": _container(str(data["format"].get("format_name") or ""), path),
            "sound": video.get("codec_name") in {"h264", "hevc"},
        }
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, StopIteration):
        raise ValueError("Cannot inspect this video for compatible playback.") from None


@functools.lru_cache(maxsize=256)
def _playback_facts(path: Path, dev: int, ino: int, modified: int, changed: int, size: int):
    return inspect(path)


def playback_facts(path: Path):
    stat = path.stat()
    return _playback_facts(
        path, stat.st_dev, stat.st_ino, stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size
    )


def _bit_depth(video: dict[str, Any]) -> int:
    """Bits per colour sample: 10 for HDR and many HEVC releases, which fewer devices decode."""
    # yuv420p10le, and the hardware layouts p010le / p016le.
    found = re.search(r"p(\d{2})(?:le|be)$|^p0(\d{2})", str(video.get("pix_fmt") or ""))
    if found:
        return int(found.group(1) or found.group(2))
    raw = str(video.get("bits_per_raw_sample") or "")
    return int(raw) if raw.isdigit() else 8


def _container(format_name: str, path: Path) -> str:
    """The container as a browser names it: FFprobe calls Matroska and WebM alike."""
    names = format_name.split(",")
    if "matroska" in names:
        return "webm" if path.suffix.lower() == ".webm" else "matroska"
    if "mp4" in names or "mov" in names:
        return "mp4"
    return names[0]


def original_height(path: Path) -> int | None:
    """The file's own height; None when FFmpeg cannot establish the limit."""
    try:
        facts = playback_facts(path)
    except (OSError, ValueError):
        return None
    return int(facts["height"]) if facts.get("available") and facts.get("height") else None


def within(facts: dict[str, Any], limit: int | None) -> dict[str, Any]:
    """The playback facts of a Member limited to this height: no quality above it, and the
    original file only when it fits."""
    if limit is None:
        return facts
    height = int(facts.get("height") or 0)
    fits = [q for q in facts["qualities"] if q != "original" and int(q) <= limit]
    if facts.get("available") and 0 < height <= limit:
        fits.insert(0, "original")
    sound = bool(facts.get("sound")) and 0 < height <= limit
    return {**facts, "qualities": fits, "sound": sound}


def _seconds(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _keyframe(path: Path, start: float) -> tuple[float, float] | None:
    """The last picture keyframe at or before `start`, and where a stream copied from it begins:
    its decoding time, earlier than its display time when frames are reordered. Film times.
    None when FFprobe cannot tell within two minutes before `start`."""
    executable = shutil.which("ffprobe")
    if not executable:
        return None

    def probe(*options: str) -> dict[str, Any]:
        result = subprocess.run(
            [executable, "-v", "error", *options, "-of", "json", str(path)],
            capture_output=True,
            text=True,
            timeout=60,
            check=True,
        )
        return json.loads(result.stdout or "{}")

    try:
        origin = (
            _seconds(
                probe("-show_entries", "format=start_time").get("format", {}).get("start_time")
            )
            or 0.0
        )
        for window in (25.0, 120.0):
            packets = probe(
                "-select_streams",
                "v:0",
                "-read_intervals",
                f"{origin + max(0.0, start - window):.6f}%{origin + start + 1:.6f}",
                "-show_entries",
                "packet=pts_time,dts_time,flags",
            ).get("packets", [])
            found: tuple[float, float] | None = None
            for packet in packets:
                shown = _seconds(packet.get("pts_time"))
                if shown is None or "K" not in str(packet.get("flags", "")):
                    continue
                shown -= origin
                if shown <= start + 0.05 and (found is None or shown > found[0]):
                    decoded = _seconds(packet.get("dts_time"))
                    found = (shown, shown if decoded is None else min(shown, decoded - origin))
            if found:
                return max(0.0, found[0]), max(0.0, found[1])
    except (OSError, subprocess.SubprocessError, ValueError, AttributeError):
        return None
    return None


def keyframe_at_or_before(path: Path, start: float) -> float:
    """Film time of the last picture keyframe at or before `start` (0 when unknown)."""
    if start <= 0:
        return 0.0
    found = _keyframe(path, start)
    return found[0] if found else 0.0


@dataclass(frozen=True)
class PlaybackChoice:
    quality: str  # a preset, or "source": the film's own resolution
    start: float = 0
    audio: int = 0
    limit: int | None = None  # a Member's tallest playback, in pixels of height
    # Where FFmpeg is asked to read from, when it differs from where the stream begins.
    seek: float | None = None

    def aligned(self, path: Path, duration: float | None = None) -> PlaybackChoice:
        """A copied picture can only begin at a keyframe. Start its sound there too, so both play
        together, and make `start` where the stream begins (at or before the asked position).
        A position outside the film is left for `command` to refuse."""
        if (
            self.quality != SOUND
            or not math.isfinite(self.start)
            or self.start <= 0
            or (duration is not None and self.start >= duration)
        ):
            return self
        found = _keyframe(path, self.start)
        if found is None:
            return self  # unknown keyframes: read from the asked position, as before
        keyframe, begins = found
        if keyframe <= 0:
            return replace(self, start=0.0, seek=0.0)
        return replace(self, start=begins, seek=keyframe + KEYFRAME_MARGIN)

    def command(
        self, path: Path, facts: dict[str, Any], device: VideoDevice | None = None
    ) -> list[str]:
        if (
            (self.quality not in PRESETS and self.quality not in (SOURCE, SOUND))
            or not math.isfinite(self.start)
            or not 0 <= self.start < facts.get("duration", 0)
            or type(self.audio) is not int
            or not 0 <= self.audio < max(1, len(facts.get("audio", [])))
        ):
            raise ValueError("Invalid playback quality, position or audio track.")
        executable = shutil.which("ffmpeg")
        if not executable or not facts.get("available"):
            raise ValueError("Install FFmpeg on the machine running TorrentLinker.")
        if self.quality == SOUND:
            return self.sound(executable, path, facts)
        if self.quality == SOURCE:
            filters, video, audio = self.source(facts)
        else:
            width, height, video, audio = PRESETS[self.quality]
            filters = (
                f"scale=w=min({width}\\,iw):h=min({height}\\,ih):"
                "force_original_aspect_ratio=decrease:force_divisible_by=2"
            )
        if facts.get("hdr"):
            filters += (
                ",zscale=t=linear:npl=100,format=gbrpf32le,zscale=p=bt709,"
                "tonemap=tonemap=hable:desat=0,zscale=t=bt709:m=bt709:r=tv"
            )
        decode: list[str] = []
        encoder = ["-c:v", "libx264", "-preset", "veryfast"]
        filters += ",format=yuv420p"
        if device and not facts.get("hdr"):
            original_w, original_h = int(facts["width"]), int(facts["height"])
            max_w, max_h = PRESETS.get(self.quality, (original_w, original_h, 0, 0))[:2]
            ratio = min(1.0, max_w / original_w, min(max_h, self.limit or max_h) / original_h)
            width = max(2, int(original_w * ratio / 2) * 2)
            height = max(2, int(original_h * ratio / 2) * 2)
            decode, filters, encoder = device.acceleration(width, height)
        return [
            executable,
            "-hide_banner",
            "-nostdin",
            "-v",
            "error",
            "-threads",
            "4",
            "-protocol_whitelist",
            "file,pipe",
            "-ss",
            str(self.start),
            *decode,
            "-i",
            str(path),
            "-map",
            "0:v:0",
            "-map",
            f"0:a:{self.audio}?",
            "-sn",
            "-dn",
            "-filter_threads",
            "2",
            "-vf",
            filters,
            *encoder,
            "-b:v",
            f"{video}k",
            "-maxrate",
            f"{video}k",
            "-bufsize",
            f"{video * 2}k",
            "-threads",
            "4",
            "-g",
            "48",
            "-keyint_min",
            "48",
            "-sc_threshold",
            "0",
            "-c:a",
            "aac",
            "-ac",
            "2",
            "-b:a",
            f"{audio}k",
            *(["-frag_duration", "500000"] if decode else []),
            "-movflags",
            "+frag_keyframe+delay_moov+default_base_moof"
            if decode
            else "+frag_keyframe+empty_moov+default_base_moof",
            "-f",
            "mp4",
            "pipe:1",
        ]

    def sound(self, executable: str, path: Path, facts: dict[str, Any]) -> list[str]:
        """The picture copied untouched, the chosen sound converted to stereo AAC."""
        height = int(facts.get("height") or 0)
        if not facts.get("sound") or (self.limit is not None and height > self.limit):
            raise ValueError("This film's picture cannot be kept as it is; choose a quality.")
        return [
            executable,
            "-hide_banner",
            "-nostdin",
            "-v",
            "error",
            "-protocol_whitelist",
            "file,pipe",
            "-ss",
            str(self.start if self.seek is None else self.seek),
            # Aligned: the sound is not cut to -ss but starts with the picture, at the keyframe.
            *([] if self.seek is None else ["-noaccurate_seek"]),
            "-i",
            str(path),
            "-map",
            "0:v:0",
            "-map",
            f"0:a:{self.audio}?",
            "-sn",
            "-dn",
            "-c:v",
            "copy",
            # A browser reads HEVC in MP4 only under this tag.
            *(["-tag:v", "hvc1"] if facts.get("video_codec") == "hevc" else []),
            "-c:a",
            "aac",
            "-ac",
            "2",
            "-b:a",
            f"{PRESETS['1080'][3]}k",
            "-movflags",
            "+frag_keyframe+empty_moov+default_base_moof",
            "-f",
            "mp4",
            "pipe:1",
        ]

    def source(self, facts: dict[str, Any]) -> tuple[str, int, int]:
        """The film at its own resolution (lowered only to a Member's limit), with the bitrate
        the 1080p preset gives per pixel."""
        width, height = int(facts.get("width") or 0), int(facts.get("height") or 0)
        if self.limit is not None and height > self.limit:
            width, height = round(width * self.limit / height), self.limit
            filters = f"scale=w=-2:h={height}:force_original_aspect_ratio=decrease"
        else:
            filters = "scale=trunc(iw/2)*2:trunc(ih/2)*2"
        reference = PRESETS["1080"]
        video = round(reference[2] * width * height / (reference[0] * reference[1]))
        return filters, min(16000, max(500, video)), reference[3]


class Conversion:
    def __init__(self, process: subprocess.Popen, seconds: float, release, backend: str):
        self.backend = backend
        self.process, self.release = process, release
        self.lock = threading.Lock()
        self.closed = False
        self.first = b""
        self.sent = 0  # bytes handed to the player, for Activité's bandwidth
        self.started = time.monotonic()
        # Allows pauses; still reaps an abandoned/blocked decoder without user action.
        self.timer = threading.Timer(min(86400, max(600, seconds * 2 + 300)), self.close)
        self.timer.daemon = True
        self.timer.start()

    def read(self) -> bytes:
        if self.closed:
            return b""
        if self.first:
            data, self.first = self.first, b""
            self.sent += len(data)
            return data
        try:
            assert self.process.stdout is not None
            assert isinstance(self.process.stdout, io.BufferedReader)
            data = self.process.stdout.read1(65536)
            if not data and self.process.wait() and not self.closed:
                raise ValueError("Video conversion failed. Try Original or an external player.")
            self.sent += len(data)
            return data
        except (OSError, ValueError):
            if self.closed:
                return b""
            raise

    @property
    def bitrate(self) -> float:
        """Bits per second this conversion has sent so far."""
        return self.sent * 8 / max(time.monotonic() - self.started, 1.0)

    def close(self) -> None:
        with self.lock:
            if self.closed:
                return
            self.closed = True
            self.timer.cancel()
            if self.process.poll() is None:
                self.process.terminate()
                try:
                    self.process.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    self.process.kill()
                    self.process.wait(timeout=2)
            if self.process.stdout:
                self.process.stdout.close()
            self.release()


class ConversionBusy(ValueError):
    """A conversion cannot start until a slot is released."""


class Conversions:
    """Independent budgets for CPU video, approved GPUs and copied-picture streams."""

    def __init__(
        self, maximum: int | None = None, devices: Callable[[], Sequence[VideoDevice]] = tuple
    ):
        self.maximum = maximum
        self.devices = devices
        self.lock = threading.RLock()
        self.jobs: dict[tuple[str, ...], Conversion] = {}
        self.starting: dict[tuple[str, ...], threading.Event] = {}
        self.assigned: dict[tuple[str, ...], str] = {}
        self.waiting: dict[tuple[str, ...], tuple[list[str], float]] = {}
        self.failed_until: dict[tuple[str, str, int], float] = {}

    def open(
        self,
        key: tuple[str, ...],
        path: Path,
        choice: PlaybackChoice,
        facts: dict[str, Any],
        *,
        queue: bool = False,
    ) -> Conversion:
        with self.lock:
            if key in self.jobs or key in self.starting:
                raise ValueError("This playback is already active.")
            cancelled = self.starting[key] = threading.Event()
        try:
            return self._start(key, path, choice, facts, queue, cancelled)
        finally:
            with self.lock:
                self.starting.pop(key, None)

    def _start(
        self,
        key: tuple[str, ...],
        path: Path,
        choice: PlaybackChoice,
        facts: dict[str, Any],
        queue: bool,
        cancelled: threading.Event,
    ) -> Conversion:
        software = choice.command(path, facts)
        sound = choice.quality == SOUND
        eligible = (
            not sound
            and not facts.get("hdr")
            and not facts.get("rotated")
            and facts.get("width")
            and facts.get("height")
        )
        devices = self.devices() if eligible else ()
        codec = str(facts.get("video_codec", "")), int(facts.get("bit_depth") or 8)
        tried: set[str] = set()
        while True:
            with self.lock:
                if cancelled.is_set():
                    raise ValueError("Playback cancelled.")
                now = time.monotonic()
                self.waiting = {k: v for k, v in self.waiting.items() if v[1] > now}
                self.failed_until = {k: v for k, v in self.failed_until.items() if v > now}
                candidates = [
                    d
                    for d in devices
                    if d.id not in tried and (d.id, *codec) not in self.failed_until
                ]
                loads = list(self.assigned.values())
                budget = {"cpu": 2, "sound": 1, **{d.id: 2 for d in devices}}
                # Hold an eligible slot for each earlier waiter. An HDR film on
                # the CPU cannot hold up an audio copy or a free hardware card.
                lanes = [d.id for d in sorted(candidates, key=lambda d: loads.count(d.id))]
                lanes.append("sound" if sound else "cpu")
                for previous, (options, _) in self.waiting.items():
                    if previous == key:
                        break
                    reserved = next((p for p in options if loads.count(p) < budget.get(p, 0)), None)
                    if reserved:
                        loads.append(reserved)
                lane = next((p for p in lanes if loads.count(p) < budget[p]), None)
                if lane is None or (self.maximum is not None and len(loads) >= self.maximum):
                    if queue and (key in self.waiting or len(self.waiting) < 32):
                        self.waiting[key] = (lanes, now + 10)
                    raise ConversionBusy("Waiting for a compatible playback slot.")
                self.waiting.pop(key, None)
                device = next((d for d in candidates if d.id == lane), None)
                command = choice.command(path, facts, device) if device else software
                env = None
                if device and device.backend == "cuda" and device.id.startswith("GPU-"):
                    env = {**os.environ, "CUDA_VISIBLE_DEVICES": device.id}
                process = subprocess.Popen(
                    command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=env
                )
                job = Conversion(
                    process,
                    facts["duration"] - choice.start,
                    lambda: self._release(key),
                    device.backend if device else lane,
                )
                self.jobs[key] = job
                self.assigned[key] = lane
            if device is None:
                return job
            try:
                # delay_moov makes the muxer wait for encoded packets. Never send
                # a hardware initialization segment and then splice in a CPU stream.
                job.first = job.read()
                if not job.first:
                    raise ValueError("Hardware encoder produced no video.")
                return job
            except (OSError, ValueError):
                with self.lock:
                    if job.closed:
                        raise ValueError("Playback cancelled.") from None
                    tried.add(device.id)
                    self.failed_until[device.id, *codec] = time.monotonic() + 60
                job.close()

    def _release(self, key: tuple[str, ...]) -> None:
        with self.lock:
            self.jobs.pop(key, None)
            self.assigned.pop(key, None)

    def cancel(self, key: tuple[str, ...]) -> None:
        with self.lock:
            self.waiting.pop(key, None)
            if key in self.starting:
                self.starting[key].set()
            job = self.jobs.get(key)
        if job:
            job.close()

    def close(self) -> None:
        with self.lock:
            self.waiting.clear()
            for cancelled in self.starting.values():
                cancelled.set()
            jobs = list(self.jobs.values())
        for job in jobs:
            job.close()
