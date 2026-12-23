"""Media's tracker rows: films on c411 whose release scores well, films only.

"Available on the tracker" is c411's latest film releases the library does not have: one
listing request returns a hundred releases with the runtime and tags ReleaseScore needs.
"Better versions on the tracker" costs no request: a library film knows its own duration,
and the Catalogue knows every release's name and size, so each film is scored locally
against its file. Both are cached; the rows are drawn from the cache.
"""

from __future__ import annotations

import json
import re
import threading
import time
from collections.abc import Callable
from dataclasses import asdict
from functools import lru_cache
from pathlib import Path
from typing import Any
from urllib.parse import urljoin

import httpx
from guessit import guessit

from torrentlinker import media_artwork
from torrentlinker.film_names import volume_title
from torrentlinker.trackers import DEFAULT_TRACKER, tracker, valid_order

LATEST_PAGES = 20  # at most this many listing pages per refresh; known releases end it sooner
RUN_INTERVAL = 600  # seconds between two refreshes of the same client
LATEST_KEEP = 30 * 86400  # a latest release stays suggested for a month
UPGRADES_RECHECK = 86400  # a library film is scored against the Catalogue daily
UPGRADE_MARGIN = 5  # an upgrade scores at least this much more than the file on disk
ROW_LIMIT = 60


def plain(value: Any) -> str:
    """A title compared without case, accents or punctuation."""
    import unicodedata

    value = unicodedata.normalize("NFKD", str(value)).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", " ", value.lower()).strip()


def film_key(title: str, year: str) -> str:
    return json.dumps([plain(title), str(year or "")])


@lru_cache(maxsize=16384)
def _download_film_key(name: str) -> str:
    if not re.search(r"(?<![0-9])(?:18|19|20)[0-9]{2}(?![0-9])", name):
        return ""
    parsed = guessit(name)
    if parsed.get("type") == "movie" and parsed.get("year") and parsed.get("title"):
        return film_key(volume_title(parsed, name), str(parsed["year"]))
    return ""


class TrackerRows:
    """Mixed into MediaLibrary, which provides db, lock, agent, artwork and cache_artwork."""

    db: Any
    lock: Any
    reading: Any

    # -- Cache ------------------------------------------------------------------------------

    def _tracker_cache(self, client_id, kind: str) -> dict[str, dict[str, Any]]:
        prefix = f"{kind}:{client_id}:"
        with self.lock:
            rows = self.db.execute(
                "SELECT key, body FROM media_options WHERE key LIKE ?", (prefix + "%",)
            ).fetchall()
        return {row[0][len(prefix) :]: json.loads(row[1]) for row in rows}

    def tracker_saves(self) -> int:
        """Grows with every saved suggestion, so a quiet scan knows to redraw the rows."""
        return getattr(self, "_tracker_saved", 0)

    def _tracker_save(self, client_id, kind: str, key: str, entry: dict[str, Any]) -> None:
        self._tracker_saved = self.tracker_saves() + 1
        entry["cache_key"] = f"{kind}:{client_id}:{key}"
        with self.lock, self.db:
            self.db.execute(
                "INSERT OR REPLACE INTO media_options VALUES (?,?)",
                (entry["cache_key"], json.dumps(entry)),
            )

    # -- What the library holds -------------------------------------------------------------

    def _downloading_films(self, client_id, setup) -> tuple[set[str], set[str]]:
        """Use the selected client's queue and observed inventory without network I/O."""
        from torrentlinker.download_queue import entries

        observed = self.agent.for_client(client_id).observed  # type: ignore[attr-defined]
        releases = [(e.candidate.infohash, e.candidate.title) for e in entries(setup.store)]
        releases.extend((torrent.hash, torrent.name) for torrent in observed)
        return (
            {h.lower() for h, _ in releases if h},
            {key for _, name in releases if (key := _download_film_key(name))},
        )

    def _library_films(self, client_id) -> dict[str, dict[str, Any]]:
        """Library films by title and year, with their files and durations."""
        with self.reading() as db:
            rows = db.execute(
                "SELECT m.id, m.path, m.size, m.body, d.body AS details FROM media_items m "
                "LEFT JOIN media_options d ON d.key='c411-details:' || "
                "lower(json_extract(m.body,'$.release_details')) WHERE m.client=?",
                (client_id,),
            ).fetchall()
        films: dict[str, dict[str, Any]] = {}
        for row in rows:
            body = json.loads(row["body"])
            if body.get("kind") != "video" or body.get("series") or body.get("anime"):
                continue
            title, year = (body.get("title") or "").strip(), str(body.get("year") or "")
            facts = json.loads(row["details"]) if row["details"] else {}
            if str(facts.get("type") or "movie").lower() != "movie":
                facts = {}
            title = facts.get("title") or title
            year = str(facts.get("year") or facts.get("releaseDate") or year)[:4]
            runtime = str(facts.get("runtime") or "")
            if not title:
                continue
            film = films.setdefault(film_key(title, year), {"title": title, "year": year})
            film.setdefault("files", []).append(
                {
                    "id": row["id"],
                    "name": row["path"].replace("\\", "/").rsplit("/", 1)[-1],
                    "size": row["size"],
                    "minutes": round((body.get("duration") or 0) / 60)
                    or (int(runtime) if runtime.isdecimal() else 0),
                }
            )
            for name in ("genre", "rating", "description"):
                film.setdefault(name, body.get(name))
        return films

    # -- Scoring ----------------------------------------------------------------------------

    def _score(self, preferences, name: str, size: int, facts: dict[str, Any]) -> dict[str, Any]:
        from torrentlinker.release_score.estimate import estimate
        from torrentlinker.release_score.service import score

        return score(estimate(name, size, self._with_language(facts)), preferences)

    def _with_language(self, facts: dict[str, Any]) -> dict[str, Any]:
        """The facts with the film's or series' original language as `vo`, when the index
        knows it (by TMDb id, else by title and year), so ReleaseScore can skip the MULTI
        criterion for a French original."""
        if facts.get("vo"):
            return facts
        kind = "tv" if facts.get("kind") == "tv" else "movie"
        language = self.original_language(
            kind,
            str(facts.get("tmdb") or facts.get("tmdb_id") or ""),
            str(facts.get("title") or ""),
            str(facts.get("year") or ""),
        )
        return {**facts, "vo": language} if language else facts

    def want_language(self, kind: str, tmdb_id: str) -> None:
        """Queue a TMDb id whose original language is unknown for the next metadata refresh.
        Nothing is asked of TMDb here: scoring never waits for the network."""
        queue = self.__dict__.setdefault("_language_wanted", {"movie": set(), "tv": set()})
        queue[kind].add(tmdb_id)

    def language_due(self, kind: str) -> list[str]:
        """The queued ids of a kind, taken off the queue (scoring queues them again if the
        refresh could not read them)."""
        queue = self.__dict__.setdefault("_language_wanted", {"movie": set(), "tv": set()})
        due = sorted(queue[kind])
        queue[kind].clear()
        return due

    def original_language(self, kind: str, tmdb: str = "", title: str = "", year: str = "") -> str:
        """TMDb's original_language of a film (`movie`) or series (`tv`) from the index; "" when
        unknown. A row stored before the column existed queues its id for a refresh."""
        meta, named = (
            ("series_meta", "series_title") if kind == "tv" else ("film_meta", "film_title")
        )
        key = None
        if not tmdb and title:
            from torrentlinker.tracker_series import series_key

            key = series_key(title, year) if kind == "tv" else film_key(title, year)
        with self.lock:
            if key is not None:
                found = self.db.execute(f"SELECT tmdb FROM {named} WHERE tkey=?", (key,)).fetchone()
                tmdb = found[0] if found else ""
            if not tmdb:
                return ""
            row = self.db.execute(
                f"SELECT original_language FROM {meta} WHERE tmdb=?", (tmdb,)
            ).fetchone()
        if row is None:
            return ""
        if row[0] is None:
            self.want_language(kind, tmdb)
            return ""
        return str(row[0])

    def _latest(
        self, setup, indexer, known: set[str], stop: threading.Event
    ) -> tuple[dict[str, dict[str, Any]], str]:
        """Each film's readable releases on c411's latest listing pages, newest first.

        The first refresh reads up to LATEST_PAGES pages; later ones stop at the first page
        holding a release already known, since everything after it was read before. What was
        read is kept when c411 asks to wait part-way.
        """
        from torrentlinker.indexer import KeyRefused, RateLimited
        from torrentlinker.release_score.estimate import estimate
        from torrentlinker.torrent_search import native_search

        found: dict[str, dict[str, Any]] = {}
        params = {"category": "1", "sortBy": "createdAt", "sortOrder": "desc"}
        for page_number in range(1, LATEST_PAGES + 1):
            if stop.is_set():
                return found, "cancelled"
            try:
                page = native_search(indexer, params, page_number)
            except KeyRefused:
                return found, "refused"
            except RateLimited:
                return found, "limit"
            for candidate in page.rows:
                listing = page.details.get(candidate.infohash or "")
                if listing is None or listing.kind != "movie" or not listing.title:
                    continue
                facts = asdict(listing)
                if estimate(candidate.title, candidate.size, facts) is None:
                    continue  # ReleaseScore cannot read this release at all
                key = film_key(listing.title, str(listing.year or ""))
                entry = found.setdefault(
                    key,
                    {
                        "at": time.time(),
                        "title": listing.title,
                        "year": str(listing.year or ""),
                        "facts": facts,
                        "releases": [],
                    },
                )
                entry["releases"].append(
                    {
                        "hash": candidate.infohash,
                        "name": candidate.title,
                        "size": candidate.size,
                        "seeders": candidate.seeders,
                        "category": candidate.categories[0] if candidate.categories else None,
                        "published_at": candidate.published_at,
                    }
                )
            if not page.has_more or any(c.infohash in known for c in page.rows):
                break
        return found, "complete"

    def _upgrade(self, setup, film: dict[str, Any]) -> dict[str, Any]:
        """The film's best Catalogue release, scored with the film's own duration."""
        minutes = max((f["minutes"] for f in film["files"]), default=0)
        entry: dict[str, Any] = {"at": time.time(), "title": film["title"], "year": film["year"]}
        if minutes <= 0:
            return entry
        wanted = plain(film["title"])
        words = [w for w in wanted.split() if len(w) > 1][:6]
        releases = []
        # Both Trackers' Catalogues (ADR-0025); each release says which one it is on.
        for site in self._catalogue_trackers(setup):
            for row in self._site_store(setup, site).catalogue_titled(words, limit=60):
                if not 2000 <= (row.category or 0) <= 2999:
                    continue
                if film["year"] and film["year"] not in row.title:
                    continue  # cheap before guessing the name
                guessed = guessit(row.title, {"type": "movie"})
                if plain(guessed.get("title") or "") != wanted:
                    continue
                release = {
                    "hash": row.infohash.lower(),
                    "name": row.title,
                    "size": row.size,
                    "seeders": row.seeders,
                    "category": row.category,
                }
                if site != DEFAULT_TRACKER:  # c411's entries stay as they always were
                    release.update(tracker=site, download_url=row.download_url)
                releases.append(release)
        entry.update(
            releases=releases,
            files=[{"name": f["name"], "size": f["size"]} for f in film["files"]],
            library_id=film["files"][0]["id"],
            facts={
                "title": film["title"],
                "year": film["year"],
                "runtime": minutes,
                "kind": "movie",
                "tags": [],
                "genres": [g.strip() for g in str(film.get("genre") or "").split(",") if g],
                "rating": film.get("rating"),
                "overview": film.get("description") or "",
                "tmdb": str(film.get("tmdb_id") or ""),
            },
        )
        return entry

    def tracker_refresh(self, client_id, setup, stop: threading.Event) -> str:
        """Read c411's latest releases, then score library films against the Catalogue.

        The refresh waits ten minutes only after one has finished: a cancelled scan leaves
        nothing to wait for, and the local pass resumes with the films it had not reached.
        """
        gate = "tracker-run:" + client_id
        with self.lock:
            saved = self.db.execute(
                "SELECT body FROM media_options WHERE key=?", (gate,)
            ).fetchone()
        if saved and time.time() - json.loads(saved[0]) < RUN_INTERVAL:
            return "waiting"
        status = self._refresh_latest(client_id, setup, stop)
        self._tracker_status_save(client_id, status)
        if stop.is_set():
            return "cancelled"
        # Upgrades: local only, every film whose answer is a day old or missing.
        library = self._library_films(client_id)
        upgrades = self._tracker_cache(client_id, "tracker-upgrade")
        for key, film in library.items():
            if stop.is_set():
                return "cancelled"
            cached = upgrades.get(key, {})
            minutes = max(f["minutes"] for f in film["files"])
            if time.time() - cached.get("at", 0) > UPGRADES_RECHECK or minutes != cached.get(
                "facts", {}
            ).get("runtime", 0):
                self._tracker_save(client_id, "tracker-upgrade", key, self._upgrade(setup, film))
        with self.lock, self.db:
            self.db.execute(
                "INSERT OR REPLACE INTO media_options VALUES (?,?)", (gate, json.dumps(time.time()))
            )
        return status

    def _tracker_status_save(self, client_id, status: str) -> None:
        with self.lock, self.db:
            self.db.execute(
                "INSERT OR REPLACE INTO media_options VALUES (?,?)",
                ("tracker-status:" + client_id, json.dumps(status)),
            )

    def _tracker_status(self, client_id) -> str:
        """How the last read of c411's listing ended; "" before the first one."""
        with self.lock:
            saved = self.db.execute(
                "SELECT body FROM media_options WHERE key=?", ("tracker-status:" + client_id,)
            ).fetchone()
        return json.loads(saved[0]) if saved else ""

    def _refresh_latest(self, client_id, setup, stop: threading.Event) -> str:
        """Available: c411's latest film releases, newest first."""
        try:
            indexer = setup.indexer()
        except Exception:
            return "off"
        if not indexer.is_c411:
            return "off"
        known = self._tracker_cache(client_id, "tracker-new")
        hashes = {r["hash"] for entry in known.values() for r in entry.get("releases") or []}
        try:
            with indexer.background(stop):
                latest, status = self._latest(setup, indexer, hashes, stop)
        except Exception:
            return "unreachable"
        for key, entry in latest.items():
            fresh = {release["hash"] for release in entry["releases"]}
            entry["releases"] += [
                release
                for release in known.get(key, {}).get("releases", [])
                if release["hash"] not in fresh
            ]
            self._tracker_save(client_id, "tracker-new", key, entry)
        with self.lock, self.db:
            for key, entry in known.items():
                if time.time() - entry.get("at", 0) > LATEST_KEEP and key not in latest:
                    self.db.execute("DELETE FROM media_options WHERE key=?", (entry["cache_key"],))
        return status

    # -- Rows -------------------------------------------------------------------------------

    def enrich_catalogue_cards(self, store, kind: str, stop: threading.Event) -> int:
        """Fill work facts from seeded C411 releases already indexed under the same hash."""
        from torrentlinker.torrent_search import parse_listing_row

        changes = 0
        for page in store.video_metadata_pages(kind):
            if stop.is_set():
                break
            listings = {h: parse_listing_row(item) for h, item in page.items()}
            # The write lock is held for one chunk at a time, so a player's report or a
            # listing waits for twenty releases at most, not for the whole page.
            hashes = list(listings)
            for start in range(0, len(hashes), 20):
                chunk = {h: listings[h] for h in hashes[start : start + 20]}
                changes += self._enrich_card_page(kind, chunk)
        return changes

    def _enrich_card_page(self, kind, page) -> int:
        if not page:
            return 0
        table = {"movie": "film", "tv": "series"}[kind]
        changes = 0
        marks = ",".join("?" for _ in page)
        with self.lock, self.db:
            releases = self.db.execute(
                f"SELECT infohash, tkey, year FROM {table}_release WHERE tracker='c411'"
                f" AND manual='' AND tkey<>'' AND infohash IN ({marks}) ORDER BY infohash",
                list(page),
            ).fetchall()
            for infohash, key, year in releases:
                listing = page[infohash]
                if (
                    listing.kind != kind
                    or not listing.title
                    or (listing.year and year and str(listing.year) != year)
                ):
                    continue
                facts = {
                    "title": listing.title,
                    "year": str(listing.year or ""),
                    "original_title": listing.original_title,
                    "overview": listing.overview,
                    "genres": json.dumps(listing.genres, ensure_ascii=False),
                    "poster": listing.poster_url,
                }
                if kind == "movie":
                    facts["runtime"] = listing.runtime or 0
                existing = self.db.execute(
                    f"SELECT * FROM {table}_c411 WHERE tkey=?", (key,)
                ).fetchone()
                # An ambiguous yearless title can refer to several works. Never mix
                # credits or descriptive fields across conflicting titles or years.
                if existing and (
                    (existing["year"] and listing.year and existing["year"] != str(listing.year))
                    or existing["title"]
                    and {
                        plain(existing["title"]),
                        plain(existing["original_title"]),
                    }.isdisjoint({plain(listing.title), plain(listing.original_title)} - {""})
                ):
                    continue
                if existing is None:
                    columns = ", ".join(facts)
                    values = ", ".join("?" for _ in facts)
                    self.db.execute(
                        f"INSERT INTO {table}_c411(tkey,{columns},source,fetched)"
                        f" VALUES(?,{values},?,?)",
                        (key, *facts.values(), infohash, time.time()),
                    )
                    changes += 1
                else:
                    missing = {
                        k: v
                        for k, v in facts.items()
                        if v and v != "[]" and existing[k] in (None, "", 0, "[]")
                    }
                    if missing:
                        assignments = ", ".join(f"{k}=?" for k in missing)
                        self.db.execute(
                            f"UPDATE {table}_c411 SET {assignments} WHERE tkey=?",
                            (*missing.values(), key),
                        )
                        changes += 1
                credits = {
                    "director": ", ".join(listing.directors),
                    "actors": ", ".join(listing.cast),
                    "audience_score": listing.rating,
                }
                credits = {k: v for k, v in credits.items() if v}
                if credits:
                    # Keep the first source stable across alternate encodes. A later
                    # observation from that source can refresh its audience score.
                    changes += self.db.execute(
                        "INSERT INTO catalogue_credits(kind,tkey,source,body) VALUES(?,?,?,?)"
                        " ON CONFLICT(kind,tkey) DO UPDATE SET"
                        " body=json_patch(body,excluded.body)"
                        " WHERE source=excluded.source"
                        " AND body<>json_patch(body,excluded.body)",
                        (
                            kind,
                            key,
                            infohash,
                            json.dumps(credits, ensure_ascii=False, separators=(",", ":")),
                        ),
                    ).rowcount
        return changes

    @staticmethod
    def _site_store(setup, site: str):
        return setup.store if site == DEFAULT_TRACKER else setup.store.for_tracker(site)

    def _catalogue_trackers(self, setup) -> list[str]:
        """The Trackers whose Catalogue holds something, in the Owner's Tracker order."""
        if not hasattr(setup.store, "for_tracker"):
            return [DEFAULT_TRACKER]
        order = valid_order(getattr(setup.settings, "tracker_order", None))
        return [
            t for t in order if t == DEFAULT_TRACKER or self._site_store(setup, t).catalogue_size()
        ]

    def _best(
        self, preferences, entry: dict[str, Any], order: list[str] | None = None
    ) -> dict[str, Any] | None:
        """The entry's best release under the current profile, so a new profile applies at once.

        ReleaseScore decides first; a tie goes to the Tracker first in the Owner's order, then
        to the better seeded release (ADR-0025)."""
        rank = {t: i for i, t in enumerate(valid_order(order))}

        def preference(release: dict[str, Any]) -> tuple[float, int, int]:
            return (
                release["score"],
                -rank.get(release.get("tracker", DEFAULT_TRACKER), len(rank)),
                release["seeders"],
            )

        best = None
        for release in entry.get("releases") or []:
            result = self._score(preferences, release["name"], release["size"], entry["facts"])
            if result.get("score") is None:
                continue
            scored = {**release, "score": result["score"], "color": result.get("color", "")}
            if best is None or preference(scored) > preference(best):
                best = scored
        return best

    def _upgrade_pick(
        self, preferences, entry: dict[str, Any], order, threshold: float, target: str = "",
        accept: Callable[[dict[str, Any]], bool] | None = None,
    ) -> tuple[dict[str, Any], float] | None:  # fmt: skip
        """The entry's best release and the score of the film's own file, when the release
        beats the file by the margin and reaches the threshold."""
        if target:
            wanted = int(target[:-1])
            facts = entry["facts"]
            if any(
                self._height(f["name"], f["size"], facts) >= wanted
                for f in entry.get("files") or []
            ):
                return None  # the film's own file already reaches the target
            entry = {
                **entry,
                "releases": [
                    r
                    for r in entry.get("releases") or []
                    if self._height(r["name"], r["size"], facts) <= wanted
                    and (accept is None or accept(r))
                ],
            }
        elif accept is not None:
            entry = {**entry, "releases": [r for r in entry.get("releases") or [] if accept(r)]}
        best = self._best(preferences, entry, order)
        if not best or best["score"] < threshold:
            return None
        own = max(
            (
                self._score(preferences, f["name"], f["size"], entry["facts"]).get("score") or 0
                for f in entry.get("files") or []
            ),
            default=0,
        )
        return (best, own) if best["score"] >= own + UPGRADE_MARGIN else None

    @staticmethod
    def _height(name: str, size: int, facts: dict[str, Any]) -> float:
        from torrentlinker.release_score.estimate import estimate

        return float((estimate(name, size, facts) or {}).get("h") or 0)

    def better_version(
        self, client_id, setup, keys: list[str], *, target: str = "",
        accept: Callable[[dict[str, Any]], bool] | None = None,
    ) -> dict[str, Any] | None:  # fmt: skip
        """What Better versions suggests for the first of these library films: the release's
        hash and name, its score and the score of the film's own file."""
        from torrentlinker.release_score.preferences import Preferences

        preferences = setup.settings.release_score
        threshold = Preferences.model_validate(preferences).threshold
        library = self._library_films(client_id)
        known = self._tracker_cache(client_id, "tracker-upgrade")
        for key in keys:
            if key not in library or key not in known:
                continue
            found = self._upgrade_pick(
                preferences, known[key], setup.settings.tracker_order, threshold, target, accept
            )
            if found:
                best, own = found
                return {"film": key, "hash": best["hash"], "name": best["name"],
                        "score": best["score"], "own_score": own}  # fmt: skip
        return None

    def tracker_rows(
        self, client_id, setup, *, offset=0, limit=ROW_LIMIT, q=""
    ) -> dict[str, dict[str, Any]]:
        """The two rows by key, drawn from the cache and scored with the current profile.

        With c411 as Indexer both rows always show: "loading" until a refresh has filled
        the cache, "empty" when no release reaches the threshold.
        """
        from urllib.parse import urlsplit

        from torrentlinker.release_score.preferences import Preferences

        if urlsplit(setup.settings.indexer.url).hostname != "c411.org":
            return {}
        preferences = setup.settings.release_score
        order = setup.settings.tracker_order
        threshold = Preferences.model_validate(preferences).threshold
        library = self._library_films(client_id)
        latest = self._tracker_cache(client_id, "tracker-new")
        known = self._tracker_cache(client_id, "tracker-upgrade")
        hashes, downloading = (
            self._downloading_films(client_id, setup) if latest else (set(), set())
        )
        available = []
        for key, entry in latest.items():
            if (
                key in library
                or key in downloading
                or any((r.get("hash") or "").lower() in hashes for r in entry.get("releases", []))
            ):
                continue
            best = self._best(preferences, entry, order)
            if best and best["score"] >= threshold:
                available.append(self._tracker_item(entry, best))
        # The newest first, as in a "recently added" row.
        available.sort(key=lambda item: -(item["tracker"]["published_at"] or 0))
        upgrades = []
        for key, entry in known.items():
            found = (
                self._upgrade_pick(preferences, entry, order, threshold) if key in library else None
            )
            if found:
                best, own = found
                item = self._tracker_item(entry, best)
                item["tracker"].update(own_score=own)
                upgrades.append(item)
        upgrades.sort(key=lambda item: -item["tracker"]["score"])
        status = self._tracker_status(client_id)
        # Why a row has nothing yet: no key, c411 asking to wait, or c411 not answering.
        reason = (
            "key"
            if not setup.secrets.get("indexer-api-key")
            else status
            if status in {"limit", "refused", "unreachable"}
            else ""
        )
        rows = {}
        for key, items, cached in (("tracker", available, latest), ("upgrades", upgrades, known)):
            if q:
                items = [item for item in items if plain(q) in plain(item["title"])]
            state = "ready" if items else "empty" if cached else "loading"
            if state == "loading" and reason:
                state = "unavailable"
            elif state == "loading" and status in {"complete", "waiting"}:
                state = "empty"
            rows[key] = {
                "key": key,
                "title": "",
                "filters": {
                    "tracker": key,
                    "view": "tracker-upgrades" if key == "upgrades" else "tracker-available",
                },
                "total": len(items),
                "rows": items[offset : offset + limit],
                "state": state,
                "reason": reason if state == "unavailable" else "",
                "threshold": threshold,
            }
        return rows

    @staticmethod
    def _tracker_item(entry: dict[str, Any], best: dict[str, Any]) -> dict[str, Any]:
        facts = entry.get("facts") or {}
        return {
            "id": "tracker-" + best["hash"],
            "kind": "video",
            "title": facts.get("title") or entry.get("title") or best["name"],
            "year": str(facts.get("year") or entry.get("year") or ""),
            "rating": facts.get("rating"),
            "genre": ", ".join(facts.get("genres") or []),
            "description": facts.get("overview") or "",
            "duration": (facts.get("runtime") or 0) * 60,
            "artwork_url": "tracker" if facts.get("poster_url") or entry.get("library_id") else "",
            "available": True,
            "tracker": {
                **({"site": best["tracker"]} if best.get("tracker") else {}),
                "hash": best["hash"],
                "name": best["name"],
                "size": best["size"],
                "seeders": best["seeders"],
                "score": best["score"],
                "color": best.get("color", ""),
                "published_at": best.get("published_at"),
            },
        }

    def tracker_entry(self, client_id, infohash: str) -> dict[str, Any]:
        # Only the suggestions naming this hash are parsed: a scan asks for each poster, and
        # reading every suggestion each time held Médias for a minute on about 1,200 of them.
        for kind in ("tracker-new", "tracker-upgrade"):
            with self.lock:
                rows = self.db.execute(
                    "SELECT body FROM media_options WHERE key LIKE ? AND instr(body, ?) > 0",
                    (f"{kind}:{client_id}:%", infohash),
                ).fetchall()
            for (body,) in rows:
                entry = json.loads(body)
                for release in entry.get("releases") or []:
                    if release["hash"] == infohash:
                        return {**entry, "release": release}
        # A Catalogue release the film index lists, though no suggestion names it.
        found = self.film_release(infohash)  # type: ignore[attr-defined]
        if found is not None:
            return found
        # A season pack, Intégrale or episode of a Tracker Series.
        series = self.series_release_entry(infohash)  # type: ignore[attr-defined]
        if series is not None:
            return series
        album = self.browse.album_release(infohash)  # type: ignore[attr-defined]
        if album is not None:
            return album
        raise ValueError("This tracker release is no longer suggested.")

    def tracker_poster_entries(self, client_id) -> list[dict[str, Any]]:
        """New suggestions with a TMDb poster, as `{"hash": ..., "entry": ...}`; the scan caches
        their posters from the entry it already read."""
        found = []
        for entry in self._tracker_cache(client_id, "tracker-new").values():
            poster = (entry.get("facts") or {}).get("poster_url") or ""
            if entry.get("releases") and poster.startswith("https://image.tmdb.org/"):
                found.append({"hash": entry["releases"][0]["hash"], "entry": entry})
        return found

    def tracker_artwork(
        self, client_id, infohash: str, entry: dict[str, Any] | None = None, *, for_variant=False
    ):
        """An upgrade shows the library film's poster; a new film its c411 poster, once."""
        entry = entry if entry is not None else self.tracker_entry(client_id, infohash)
        if entry.get("library_id"):
            try:  # the library film's own poster, while it is where the list last saw it
                found = self.artwork(client_id, entry["library_id"], for_variant=for_variant)  # type: ignore[attr-defined]
            except (KeyError, ValueError, LookupError):
                found = None  # renamed or moved since: its id changed
            if not found and (sizes := [f.get("size") for f in entry.get("files") or []]):
                # The same file under its new name: found again by its exact size.
                with self.lock:  # type: ignore[attr-defined]
                    rows = self.db.execute(  # type: ignore[attr-defined]
                        "SELECT id FROM media_items WHERE client=? AND size=?",
                        (client_id, sizes[0]),
                    ).fetchall()
                if len(rows) == 1:
                    try:
                        found = self.artwork(client_id, rows[0][0], for_variant=for_variant)  # type: ignore[attr-defined]
                    except (KeyError, ValueError, LookupError):
                        found = None
            if found:
                return found
        poster = (entry.get("facts") or {}).get("poster_url") or ""
        if not poster.startswith("https://image.tmdb.org/"):
            return None
        if not entry.get("artwork"):
            with media_artwork.download_lock(entry["cache_key"]):
                with self.lock:
                    saved = self.db.execute(
                        "SELECT body FROM media_options WHERE key=?", (entry["cache_key"],)
                    ).fetchone()
                if saved and json.loads(saved[0]).get("artwork"):
                    entry["artwork"] = json.loads(saved[0])["artwork"]  # downloaded meanwhile
                else:
                    from torrentlinker.assistant.images import fetch_image

                    data, _ = fetch_image(poster)
                    entry["artwork"] = self.cache_artwork(data)  # type: ignore[attr-defined]
                    entry.pop("release", None)
                    with self.lock, self.db:
                        self.db.execute(
                            "INSERT OR REPLACE INTO media_options VALUES (?,?)",
                            (entry["cache_key"], json.dumps(entry)),
                        )
        image = entry["artwork"]
        # Either suffix: masters written before posters became WebP are still read.
        if not re.fullmatch(r"asset:[a-f0-9]{64}\.(png|webp)", image):
            return None
        return self.agent.setup.path.parent / "media-artwork" / image[6:]  # type: ignore[attr-defined]

    def tracker_enqueue(
        self, client_id, setup, infohash: str, folder: Path | None = None, *, follow_id: str = ""
    ) -> dict[str, Any]:
        """Queue the suggested release, as Search does; nothing starts until the queue is sent."""
        from torrentlinker.catalogue_sync import download_url
        from torrentlinker.download_queue import enqueue
        from torrentlinker.indexer import Candidate

        best = self.tracker_entry(client_id, infohash)["release"]
        category = best.get("category")
        if folder is None and setup.download_folder(category) is None:
            raise ValueError(
                "Choose a Download Folder for this category in Settings before queueing."
            )
        site = best.get("tracker", DEFAULT_TRACKER)
        indexer = setup.indexer() if site == DEFAULT_TRACKER else setup.tracker_indexer(site)
        store = self._site_store(setup, site)
        if site == DEFAULT_TRACKER and not indexer.is_c411:
            # The primary slot can be a private Torznab endpoint. Older suggestions
            # store only the hash; the catalogue still holds its own redacted enclosure.
            row = store.catalogue_row(infohash)
            if row is None or not row.download_url:
                raise ValueError("This release has no download link from its Indexer.")
            url = urljoin(indexer.url, indexer.unredact(row.download_url))
            endpoint, target = httpx.URL(indexer.url), httpx.URL(url)
            if (
                target.scheme not in {"http", "https"}
                or target.scheme != endpoint.scheme
                or target.netloc != endpoint.netloc
                or target.userinfo
            ):
                raise ValueError("This release's download link is outside its Indexer.")
            details = row.details_url
        else:
            url = indexer.unredact(best.get("download_url") or download_url(infohash))
            details = f"{tracker(site).origin}/torrents/{infohash}"
        candidate = Candidate(
            best["name"],
            best["size"],
            url,
            best["seeders"],
            infohash,
            details,
            categories=(category,) if category is not None else (),
        )
        added = enqueue(
            store,
            indexer,
            candidate,
            folder or setup.verified_download_folder(category),
            origin={"follow": follow_id, "upgrade": True} if follow_id else None,
        )
        return {"queued": bool(added), "title": best["name"], "tracker": site}

    def tracker_download(
        self, client_id, setup, infohash: str, folder: Path | None = None
    ) -> dict[str, Any]:
        """Download now: queue the release, then send it to the client as Search's "Start" does."""
        from torrentlinker.web.operations import JobRequest

        result = self.tracker_enqueue(client_id, setup, infohash, folder)
        operations = self.agent.for_client(client_id)  # type: ignore[attr-defined]
        request = JobRequest(kind="send-queue", hashes=[infohash])
        job = self.agent.jobs.submit(  # type: ignore[attr-defined]
            "search-send-queue",
            lambda stop, progress: operations.run(request, stop, progress),
            client_id=client_id,
            parameters=request.model_dump(),
        )
        return {**result, "job": job}
