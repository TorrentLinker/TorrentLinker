"""Resolve organised library series against locally indexed release and catalogue evidence."""

from __future__ import annotations

import json
import re
import sqlite3
import unicodedata
from collections import defaultdict

_PACK_END = re.compile(r"(?: (?:integrale?|complete|custom))+$")
_TRANSLATIONS = re.compile(r"\(([^()]*(?: / )[^()]*)\)\s*$")


def name_key(name: str) -> str:
    folded = unicodedata.normalize("NFKD", name.casefold())
    return " ".join(
        re.findall(r"[^\W_]+", "".join(c for c in folded if not unicodedata.combining(c)))
    )


def library_name(name: str) -> str:
    return _PACK_END.sub("", name_key(name))


def title_names(*titles: str) -> set[str]:
    """Every name a series answers to: each title and, for "Franchise : Title", its last half."""
    names = set()
    for title in titles:
        if not title:
            continue
        names.add(name_key(title))
        first, sep, last = title.partition(":")
        if sep and first and len(name_key(last).split()) >= 2:
            names.add(name_key(last))
    return names - {""}


class SeriesAliases:
    """Index whole names and explicitly paired language titles, retaining collisions."""

    def __init__(self, db: sqlite3.Connection):
        self.by_name: dict[str, set[str]] = defaultdict(set)
        self.rows = {}
        for row in db.execute("SELECT * FROM series_c411 ORDER BY fetched DESC"):
            key = row["tkey"]
            raw_name = name_key(json.loads(key)[0])
            release_name = library_name(raw_name)
            canonical = {name_key(row[k]) for k in ("title", "original_title") if row[k]}
            aliases = canonical | {release_name}
            for name in canonical:
                if release_name != raw_name and release_name.startswith(name + " "):
                    alternate = release_name[len(name) + 1 :]
                    if len(alternate.split()) >= 2:
                        aliases.add(alternate)
            # Localised catalogues may prefix a title with its franchise ("Franchise : Title").
            aliases |= title_names(row["title"], row["original_title"])
            for alias in aliases - {""}:
                self.by_name[alias].add(key)
            self.rows[key] = row

        # A bilingual season label can explicitly pair the two series names, e.g.
        # "(Original: season subtitle / Localised: season subtitle)". Require one
        # of those names to be the actual catalogue title of this indexed release.
        for key, name in db.execute(
            "SELECT DISTINCT r.tkey,r.name FROM series_release r JOIN series_c411 c USING(tkey)"
            " WHERE instr(r.name,' / ')>0 AND instr(r.name,':')>0"
        ):
            pair = _TRANSLATIONS.search(name)
            if not pair:
                continue
            parts = pair[1].split(" / ")
            if len(parts) != 2 or not all(":" in p for p in parts):
                continue
            names = {name_key(p.split(":", 1)[0]) for p in parts}
            row = self.rows[key]
            if names & {name_key(row["title"] or ""), name_key(row["original_title"] or "")}:
                for alias in names - {""}:
                    self.by_name[alias].add(key)

    def match(self, db, title, year, size):
        keys = self.by_name.get(name_key(title), set()) or self.by_name.get(
            library_name(title), set()
        )
        rows = [self.rows[k] for k in keys if not year or self.rows[k]["year"] == year]

        def identity(row):
            return name_key(row["original_title"] or row["title"]), row["year"]

        if len({identity(r) for r in rows}) > 1 and size:
            packs = db.execute(
                "SELECT DISTINCT tkey FROM series_release WHERE size=?"
                " AND pack IN ('complete','season')",
                (size,),
            ).fetchall()
            # Several listings can describe the very same pack. A year explicitly
            # supplied on the size-matched release is stronger than an undated
            # listing that inherited an edition from the title cache.
            dated = [
                (k,)
                for (k,) in packs
                if k in keys
                and (y := json.loads(k)[1])
                and self.rows[k]["year"] == y
                and (not year or year == y)
            ]
            if dated:
                packs = dated
            rows = [
                self.rows[k]
                for (k,) in packs
                if k in keys and (not year or self.rows[k]["year"] == year)
            ]
        if len({identity(r) for r in rows}) == 1:
            return max(rows, key=lambda r: (bool(r["poster"]), bool(r["overview"]), r["fetched"]))
        return None
