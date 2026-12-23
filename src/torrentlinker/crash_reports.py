"""Build a public issue draft from code locations, never from exception text or locals."""

from __future__ import annotations

import csv
import platform
import re
import sys
import traceback
from importlib import metadata
from pathlib import Path
from urllib.parse import urlencode

import httpx

from torrentlinker.profile import ProfileError
from torrentlinker.project_links import REPOSITORY
from torrentlinker.updates import installed_version

ROOT = Path(__file__).parent.resolve()
ISSUES = f"{REPOSITORY}/issues/new"


def unexpected(error: BaseException) -> bool:
    # Input validation, cancellation and network/filesystem errors already have recovery UI.
    return not isinstance(
        error, (ValueError, OSError, httpx.HTTPError, ProfileError, KeyboardInterrupt, SystemExit)
    )


def _draft(frames: list[str], category: str) -> dict[str, str]:
    version = str(installed_version())
    if not re.fullmatch(r"[0-9A-Za-z.+-]{1,50}", version):
        version = "unknown"
    system = platform.system()
    if system not in {"Windows", "Darwin", "Linux"}:
        system = "Other"
    body = (
        "## What happened?\n\nDescribe the steps and expected result here.\n\n"
        f"## Environment\n\nTorrentLinker: {version}\nOS: {system}\nComponent: {category}\n\n"
        "## Sanitized stack\n\n```text\n"
        + "\n".join(frames[-20:] or ["No application frames available."])
        + "\n```\n\nException messages, source lines, local variables and external paths "
        "are omitted. Review this draft before submitting.\n"
    )
    title = f"Unexpected {category} error in {version}"
    return {
        "title": title,
        "body": body,
        "url": ISSUES + "?" + urlencode({"title": title, "body": body}),
    }


def app_frames(error: BaseException) -> list[str]:
    """Where the app's own code was when it failed: file and line only."""
    # PyInstaller ships bytecode with relative source names. The installed wheel's RECORD
    # identifies those files even when the bundle contains no loose Python source.
    frozen = getattr(sys, "frozen", False)
    shipped = set()
    if frozen:
        try:
            record = metadata.distribution("torrentlinker").read_text("RECORD") or ""
            shipped = {row[0] for row in csv.reader(record.splitlines()) if row}
        except metadata.PackageNotFoundError:
            pass
    frames = []
    for frame, lineno in traceback.walk_tb(error.__traceback__):
        filename = frame.f_code.co_filename
        if frozen:
            name = filename.replace("\\", "/")
            if not name.startswith("torrentlinker/") or name not in shipped:
                continue
            label = name.removeprefix("torrentlinker/")
        else:
            try:
                path = Path(filename).resolve().relative_to(ROOT)
            except ValueError:
                continue
            if not (ROOT / path).is_file():
                continue
            label = path.as_posix()
        if not re.fullmatch(r"[a-zA-Z0-9_/.-]+\.py", label):
            continue
        if "c411" in label.lower():
            label = "[private module]"
        frames.append(f"{label}:{lineno}")
    return frames


def exception_draft(error: BaseException) -> dict[str, str]:
    return _draft(app_frames(error), "application")
