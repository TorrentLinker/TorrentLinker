"""Merged Search: the rows of several Indexers side by side, each badged with its Indexer.

The same release on two Indexers stays two rows. Sorting and filtering happen here, on the rows
every Indexer returned.
"""

from __future__ import annotations

from typing import Any

# c411's native roots and children (its category tree, "NOT Torznab IDs") as the Torznab roots
# an Indexer lists them under: 1000 console, 2000 movies, 3000 audio, 4000 PC, 5000 TV, 6000 XXX,
# 7000 books, 8000 other. Native children of root 1 split between films and series.
ROOTS: dict[int, tuple[int, ...]] = {
    1: (2000, 5000),  # Films & Vidéos
    2: (7000,),  # Ebook
    3: (3000,),  # Audio
    4: (4000,),  # Applications
    5: (1000, 4000),  # Jeux vidéo
    6: (1000, 4000),  # Émulation
    7: (),  # GPS: no Torznab equivalent
    8: (6000,),  # XXX
    9: (4000, 8000),  # Nulled
    10: (8000,),  # Imprimante 3D
}
FILM_CHILDREN = frozenset({-1, -3, -4, -6, -8, -9, -10})
SERIES_CHILDREN = frozenset({-2, -5, -7, -57})


def torznab_roots(category: int | None, root: int | None = None) -> tuple[int, ...] | None:
    """The Torznab roots covering a native Search category, None for no category at all, an
    empty tuple when the Indexer's categories have nothing like it. `root` is the native root
    of a child, which the category tree names."""
    if not category:
        return None
    if category in FILM_CHILDREN:
        return (2000,)
    if category in SERIES_CHILDREN:
        return (5000,)
    return ROOTS.get(category if category > 0 else (root or 0), ())


def covers(roots: tuple[int, ...] | None, categories: tuple[int, ...] | list[int]) -> bool:
    """Whether a release's Torznab categories fall under those roots (all do, with none chosen)."""
    return roots is None or any(c // 1000 * 1000 in roots for c in categories)


def sort_merged(rows: list[dict[str, Any]], by: str) -> list[dict[str, Any]]:
    """Both Trackers' rows in one order. `recent` and unknown sorts use the publication time.
    Every sort is stable, so a tie keeps c411 first (the default Tracker order)."""
    keys = {
        "seeders": lambda r: r.get("seeders") or 0,
        "size": lambda r: r.get("size") or 0,
        "leechers": lambda r: r.get("leechers") or 0,
        "completed": lambda r: r.get("completions") or 0,
        "title": lambda r: str(r.get("title") or "").casefold(),
    }
    key = keys.get(by, lambda r: r.get("published_at") or 0.0)
    return sorted(rows, key=key, reverse=by != "title")


def filter_tracker(rows: list[dict[str, Any]], trackers: list[str]) -> list[dict[str, Any]]:
    return [r for r in rows if r.get("tracker", "c411") in trackers]
