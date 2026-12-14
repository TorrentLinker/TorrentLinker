"""Owner follows of books (#269, ADR-0034): a standing wish for a book or an author.

A follow is a book (an ISBN, or an Open Library work) or an author (an Open Library author id,
or a name). Open Library is the offline editions catalogue (`edition_catalogue`): it says which
work and which authors an ISBN belongs to. The Trackers' own listings carry the ISBN (the
Catalogue's `book` block, or a flat RSS one); a title alone never makes a release this book.

* A book follow wants one release of any edition of its work (or of its ISBN).
* An author follow wants one release of each work of the author that was not out when the
  follow was made (its baseline), unless the Owner chose "existing": then every work it finds.
  A new book of the author is found when it appears in a Catalogue or in RSS.
* A work the follow already sent is not taken again.
* The format preference (EPUB, PDF, CBZ...) is part of the follow's rules (a preferred
  `format`, in the Owner's order); the rules' own requirements, size and seeders apply as for
  a film.

The best release (the rules' preferences, then the Indexer order, then seeders) waits for the
Owner's Valider, or goes through the follows' grant (daily limits, disk reserve) when the follow
downloads automatically. Books have no ReleaseScore: automatic needs no score.
"""

from __future__ import annotations

import json
import re
import threading
import uuid
from collections.abc import Callable
from typing import Any

from torrentlinker.edition_catalogue import isbn13
from torrentlinker.feeds import Preferences as Rules
from torrentlinker.feeds import evaluate
from torrentlinker.indexer import Candidate

BOOK_CATEGORY = 7020
WORK = re.compile(r"(?:/works/)?(OL\d+W)", re.IGNORECASE)
AUTHOR = re.compile(r"(?:/authors/)?(OL\d+A)", re.IGNORECASE)
FORMATS = ["EPUB", "PDF", "CBZ", "CBR", "MOBI", "AZW3", "DJVU", "FB2"]
FIELDS = (
    "client", "library", "delay", "profile", "auto", "retry", "upgrade", "cutoff", "keep_library",
    "rules", "upgrade_to",
)  # fmt: skip
_FORMAT = re.compile(r"(?<![a-z0-9])(" + "|".join(FORMATS) + r")(?![a-z0-9])", re.IGNORECASE)


def format_of(name: str) -> str:
    """The book format a release name states (EPUB, PDF, CBZ, ...), or ""."""
    found = _FORMAT.search(name)
    return found[1].upper() if found else ""


def _short(pattern: re.Pattern[str], values: Any) -> list[str]:
    found = (pattern.fullmatch(str(v).strip()) for v in values or [])
    return [m[1].upper() for m in found if m]


def isbns_of(meta: dict[str, Any]) -> set[str]:
    """Every ISBN (as an ISBN-13) a listing's metadata states. Both the Catalogue's `book`
    block and a flat RSS one are read."""
    book = meta["book"] if isinstance(meta.get("book"), dict) else meta
    found: set[str] = set()
    for key in ("isbn", "isbn10", "isbn13"):
        value = book.get(key)
        for one in value if isinstance(value, list) else [value]:
            if isinstance(one, str) and (code := isbn13(one)):
                found.add(code)
    return found


class OwnerBooks:
    def __init__(self, follows) -> None:
        self.f = follows
        self.db, self.lock = follows.db, follows.lock
        self._busy = threading.RLock()
        self._editions: dict[str, dict[str, Any]] = {}
        self._asked_at = -1e9
        # Open Library, as a factory: the offline editions catalogue. Tests put a fake here.
        self.client: Callable[[], Any] = lambda: _openlibrary(follows)
        with self.lock, self.db:
            self.db.executescript(
                """
                CREATE TABLE IF NOT EXISTS owner_books (
                    id TEXT PRIMARY KEY, kind TEXT NOT NULL, isbn TEXT DEFAULT '',
                    work TEXT DEFAULT '', author_key TEXT DEFAULT '', author TEXT DEFAULT '',
                    title TEXT DEFAULT '', year TEXT DEFAULT '', client TEXT NOT NULL,
                    library TEXT DEFAULT 'auto', delay INTEGER DEFAULT 0, profile TEXT DEFAULT '',
                    auto INTEGER DEFAULT 0, retry INTEGER DEFAULT 0, upgrade INTEGER DEFAULT 0,
                    cutoff INTEGER DEFAULT 90, upgrade_to TEXT DEFAULT '', rules TEXT DEFAULT '',
                    keep_library INTEGER DEFAULT 0, baseline TEXT DEFAULT '[]', created REAL,
                    held_by TEXT DEFAULT '', note TEXT DEFAULT '', detail TEXT DEFAULT '');
                CREATE TABLE IF NOT EXISTS owner_books_target (
                    follow TEXT, target TEXT, first REAL, release TEXT,
                    PRIMARY KEY(follow, target));
                CREATE TABLE IF NOT EXISTS owner_books_watch (
                    follow TEXT, hash TEXT, watch TEXT, PRIMARY KEY(follow, hash));
                CREATE TABLE IF NOT EXISTS owner_books_sent (
                    follow TEXT, hash TEXT, target TEXT, name TEXT, size INTEGER, at REAL,
                    auto INTEGER, adopted INTEGER DEFAULT 0, PRIMARY KEY(follow, hash));
                """
            )

    # -- Reading -----------------------------------------------------------------------------

    @staticmethod
    def _decode(row) -> dict[str, Any]:
        found = dict(row)
        for key in ("auto", "retry", "upgrade", "keep_library"):
            found[key] = bool(found[key])
        found["baseline"] = json.loads(found["baseline"] or "[]")
        found["rules"] = json.loads(found["rules"]) if found.get("rules") else {}
        return found

    def _row(self, identifier: str) -> dict[str, Any]:
        with self.lock:
            row = self.db.execute("SELECT * FROM owner_books WHERE id=?", (identifier,)).fetchone()
        if row is None:
            raise ValueError("This follow does not exist.")
        return self._decode(row)

    def _rows(self) -> list[dict[str, Any]]:
        with self.lock:
            rows = self.db.execute("SELECT * FROM owner_books ORDER BY created DESC").fetchall()
        return [self._decode(r) for r in rows]

    def by_ref(self, *, isbn: str = "", work: str = "", author: str = "") -> dict[str, Any] | None:
        """The follow of this ISBN, work or author (an Open Library id, else a name)."""
        for row in self._rows():
            if (
                (isbn and row["kind"] == "book" and row["isbn"] == isbn)
                or (work and row["kind"] == "book" and row["work"] == work)
                or (
                    author
                    and row["kind"] == "author"
                    and author.casefold()
                    in (row["author_key"].casefold(), row["author"].casefold())
                )
            ):
                return self.follow(row["id"])
        return None

    def listing(self) -> dict[str, Any]:
        return {
            "follows": [self._public(r) for r in self._rows()],
            "settings": self.f.settings(),
            "options": self.f.options(),
        }

    def follow(self, identifier: str) -> dict[str, Any]:
        return self._public(self._row(identifier))

    @staticmethod
    def formats_of(rules: dict[str, Any]) -> list[str]:
        return [str(f) for f in (rules.get("preferred") or {}).get("format") or []]

    def _public(self, row: dict[str, Any]) -> dict[str, Any]:
        sent = self._sent(row["id"])
        targets = self._targets(row["id"])
        now = self.f.clock()
        state = (
            "managed" if row["held_by"]
            else "found" if any(t["ready_at"] <= now for t in targets)
            else "waiting" if targets
            else "sent" if sent and row["kind"] == "book"
            else "none"
        )  # fmt: skip
        return {
            "id": row["id"], "kind": row["kind"], "isbn": row["isbn"], "work": row["work"],
            "author_key": row["author_key"], "author": row["author"], "title": row["title"],
            "year": row["year"], "client_id": row["client"], "state": state,
            "library": row["library"], "delay": row["delay"], "profile": row["profile"],
            "auto": row["auto"], "retry": row["retry"], "upgrade": row["upgrade"],
            "cutoff": row["cutoff"], "upgrade_to": row["upgrade_to"], "rules": row["rules"],
            "formats": self.formats_of(row["rules"]), "keep_library": row["keep_library"],
            "baseline": len(row["baseline"]), "held_until_takeover": bool(row["held_by"]),
            "held_source": row["held_by"].partition(":")[0],
            "targets": [
                {**t, "state": "found" if t["ready_at"] <= now else "waiting"} for t in targets
            ],
            "sent": sent, "note": row["note"], "detail": row["detail"],
        }  # fmt: skip

    def _targets(self, identifier: str) -> list[dict[str, Any]]:
        with self.lock:
            rows = self.db.execute(
                "SELECT * FROM owner_books_target WHERE follow=? ORDER BY target", (identifier,)
            ).fetchall()
        delay = self._row(identifier)["delay"]
        return [
            {"target": r["target"], "release": json.loads(r["release"]),
             "ready_at": r["first"] + delay * 60}
            for r in rows
        ]  # fmt: skip

    def _sent(self, identifier: str) -> list[dict[str, Any]]:
        with self.lock:
            rows = self.db.execute(
                "SELECT * FROM owner_books_sent WHERE follow=? ORDER BY at", (identifier,)
            ).fetchall()
        return [
            {k: v for k, v in dict(r).items() if k != "follow"}
            | {"auto": bool(r["auto"]), "adopted": bool(r["adopted"])}
            for r in rows
        ]  # fmt: skip

    # -- Creating and changing ---------------------------------------------------------------

    def _checked(self, body: dict[str, Any], base: dict[str, Any]) -> dict[str, Any]:
        out = self.f._checked(body, base)
        if "formats" in body:
            chosen = body["formats"]
            if not isinstance(chosen, list) or any(str(f).upper() not in FORMATS for f in chosen):
                raise ValueError(f"Choose formats among: {', '.join(FORMATS)}.")
            rules = json.loads(out["rules"]) if out.get("rules") else dict(base.get("rules") or {})
            preferred = dict(rules.get("preferred") or {})
            preferred.pop("format", None)
            if chosen:  # in the Owner's order, once each
                preferred["format"] = list(dict.fromkeys(str(f).upper() for f in chosen))
            rules = (
                {**rules, "preferred": preferred}
                if preferred
                else {k: v for k, v in rules.items() if k != "preferred"}
            )
            out["rules"] = json.dumps(rules) if rules else ""
        return out

    def _ask(self, call: str, ref: str) -> dict[str, Any]:
        try:
            return dict(getattr(self.client(), call)(ref))
        except Exception:  # noqa: BLE001 - the catalogue is missing or unaware of the id
            return {}

    def create(self, body: dict[str, Any]) -> dict[str, Any]:
        raw_isbn = str(body.get("isbn") or "").strip()
        isbn = isbn13(raw_isbn) if raw_isbn else ""
        work = next(iter(_short(WORK, [body.get("work")])), "")
        raw_author = str(body.get("author_key") or "").strip()
        key = next(iter(_short(AUTHOR, [raw_author])), "")
        name = str(body.get("author") or "").strip()
        if (raw_isbn and not isbn) or (body.get("work") and not work):
            raise ValueError("Give a valid ISBN, or an Open Library work id (OL…W).")
        if raw_author and not key:
            raise ValueError("Give an Open Library author id (OL…A), or the author's name.")
        if not (isbn or work or key or name):
            raise ValueError("Give an ISBN, an Open Library work, or an author.")
        book = bool(isbn or work)
        if existing := self.by_ref(isbn=isbn, work=work, author="" if book else key or name):
            return existing
        client = str(body.get("client_id") or self.f.service.setup.settings.default_client_id)
        self.f.service.setup.settings.profile(client)
        title = year = ""
        if book:
            known = self._ask("book", isbn) if isbn else self._ask("work", work)
            work = work or next(iter(_short(WORK, known.get("works"))), "")
            authors = _short(AUTHOR, known.get("authors"))
            names = [str(n) for n in known.get("author_names") or []]
            key = key or (authors[0] if authors else "")
            title = str(known.get("title") or body.get("title") or "").strip()[:300]
            name = name or (names[0] if names else str(body.get("author") or ""))
            year = str(known.get("year") or body.get("year") or "")[:4]
            if not title:
                raise ValueError("Open Library does not know this book: give its title.")
        else:
            known = self._ask("author", key) if key else {}
            name = str(known.get("name") or name).strip()
            if not name:
                raise ValueError("Open Library does not know this author: give the name.")
        settings = self.f.settings()
        row = {
            "id": uuid.uuid4().hex[:12], "kind": "book" if book else "author", "isbn": isbn,
            "work": work, "author_key": key, "author": name[:300], "title": title,
            "year": year, "client": client, "library": "auto", "delay": 0, "profile": "",
            "auto": int(settings["auto"]), "retry": int(settings["retry"]),
            "upgrade": int(settings["upgrade"]), "cutoff": settings["upgrade_cutoff"],
            "keep_library": int(settings["keep_library"]), "baseline": "[]",
            "created": self.f.clock(), "held_by": str(body.get("held_by") or ""),
            **self._checked(body, {}),
        }  # fmt: skip
        if not book and not body.get("existing"):
            # An author's books already out are not "new": a Source's own list, else the
            # Catalogue's as it is now.
            known_units = body.get("baseline")
            if not isinstance(known_units, list):
                found = self._releases()
                known_units = sorted({r["unit"] for r in found if self._by_author(row, r)})
            row["baseline"] = json.dumps([str(u) for u in known_units])
        with self.lock, self.db:
            self.db.execute(
                f"INSERT INTO owner_books ({','.join(row)}) VALUES ({','.join('?' * len(row))})",
                list(row.values()),
            )
        self.refresh(row["id"])
        return self.follow(row["id"])

    def update(self, identifier: str, body: dict[str, Any]) -> dict[str, Any]:
        row = self._row(identifier)
        fields = self._checked(body, row)
        if fields:
            self._write(identifier, fields)
            self.refresh(identifier)
        return self.follow(identifier)

    def remove(self, identifier: str) -> None:
        self._row(identifier)
        with self.lock, self.db:
            self.db.execute("DELETE FROM owner_books WHERE id=?", (identifier,))
            for table in ("owner_books_target", "owner_books_sent", "owner_books_watch"):
                self.db.execute(f"DELETE FROM {table} WHERE follow=?", (identifier,))
            self.db.execute("DELETE FROM follow_rejected WHERE follow=?", (identifier,))

    def facts(self, identifier: str) -> dict[str, Any]:
        """The Owner-set fields of a follow, to tell later which one changed."""
        row = self._row(identifier)
        return {k: row[k] for k in FIELDS}

    def adopt(self, identifier: str, infohash: str, name: str, units: list[str]) -> bool:
        """A download another app started for this book or author: the follow counts the
        books it holds as sent, so it does not take them again. Nothing is adopted when
        the follow already sent this torrent."""
        self._row(identifier)
        key = infohash.lower()
        if any(s["hash"] == key for s in self._sent(identifier)) or not units:
            return False
        with self.lock, self.db:
            self.db.execute(
                "INSERT OR REPLACE INTO owner_books_sent (follow, hash, target, name, size, at,"
                " auto, adopted) VALUES (?,?,?,?,0,?,0,1)",
                (identifier, key, json.dumps(sorted(units)), name,
                 self.f.clock()),
            )  # fmt: skip
        return True

    def unadopt(self, identifier: str, infohash: str) -> None:
        with self.lock, self.db:
            self.db.execute(
                "DELETE FROM owner_books_sent WHERE follow=? AND hash=? AND adopted=1",
                (identifier, infohash.lower()),
            )

    def release_holds(self, source: str) -> int:
        """Takeover of a Source: its imported book follows start on the next tick."""
        with self.lock, self.db:
            return self.db.execute(
                "UPDATE owner_books SET held_by='' WHERE held_by LIKE ?", (f"{source}:%",)
            ).rowcount

    def _write(self, identifier: str, fields: dict[str, Any]) -> None:
        with self.lock, self.db:
            self.db.execute(
                f"UPDATE owner_books SET {','.join(f'{k}=?' for k in fields)} WHERE id=?",
                [*fields.values(), identifier],
            )

    def _note(self, identifier: str, note: str, detail: str) -> None:
        self._write(identifier, {"note": note, "detail": detail})

    # -- Finding -----------------------------------------------------------------------------

    # -- Finding -----------------------------------------------------------------------------

    def _edition(self, isbn: str) -> dict[str, Any]:
        """What Open Library says of an ISBN's edition: its works and authors. Kept for a
        minute, so a tick asks once for all its follows."""
        now = self.f.clock()
        if now - self._asked_at > 60:
            self._editions, self._asked_at = {}, now
        if isbn not in self._editions:
            self._editions[isbn] = self._ask("book", isbn)
        return self._editions[isbn]

    def _release(self, base: dict[str, Any], isbns: set[str]) -> dict[str, Any]:
        works: list[str] = []
        authors: list[str] = []
        names: list[str] = []
        for isbn in sorted(isbns):
            known = self._edition(isbn)
            works += [w for w in _short(WORK, known.get("works")) if w not in works]
            authors += [a for a in _short(AUTHOR, known.get("authors")) if a not in authors]
            names += [str(n) for n in known.get("author_names") or []]
        unit = works[0] if works else f"isbn:{sorted(isbns)[0]}"
        return {
            **base, "isbns": sorted(isbns), "works": works, "authors": authors,
            "author_names": names, "unit": unit,
        }  # fmt: skip

    def _releases(self, followed=None, *, search=False) -> list[dict[str, Any]]:
        """Every book release the Catalogues and RSS know with an ISBN, as one list."""
        found: dict[str, dict[str, Any]] = {}
        setup = self.f.service.setup
        media = self.f.service.media
        for site in media._catalogue_trackers(setup):
            store = media._site_store(setup, site)
            if not hasattr(store, "catalogue_books"):
                continue
            for row, meta in store.catalogue_books():
                isbns = isbns_of(meta)
                infohash = row.infohash.lower()
                if isbns and infohash not in found:
                    found[infohash] = self._release({
                        "hash": infohash, "name": row.title, "size": row.size,
                        "seeders": row.seeders, "indexer": site,
                        "download_url": row.download_url or "",
                        "categories": [row.category or BOOK_CATEGORY], "published_at": None,
                        "verified": True, "source": "catalogue",
                    }, isbns)  # fmt: skip
        live = self.f.newznab.releases(followed, BOOK_CATEGORY, force=search) if followed else []
        for raw in [*self.f._feed_releases(), *live]:
            isbns = isbns_of(raw.get("metadata") or {})
            infohash = str(raw.get("infohash") or "").lower()
            if (
                not isbns or infohash in found
                or not re.fullmatch(r"[a-f0-9]{40}", infohash) or not raw.get("download_url")
            ):  # fmt: skip
                continue
            categories = [c for c in raw.get("categories") or [] if 7000 <= int(c) < 8000]
            if raw.get("categories") and not categories:
                continue  # not a book: an audiobook or a film that states an ISBN
            found[infohash] = self._release({
                "hash": infohash, "name": raw["title"], "size": raw.get("size") or 0,
                "seeders": raw.get("seeders") or 0,
                "indexer": (raw.get("metadata") or {}).get("tracker") or "c411",
                "download_url": raw["download_url"], "categories": categories or [BOOK_CATEGORY],
                "published_at": raw.get("published_at"), "verified": True,
                "source": "search" if raw.get("protocol") == "usenet" else "rss",
                **({"protocol": "usenet"} if raw.get("protocol") == "usenet" else {}),
            }, isbns)  # fmt: skip
        return list(found.values())

    @staticmethod
    def _by_author(row: dict[str, Any], release: dict[str, Any]) -> bool:
        if row["author_key"] and row["author_key"] in release["authors"]:
            return True
        return bool(row["author"]) and row["author"].casefold() in {
            n.casefold() for n in release["author_names"]
        }

    def _rejected(self, identifier: str) -> set[str]:
        with self.lock:
            return {
                r["infohash"]
                for r in self.db.execute(
                    "SELECT infohash FROM follow_rejected WHERE follow=?", (identifier,)
                )
            } | self.f.dangerous()

    def _allowed(self, row: dict[str, Any], pool: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """The releases the follow's rules let through, each with its fit (0 is the first
        preferred); the release's format, read from its name, is the rules' `format`."""
        rules = Rules.model_validate(row["rules"]) if row["rules"] else None
        trust = bool(self.f.service.setup.settings.release_score.get("trust_names"))
        kept = []
        for r in pool:
            if rules is None:
                kept.append({**r, "fit": 0})
                continue
            seen = Candidate(
                title=r["name"], size=r["size"], download_url="", seeders=r["seeders"],
                categories=tuple(r["categories"]), protocol=r.get("protocol", ""),
                metadata={"format": format_of(r["name"])} if format_of(r["name"]) else {},
            )  # fmt: skip
            verdict = evaluate(seen, rules, trust_names=trust)
            if verdict["eligible"]:
                kept.append({**r, "fit": sum(x for x in verdict["rank"] if isinstance(x, int))})
        return kept

    def _plan(self, row: dict[str, Any], releases: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """The release each wanted book is taken from: for a book follow its work (or ISBN),
        for an author follow each work of the author outside its baseline."""
        rejected = self._rejected(row["id"])
        covered = {u for s in self._sent(row["id"]) for u in self._units(s["target"])}
        by_unit: dict[str, list[dict[str, Any]]] = {}
        for r in releases:
            wanted = (
                (row["work"] and row["work"] in r["works"]) or (row["isbn"] in r["isbns"])
                if row["kind"] == "book"
                else self._by_author(row, r) and r["unit"] not in row["baseline"]
            )
            if not wanted or r["hash"] in rejected:
                continue
            by_unit.setdefault(r["unit"], []).append(r)
        if row["kind"] == "book":  # one book: all its editions count as one
            pool = [r for rs in by_unit.values() for r in rs]
            by_unit = {row["work"] or f"isbn:{row['isbn']}": pool} if pool else {}
        order = [c["id"] for c in self.f.service.setup.indexer_choices()]
        targets = []
        for unit, pool in sorted(by_unit.items()):
            if unit in covered:
                continue
            usable = self._allowed(row, pool)
            if not usable:
                continue
            best = min(
                usable,
                key=lambda r: (
                    r["fit"],
                    order.index(r["indexer"]) if r["indexer"] in order else len(order),
                    -r["seeders"],
                ),
            )
            targets.append({"target": unit, "release": {
                k: v for k, v in best.items() if k not in ("fit", "authors", "author_names")
            }})  # fmt: skip
        return targets

    @staticmethod
    def _units(target: str) -> list[str]:
        try:
            found = json.loads(target)
        except ValueError:
            return [target]
        return [str(g) for g in found] if isinstance(found, list) else [target]

    def refresh(self, identifier: str, *, search: bool = False) -> None:
        """Keep what the follow takes now, and send it when the follow downloads automatically
        and the delay has passed."""
        with self._busy:
            row = self._row(identifier)
            if row["held_by"]:
                return
            now = self.f.clock()
            targets = self._plan(row, self._releases(row, search=search))
            with self.lock, self.db:
                first = {
                    r["target"]: r["first"]
                    for r in self.db.execute(
                        "SELECT target, first FROM owner_books_target WHERE follow=?",
                        (identifier,),
                    )
                }
                self.db.execute("DELETE FROM owner_books_target WHERE follow=?", (identifier,))
                for t in targets:
                    self.db.execute(
                        "INSERT INTO owner_books_target VALUES (?,?,?,?)",
                        (identifier, t["target"], first.get(t["target"], now),
                         json.dumps(t["release"])),
                    )  # fmt: skip
            if row["note"] in ("blocked", "none"):
                self._note(identifier, "", "")
            for t in self._targets(identifier):
                if t["ready_at"] <= now and row["auto"]:
                    self._dispatch(identifier, t)

    # -- Sending -----------------------------------------------------------------------------

    def _mark_sent(self, identifier: str, target: str, release: dict[str, Any], auto: bool):
        with self.lock, self.db:
            if "usenet" in release:
                self.db.execute(
                    "INSERT OR REPLACE INTO owner_books_watch VALUES (?,?,?)",
                    (identifier, release["hash"], json.dumps({"usenet": release["usenet"]})),
                )
            self.db.execute(
                "INSERT OR REPLACE INTO owner_books_sent (follow, hash, target, name, size, at,"
                " auto) VALUES (?,?,?,?,?,?,?)",
                (identifier, release["hash"], json.dumps([target]), release["name"],
                 release["size"], self.f.clock(), int(auto)),
            )  # fmt: skip
            self.db.execute(
                "DELETE FROM owner_books_target WHERE follow=? AND target=?", (identifier, target)
            )

    def _dispatch(self, identifier: str, target: dict[str, Any]) -> None:
        """Queue the release and send it under the follows' grant: the daily limits and the
        disk reserve apply. Blocked, it stays a target and is tried at the next tick."""
        row = self._row(identifier)
        release = target["release"]
        if release["hash"] in {s["hash"] for s in self._sent(identifier)}:
            return
        try:
            if release.get("protocol") == "usenet":
                release = self.f._send_usenet(row, release, target["target"])
            else:
                key = self.f._enqueue(row, release, target=target["target"])
                self.f._send(identifier, row["client"], release["hash"], key)
        except Exception as error:  # noqa: BLE001 - recorded for the Owner, tried again later
            self._note(identifier, "blocked", self.f.service.setup.secrets.redact(str(error)))
            return
        self._mark_sent(identifier, target["target"], release, True)

    def _target_row(self, identifier: str, target: str) -> dict[str, Any]:
        found = next((t for t in self._targets(identifier) if t["target"] == target), None)
        if found is None:
            raise ValueError("No release is waiting for review.")
        return found

    def validate(self, identifier: str, target: str) -> dict[str, Any]:
        """Send the proposed release of a target through the download queue."""
        with self._busy:
            row = self._row(identifier)
            if row["held_by"]:
                source = row["held_by"].partition(":")[0].title()
                raise ValueError(
                    f"{source} gère encore ce suivi : il démarre quand {source} s'arrête."
                )
            release = self._target_row(identifier, target)["release"]
            if release.get("protocol") == "usenet":
                release = self.f._send_usenet(row, release, target)
                self._mark_sent(identifier, target, release, False)
                return {**self.follow(identifier), "job": None, "queue_key": None}
            key = self.f._enqueue(row, release, target=target)
            self._mark_sent(identifier, target, release, False)
            from torrentlinker.web.operations import JobRequest

            service = self.f.service
            runner = service.for_client(row["client"])
            request = JobRequest(kind="send-queue", hashes=[release["hash"]])
            job = service.jobs.submit(
                "search-send-queue",
                lambda stop, progress: runner.run(request, stop, progress),
                client_id=row["client"],
                parameters=request.model_dump(),
            )
            return {**self.follow(identifier), "job": job, "queue_key": key}

    def ignore(self, identifier: str, target: str) -> dict[str, Any]:
        """Remember the proposed release as rejected for this follow, and look again."""
        with self._busy:
            row = self._row(identifier)
            found = self._target_row(identifier, target)
            with self.lock, self.db:
                self.db.execute(
                    "INSERT OR IGNORE INTO follow_rejected VALUES (?,?)",
                    (identifier, found["release"]["hash"]),
                )
            self.f._unqueue(row, found["release"]["hash"])
            self.refresh(identifier)
            return self.follow(identifier)

    def search_now(self, identifier: str) -> dict[str, Any]:
        with self._busy:
            self.refresh(identifier, search=True)
            return self.follow(identifier)

    # -- Running -----------------------------------------------------------------------------

    def _review_sent(self, row: dict[str, Any], queue: dict[str, tuple[str, str]]) -> None:
        """Each release sent that has cleanly failed (refused, stalled, or holding a file that
        can run) is blocked and the next best is chosen, when the follow's switch is on; off,
        the failure waits for the Owner. `Follows.judge` decides, as for films and series."""
        for sent in self._sent(row["id"]):
            if sent["adopted"]:  # another app's download: its own failure is not ours
                continue
            with self._busy:
                if not any(s["hash"] == sent["hash"] for s in self._sent(row["id"])):
                    continue
                with self.lock:
                    found = self.db.execute(
                        "SELECT watch FROM owner_books_watch WHERE follow=? AND hash=?",
                        (row["id"], sent["hash"]),
                    ).fetchone()
                watch = json.loads(found["watch"]) if found else {}
                if watch.get("done"):
                    continue
                reason, update = self.f.judge(row["client"], sent["hash"], watch, queue)
                if update is not None:
                    with self.lock, self.db:
                        self.db.execute(
                            "INSERT OR REPLACE INTO owner_books_watch VALUES (?,?,?)",
                            (row["id"], sent["hash"], json.dumps(update)),
                        )
                if not reason:
                    continue
                if not row["retry"]:
                    if row["note"] != "failed":
                        self._note(row["id"], "failed", reason)
                    continue
                with self.lock, self.db:
                    self.db.execute(
                        "INSERT OR IGNORE INTO follow_rejected VALUES (?,?)",
                        (row["id"], sent["hash"]),
                    )
                    self.f.block_dangerous(sent["hash"], reason)
                    for table in ("owner_books_sent", "owner_books_watch"):
                        self.db.execute(
                            f"DELETE FROM {table} WHERE follow=? AND hash=?",
                            (row["id"], sent["hash"]),
                        )
                if watch.get("usenet"):
                    self.f.usenet_remove(row["client"], watch["usenet"])
                else:
                    self.f._withdraw(row, sent["hash"], queue)
                self.refresh(row["id"])

    def tick(self) -> int:
        """Every book follow reads the Catalogues and RSS. Returns how many were read."""
        read = 0
        queue = self.f._queue_status()
        for row in self._rows():
            if row["held_by"]:  # a Source still manages this artist
                continue
            self._review_sent(row, queue.get(row["client"], {}))
            self.refresh(row["id"])
            read += 1
        return read

    # -- Workspace ---------------------------------------------------------------------------

    def request(self, parts: list[str], body: dict[str, Any], method: str):
        if not parts:
            if method == "GET":
                return self.listing()
            if method == "POST":
                return self.create(body)
        if len(parts) == 1 and method == "DELETE":
            self.remove(parts[0])
            return {"deleted": parts[0]}
        if len(parts) == 1 and method in ("PATCH", "POST"):
            return self.update(parts[0], body)
        if len(parts) == 2 and method == "POST":
            if parts[1] == "search":
                return self.search_now(parts[0])
            if parts[1] in ("validate", "ignore"):
                action = self.validate if parts[1] == "validate" else self.ignore
                return action(parts[0], str(body.get("target") or ""))
        raise ValueError("Unknown book follow operation.")


def _openlibrary(follows) -> Any:
    from torrentlinker.edition_catalogue import FILENAME
    from torrentlinker.openlibrary_books import OpenLibrary

    return OpenLibrary(follows.service.setup.path.with_name(FILENAME))
