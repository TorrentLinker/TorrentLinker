"""Open Library for the book follows (#269): the offline editions catalogue, read-only.

The catalogue (`editions.sqlite`, built by `edition_catalogue`) says which work and which authors
an edition's ISBN belongs to. Nothing here reaches the network, and the file is opened in
read-only mode. Tests replace the client with a fake.
"""

from __future__ import annotations

import re
from contextlib import closing
from pathlib import Path
from typing import Any

from torrentlinker.edition_catalogue import _identifiers, _read, _record, isbn13


def _short(key: str) -> str:
    return key.rsplit("/", 1)[-1]


class OpenLibrary:
    def __init__(self, path: Path) -> None:
        self.path = path

    def _db(self):
        if not self.path.is_file():
            raise FileNotFoundError("The editions catalogue is not installed.")
        return closing(_read(self.path))

    @staticmethod
    def _year(date: Any) -> str:
        found = re.search(r"(\d{4})", str(date or ""))
        return found[1] if found else ""

    @staticmethod
    def _facts(record: dict[str, Any]) -> dict[str, Any]:
        authors = record.get("authors") or record.get("work_authors") or []
        return {
            "title": record.get("title", ""),
            "works": [_short(w) for w in record.get("works", [])],
            "authors": [_short(a) for a in authors],
            "author_names": [record["author_names"][a] for a in authors
                             if a in record.get("author_names", {})],
            "year": OpenLibrary._year(record.get("date")),
            "isbns": record.get("isbns", []),
        }  # fmt: skip

    def search(self, query: str, kind: str) -> list[dict[str, Any]]:
        """Return followable books or authors from the installed offline catalogue."""

        def prefix(text: str) -> str:
            return text.replace("!", "!!").replace("%", "!%").replace("_", "!_") + "%"

        with self._db() as db:
            if kind == "author":
                matches = db.execute(
                    "SELECT id, name FROM book_author WHERE name LIKE ? ESCAPE '!'"
                    " ORDER BY name COLLATE NOCASE, id LIMIT 12",
                    ("%" + prefix(query),),
                )
                return [
                    {"name": name, "detail": _short(key), "ref": {"author_key": _short(key)}}
                    for key, name in matches
                ]
            editions = db.execute(
                "SELECT body FROM edition WHERE provider='openlibrary' AND"
                " title_key LIKE ? ESCAPE '!'"
                " ORDER BY title_key COLLATE NOCASE, id",
                (prefix(query.casefold()),),
            )
            rows: list[dict[str, Any]] = []
            seen: set[str] = set()
            for (body,) in editions:
                book = self._facts(_record(db, body))
                if book["works"]:
                    key, value = "work", book["works"][0]
                elif book["isbns"]:
                    key, value = "isbn", book["isbns"][0]
                else:
                    continue
                if value not in seen:
                    seen.add(value)
                    detail = " · ".join(
                        filter(None, [", ".join(book["author_names"]), book["year"]])
                    )
                    ref = {key: value}
                    if book["isbns"]:
                        ref["isbn"] = book["isbns"][0]
                    rows.append({"name": book["title"], "detail": detail, "ref": ref})
                    if len(rows) == 12:
                        break
            return rows

    def book(self, isbn: str) -> dict[str, Any]:
        """The edition an ISBN belongs to; KeyError when the catalogue does not know it."""
        with self._db() as db:
            found = _identifiers(db, "openlibrary", isbn13(isbn) or isbn)
        if not found:
            raise KeyError(isbn)
        return self._facts(found[0])

    def work(self, key: str) -> dict[str, Any]:
        """A work, from one of its editions (the first by identifier)."""
        work = "/works/" + _short(key).upper()
        with self._db() as db:
            row = db.execute(
                "SELECT body FROM edition WHERE provider='openlibrary' AND body LIKE ?"
                " ORDER BY id LIMIT 1",
                (f'%"{work}"%',),
            ).fetchone()
            if row is None:
                raise KeyError(key)
            return self._facts(_record(db, row[0]))

    def author(self, key: str) -> dict[str, Any]:
        with self._db() as db:
            row = db.execute(
                "SELECT name FROM book_author WHERE id=?", ("/authors/" + _short(key).upper(),)
            ).fetchone()
        if row is None:
            raise KeyError(key)
        return {"name": row[0]}
