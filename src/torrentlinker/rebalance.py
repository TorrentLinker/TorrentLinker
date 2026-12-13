"""Disques proposes moving films from a disk under the 10 % margin to one with room (#210).

A proposal is a preview: the Owner ticks films and accepting queues their moves in Tâches, where
a seeded film moves through its Torrent Client (ADR-0029).
"""

from __future__ import annotations

import os
import stat
from collections.abc import Callable
from pathlib import Path
from typing import Any

from torrentlinker.disk_report import tree_size
from torrentlinker.file_annotations import seeds_under
from torrentlinker.file_storage import StorageError, inventory

SPEED = 150e6  # bytes per second of a disk-to-disk copy, for the estimate


def _on_disk(path: Path, roots: list[Path]) -> bool:
    try:
        device = path.stat().st_dev
        return any(path.is_relative_to(root) and root.stat().st_dev == device for root in roots)
    except OSError:
        return False


def proposal(
    cards: list[dict[str, Any]],
    library: list[Path],
    films_of: Callable[[Path], list[dict[str, Any]]],
    seeds: list[tuple[Path, dict[str, Any]]],
) -> dict[str, Any]:
    """The films to move, per disk below the margin, and where they would go.

    `films_of(folder)` lists Médias' films under a Library Folder: {id, path, title}."""
    live = [c for c in cards if "error" not in c and c["writable"]]
    short = [c for c in live if c["below_margin"]]
    if not short:
        return {"state": "balanced", "sources": []}
    roomy = sorted(
        (c for c in live if c["usable"] > 0 and not c["below_margin"]),
        key=lambda c: c["usable"],
        reverse=True,
    )
    if not roomy:
        return {"state": "no-room", "sources": []}
    for target in roomy:
        roots = [Path(r) for r in target["roots"]]
        folder = next(
            (
                f
                for f in library
                if _on_disk(f, roots) and f.is_dir() and os.access(f, os.W_OK | os.X_OK)
            ),
            None,
        )
        if folder is not None:
            break
    else:
        return {"state": "no-folder", "target": _card(roomy[0]), "sources": []}
    target_folder = str(folder)
    sources = []
    for card in short:
        roots = [Path(r) for r in card["roots"]]
        found: dict[str, dict[str, Any]] = {}
        for folder in (f for f in library if _on_disk(f, roots)):
            for film in films_of(folder):
                top = folder / Path(film["path"]).relative_to(folder).parts[0]
                if (
                    str(top) in found
                    or top.is_symlink()
                    or not _on_disk(top, roots)
                    or any(other.is_relative_to(top) for other in library)
                ):
                    continue
                size, partial = tree_size(top)
                entry = {
                    "path": str(top),
                    "name": top.name,
                    "title": film["title"],
                    "id": film["id"],
                    "folder": str(folder),
                    "size": size,
                    "partial": partial,
                }
                found[str(top)] = entry
                seed = seeds_under(top, seeds)
                if seed:
                    entry["seed"] = {"client": seed[0][1]["client"], "ratio": seed[0][1]["ratio"]}
        films = sorted(found.values(), key=lambda f: -f["size"])
        sources.append({"disk": _card(card), "films": films})
    return {
        "state": "proposal", "target": {**_card(target), "folder": target_folder},
        "sources": sources, "speed": SPEED,
    }  # fmt: skip


def _card(card: dict[str, Any]) -> dict[str, Any]:
    return {k: card[k] for k in ("id", "name", "free", "margin", "usable")}


def destination(proposed: dict[str, Any], paths: list[str]) -> tuple[str, list[str]]:
    """The folder to move to and the chosen paths that are really part of the proposal."""
    allowed = {f["path"] for s in proposed.get("sources", []) for f in s["films"]}
    selected = list(dict.fromkeys(p for p in paths if p in allowed))
    check_margin(proposed["target"]["usable"], [Path(p) for p in selected])
    return proposed["target"]["folder"], selected


def check_margin(usable: int, sources: list[Path]) -> None:
    """Re-measure selected files without the time-limited, cached preview."""
    required = 0
    for path in sources:
        try:
            tree = inventory(path)
        except OSError as error:
            raise StorageError(f"Cannot measure {path}: {error}") from error
        required += sum(info[3] for info in tree.values() if stat.S_ISREG(info[0]))
        if required > usable:
            raise StorageError(
                "The selected files exceed the space above the destination's 10% margin."
            )
