"""Owner follows of adult titles (#285, ADR-0034): a standing wish for a scene or a film, by its
StashDB or TPDB identity, only with adult content enabled.

A follow carries a StashDB id, a TPDB id, or both. StashDB and TPDB (`adult_identity`) say its
title, studio and year; their API keys are the Owner's credentials, kept in `setup.secrets`.
The Trackers' own listings are read as for books: the Catalogue's adult range (c411's 6000s)
and the releases RSS subscriptions already read. A release is the title:

* verified when its listing states the StashDB or TPDB id of the follow;
* a title match when its name holds the follow's title and studio: shown for review, and never
  downloaded on its own.

The best release (the rules' preferences, then the Indexer order, then seeders) waits for the
Owner's Valider, or goes through the follows' grant (daily limits, disk reserve) when the
follow downloads automatically and the release is verified. Adult titles have no ReleaseScore.

Nothing adult is shown or searched while adult content is off: the listing is empty, a follow
cannot be made or changed, and the tick skips every follow. The routes are the Owner's alone.
"""

from __future__ import annotations

import json
import re
import threading
import uuid
from collections.abc import Callable
from typing import Any

from torrentlinker.adult_identity import SOURCES, Identities, stash_id, tpdb_id
from torrentlinker.feeds import Preferences as Rules
from torrentlinker.feeds import evaluate
from torrentlinker.indexer import Candidate

ADULT_CATEGORY = 6000
FIELDS = (
    "client", "library", "delay", "profile", "auto", "retry", "upgrade", "cutoff", "keep_library",
    "rules", "upgrade_to",
)  # fmt: skip
_KEYS = {
    "stash": ("stashdb", "stash_id", "stashid", "stashdb_id", "stash"),
    "tpdb": ("tpdb", "tpdb_id", "tpdbid", "theporndb", "theporndb_id"),
}
_DISABLED = "Enable adult content in Settings first."


def ids_of(meta: dict[str, Any]) -> dict[str, str]:
    """The StashDB and TPDB ids a listing's metadata states, in its own block or flat."""
    found: dict[str, str] = {}
    for block in (meta, meta.get("adult") if isinstance(meta.get("adult"), dict) else {}):
        lowered = {str(k).lower(): v for k, v in (block or {}).items()}
        for source, names in _KEYS.items():
            for name in names:
                value = lowered.get(name)
                ref = stash_id(value) if source == "stash" else tpdb_id(value)
                if ref and source not in found:
                    found[source] = ref
    return found


def _words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", str(text).casefold())


def titled(name: str, title: str, studio: str) -> bool:
    """Whether a release name holds the title's words in order and the studio's words."""
    words, wanted = _words(name), _words(title)
    if not wanted:
        return False
    start = next((i for i in range(len(words)) if words[i : i + len(wanted)] == wanted), None)
    if start is None:
        return False
    return not studio or "".join(_words(studio)) in "".join(words)


class OwnerAdult:
    def __init__(self, follows) -> None:
        self.f = follows
        self.db, self.lock = follows.db, follows.lock
        self._busy = threading.RLock()
        # StashDB and TPDB, as a factory: tests put a fake here.
        self.client: Callable[[], Any] = lambda: Identities(follows.service.setup.secrets)
        with self.lock, self.db:
            self.db.executescript(
                """
                CREATE TABLE IF NOT EXISTS owner_adult (
                    id TEXT PRIMARY KEY, stash TEXT DEFAULT '', tpdb TEXT DEFAULT '',
                    title TEXT DEFAULT '', studio TEXT DEFAULT '', year TEXT DEFAULT '',
                    client TEXT NOT NULL, library TEXT DEFAULT 'auto', delay INTEGER DEFAULT 0,
                    profile TEXT DEFAULT '', auto INTEGER DEFAULT 0, retry INTEGER DEFAULT 0,
                    upgrade INTEGER DEFAULT 0, cutoff INTEGER DEFAULT 90,
                    upgrade_to TEXT DEFAULT '', rules TEXT DEFAULT '',
                    keep_library INTEGER DEFAULT 0, created REAL, held_by TEXT DEFAULT '',
                    note TEXT DEFAULT '', detail TEXT DEFAULT '');
                CREATE TABLE IF NOT EXISTS owner_adult_target (
                    follow TEXT, target TEXT, first REAL, release TEXT,
                    PRIMARY KEY(follow, target));
                CREATE TABLE IF NOT EXISTS owner_adult_watch (
                    follow TEXT, hash TEXT, watch TEXT, PRIMARY KEY(follow, hash));
                CREATE TABLE IF NOT EXISTS owner_adult_sent (
                    follow TEXT, hash TEXT, target TEXT, name TEXT, size INTEGER, at REAL,
                    auto INTEGER, adopted INTEGER DEFAULT 0, PRIMARY KEY(follow, hash));
                """
            )

    # -- Adult content -----------------------------------------------------------------------

    def enabled(self) -> bool:
        return bool(self.f.service.setup.settings.adult_content)

    def _require(self) -> None:
        if not self.enabled():
            raise ValueError(_DISABLED)

    # -- Reading -----------------------------------------------------------------------------

    @staticmethod
    def _decode(row) -> dict[str, Any]:
        found = dict(row)
        for key in ("auto", "retry", "upgrade", "keep_library"):
            found[key] = bool(found[key])
        found["rules"] = json.loads(found["rules"]) if found.get("rules") else {}
        return found

    def _row(self, identifier: str) -> dict[str, Any]:
        with self.lock:
            row = self.db.execute("SELECT * FROM owner_adult WHERE id=?", (identifier,)).fetchone()
        if row is None or not self.enabled():  # hidden while adult content is off
            raise ValueError("This follow does not exist.")
        return self._decode(row)

    def _rows(self) -> list[dict[str, Any]]:
        if not self.enabled():
            return []
        with self.lock:
            rows = self.db.execute("SELECT * FROM owner_adult ORDER BY created DESC").fetchall()
        return [self._decode(r) for r in rows]

    def by_ref(self, *, stash: str = "", tpdb: str = "") -> dict[str, Any] | None:
        """The follow of this StashDB or TPDB id."""
        for row in self._rows():
            if (stash and row["stash"] == stash) or (tpdb and row["tpdb"] == tpdb):
                return self.follow(row["id"])
        return None

    def listing(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled(),
            "follows": [self._public(r) for r in self._rows()],
            "settings": self.f.settings(),
            "options": self.f.options(),
        }

    def follow(self, identifier: str) -> dict[str, Any]:
        return self._public(self._row(identifier))

    def _public(self, row: dict[str, Any]) -> dict[str, Any]:
        sent = self._sent(row["id"])
        targets = self._targets(row["id"])
        now = self.f.clock()
        state = (
            "managed" if row["held_by"]
            else "found" if any(t["ready_at"] <= now for t in targets)
            else "waiting" if targets
            else "sent" if sent
            else "none"
        )  # fmt: skip
        return {
            "id": row["id"], "stash": row["stash"], "tpdb": row["tpdb"], "title": row["title"],
            "studio": row["studio"], "year": row["year"], "client_id": row["client"],
            "state": state, "library": row["library"], "delay": row["delay"],
            "profile": row["profile"], "auto": row["auto"], "retry": row["retry"],
            "upgrade": row["upgrade"], "cutoff": row["cutoff"], "upgrade_to": row["upgrade_to"],
            "rules": row["rules"], "keep_library": row["keep_library"],
            "held_until_takeover": bool(row["held_by"]),
            "held_source": row["held_by"].partition(":")[0],
            "targets": [
                {**t, "state": "found" if t["ready_at"] <= now else "waiting"} for t in targets
            ],
            "sent": sent, "note": row["note"], "detail": row["detail"],
        }  # fmt: skip

    def _targets(self, identifier: str) -> list[dict[str, Any]]:
        with self.lock:
            rows = self.db.execute(
                "SELECT * FROM owner_adult_target WHERE follow=? ORDER BY target", (identifier,)
            ).fetchall()
            delay = self.db.execute(
                "SELECT delay FROM owner_adult WHERE id=?", (identifier,)
            ).fetchone()
        wait = delay["delay"] if delay else 0
        return [
            {"target": r["target"], "release": json.loads(r["release"]),
             "ready_at": r["first"] + wait * 60}
            for r in rows
        ]  # fmt: skip

    def _sent(self, identifier: str) -> list[dict[str, Any]]:
        with self.lock:
            rows = self.db.execute(
                "SELECT * FROM owner_adult_sent WHERE follow=? ORDER BY at", (identifier,)
            ).fetchall()
        return [
            {k: v for k, v in dict(r).items() if k != "follow"}
            | {"auto": bool(r["auto"]), "adopted": bool(r["adopted"])}
            for r in rows
        ]  # fmt: skip

    # -- Creating and changing ---------------------------------------------------------------

    def create(self, body: dict[str, Any]) -> dict[str, Any]:
        self._require()
        stash, tpdb = stash_id(body.get("stash")), tpdb_id(body.get("tpdb"))
        if (body.get("stash") and not stash) or (body.get("tpdb") and not tpdb):
            raise ValueError("Give a valid StashDB id (a UUID) or TPDB id.")
        if not (stash or tpdb):
            raise ValueError("Give a StashDB or a TPDB id.")
        if existing := self.by_ref(stash=stash, tpdb=tpdb):
            return existing
        client = str(body.get("client_id") or self.f.service.setup.settings.default_client_id)
        self.f.service.setup.settings.profile(client)
        known: dict[str, Any] = {}
        for source, ref in (("stash", stash), ("tpdb", tpdb)):
            if ref and not known and not str(body.get("title") or "").strip():
                try:
                    known = dict(self.client().scene(source, ref))
                except Exception as error:  # noqa: BLE001 - the Owner may give the title
                    if not str(body.get("title") or "").strip():
                        raise ValueError(
                            self.f.service.setup.secrets.redact(str(error)) + " Or give the title."
                        ) from None
        title = str(known.get("title") or body.get("title") or "").strip()[:300]
        if not title:
            raise ValueError("StashDB and TPDB do not know this title: give it.")
        settings = self.f.settings()
        row = {
            "id": uuid.uuid4().hex[:12], "stash": stash, "tpdb": tpdb, "title": title,
            "studio": str(known.get("studio") or body.get("studio") or "")[:200],
            "year": str(known.get("year") or body.get("year") or "")[:4],
            "client": client, "library": "auto", "delay": 0, "profile": "",
            "auto": int(settings["auto"]), "retry": int(settings["retry"]),
            "upgrade": 0, "cutoff": settings["upgrade_cutoff"],
            "keep_library": int(settings["keep_library"]), "created": self.f.clock(),
            "held_by": str(body.get("held_by") or ""), **self.f._checked(body, {}),
        }  # fmt: skip
        with self.lock, self.db:
            self.db.execute(
                f"INSERT INTO owner_adult ({','.join(row)}) VALUES ({','.join('?' * len(row))})",
                list(row.values()),
            )
        self.refresh(row["id"])
        return self.follow(row["id"])

    def update(self, identifier: str, body: dict[str, Any]) -> dict[str, Any]:
        row = self._row(identifier)
        fields = self.f._checked(body, row)
        if fields:
            self._write(identifier, fields)
            self.refresh(identifier)
        return self.follow(identifier)

    def remove(self, identifier: str) -> None:
        self._row(identifier)
        with self.lock, self.db:
            self.db.execute("DELETE FROM owner_adult WHERE id=?", (identifier,))
            for table in ("owner_adult_target", "owner_adult_sent", "owner_adult_watch"):
                self.db.execute(f"DELETE FROM {table} WHERE follow=?", (identifier,))
            self.db.execute("DELETE FROM follow_rejected WHERE follow=?", (identifier,))

    def facts(self, identifier: str) -> dict[str, Any]:
        """The Owner-set fields of a follow, to tell later which one changed."""
        row = self._row(identifier)
        return {k: row[k] for k in FIELDS}

    def adopt(self, identifier: str, infohash: str, name: str) -> bool:
        """A download another app started for this title: the follow counts it as sent, so it
        does not take it again. Nothing is adopted when the follow already sent this torrent."""
        self._row(identifier)
        key = infohash.lower()
        if any(s["hash"] == key for s in self._sent(identifier)):
            return False
        with self.lock, self.db:
            self.db.execute(
                "INSERT OR REPLACE INTO owner_adult_sent (follow, hash, target, name, size, at,"
                " auto, adopted) VALUES (?,?,?,?,0,?,0,1)",
                (identifier, key, json.dumps(["title"]), name, self.f.clock()),
            )
        return True

    def unadopt(self, identifier: str, infohash: str) -> None:
        with self.lock, self.db:
            self.db.execute(
                "DELETE FROM owner_adult_sent WHERE follow=? AND hash=? AND adopted=1",
                (identifier, infohash.lower()),
            )

    def release_holds(self, source: str) -> int:
        """Takeover of a Source: its imported adult follows start on the next tick."""
        with self.lock, self.db:
            return self.db.execute(
                "UPDATE owner_adult SET held_by='' WHERE held_by LIKE ?", (f"{source}:%",)
            ).rowcount

    def _write(self, identifier: str, fields: dict[str, Any]) -> None:
        with self.lock, self.db:
            self.db.execute(
                f"UPDATE owner_adult SET {','.join(f'{k}=?' for k in fields)} WHERE id=?",
                [*fields.values(), identifier],
            )

    def _note(self, identifier: str, note: str, detail: str) -> None:
        self._write(identifier, {"note": note, "detail": detail})

    # -- Finding -----------------------------------------------------------------------------

    def _releases(self, followed=None, *, search=False) -> list[dict[str, Any]]:
        """Every adult release the Catalogues and RSS know, with the ids they state."""
        found: dict[str, dict[str, Any]] = {}
        setup = self.f.service.setup
        media = self.f.service.media
        for site in media._catalogue_trackers(setup):
            store = media._site_store(setup, site)
            if not hasattr(store, "catalogue_adult"):
                continue
            for row, meta in store.catalogue_adult():
                infohash = row.infohash.lower()
                if infohash not in found:
                    found[infohash] = {
                        "hash": infohash, "name": row.title, "size": row.size,
                        "seeders": row.seeders, "indexer": site,
                        "download_url": row.download_url or "",
                        "categories": [row.category or ADULT_CATEGORY], "published_at": None,
                        "source": "catalogue", "ids": ids_of(meta),
                    }  # fmt: skip
        live = self.f.newznab.releases(followed, ADULT_CATEGORY, force=search) if followed else []
        for raw in [*self.f._feed_releases(), *live]:
            infohash = str(raw.get("infohash") or "").lower()
            categories = [c for c in raw.get("categories") or [] if 6000 <= int(c) < 7000]
            if (
                not categories or infohash in found
                or not re.fullmatch(r"[a-f0-9]{40}", infohash) or not raw.get("download_url")
            ):  # fmt: skip
                continue
            meta = raw.get("metadata") or {}
            found[infohash] = {
                "hash": infohash, "name": raw["title"], "size": raw.get("size") or 0,
                "seeders": raw.get("seeders") or 0, "indexer": meta.get("tracker") or "c411",
                "download_url": raw["download_url"], "categories": categories,
                "published_at": raw.get("published_at"),
                "source": "search" if raw.get("protocol") == "usenet" else "rss",
                **({"protocol": "usenet"} if raw.get("protocol") == "usenet" else {}),
                "ids": ids_of(meta),
            }  # fmt: skip
        return list(found.values())

    @staticmethod
    def _verdict(row: dict[str, Any], release: dict[str, Any]) -> str:
        """ "verified" (an id the listing gave), "title" (its name) or "" (not this title)."""
        ids = release["ids"]
        if (row["stash"] and ids.get("stash") == row["stash"]) or (
            row["tpdb"] and ids.get("tpdb") == row["tpdb"]
        ):
            return "verified"
        if ids.get("stash") or ids.get("tpdb"):  # another title's id: never this one
            return ""
        return "title" if titled(release["name"], row["title"], row["studio"]) else ""

    def _rejected(self, identifier: str) -> set[str]:
        with self.lock:
            return {
                r["infohash"]
                for r in self.db.execute(
                    "SELECT infohash FROM follow_rejected WHERE follow=?", (identifier,)
                )
            } | self.f.dangerous()

    def _allowed(self, row: dict[str, Any], pool: list[dict[str, Any]]) -> list[dict[str, Any]]:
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
            )  # fmt: skip
            verdict = evaluate(seen, rules, trust_names=trust)
            if verdict["eligible"]:
                kept.append({**r, "fit": sum(x for x in verdict["rank"] if isinstance(x, int))})
        return kept

    def _plan(self, row: dict[str, Any], releases: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """The release the title is taken from: a verified one before a title match."""
        if self._sent(row["id"]):
            return []
        rejected = self._rejected(row["id"])
        pool = []
        for r in releases:
            if r["hash"] not in rejected and (verdict := self._verdict(row, r)):
                pool.append({**r, "verified": verdict == "verified"})
        usable = self._allowed(row, pool)
        if not usable:
            return []
        order = [c["id"] for c in self.f.service.setup.indexer_choices()]
        best = min(
            usable,
            key=lambda r: (
                not r["verified"], r["fit"],
                order.index(r["indexer"]) if r["indexer"] in order else len(order),
                -r["seeders"],
            ),
        )  # fmt: skip
        return [{"target": "title", "release": {
            k: v for k, v in best.items() if k not in ("fit", "ids")
        }}]  # fmt: skip

    def refresh(self, identifier: str, *, search: bool = False) -> None:
        """Keep what the follow takes now, and send it when the follow downloads automatically,
        the release is verified and the delay has passed."""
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
                        "SELECT target, first FROM owner_adult_target WHERE follow=?",
                        (identifier,),
                    )
                }
                self.db.execute("DELETE FROM owner_adult_target WHERE follow=?", (identifier,))
                for t in targets:
                    self.db.execute(
                        "INSERT INTO owner_adult_target VALUES (?,?,?,?)",
                        (identifier, t["target"], first.get(t["target"], now),
                         json.dumps(t["release"])),
                    )  # fmt: skip
            if row["note"] in ("blocked", "none"):
                self._note(identifier, "", "")
            for t in self._targets(identifier):
                if t["ready_at"] <= now and row["auto"] and t["release"]["verified"]:
                    self._dispatch(identifier, t)

    # -- Sending -----------------------------------------------------------------------------

    def _mark_sent(self, identifier: str, target: str, release: dict[str, Any], auto: bool):
        with self.lock, self.db:
            if "usenet" in release:
                self.db.execute(
                    "INSERT OR REPLACE INTO owner_adult_watch VALUES (?,?,?)",
                    (identifier, release["hash"], json.dumps({"usenet": release["usenet"]})),
                )
            self.db.execute(
                "INSERT OR REPLACE INTO owner_adult_sent (follow, hash, target, name, size, at,"
                " auto) VALUES (?,?,?,?,?,?,?)",
                (identifier, release["hash"], json.dumps([target]), release["name"],
                 release["size"], self.f.clock(), int(auto)),
            )  # fmt: skip
            self.db.execute(
                "DELETE FROM owner_adult_target WHERE follow=? AND target=?", (identifier, target)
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

    def validate(self, identifier: str, target: str = "title") -> dict[str, Any]:
        """Send the proposed release through the download queue."""
        with self._busy:
            row = self._row(identifier)
            if row["held_by"]:
                source = row["held_by"].partition(":")[0].title()
                raise ValueError(
                    f"{source} gère encore ce suivi : il démarre quand {source} s'arrête."
                )
            release = self._target_row(identifier, target or "title")["release"]
            if release.get("protocol") == "usenet":
                release = self.f._send_usenet(row, release, target)
                self._mark_sent(identifier, target or "title", release, False)
                return {**self.follow(identifier), "job": None, "queue_key": None}
            key = self.f._enqueue(row, release, target=target)
            self._mark_sent(identifier, target or "title", release, False)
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

    def ignore(self, identifier: str, target: str = "title") -> dict[str, Any]:
        """Remember the proposed release as rejected for this follow, and look again."""
        with self._busy:
            row = self._row(identifier)
            found = self._target_row(identifier, target or "title")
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
        """Each release sent that has cleanly failed is blocked and the next best is chosen,
        when the follow's switch is on; off, the failure waits for the Owner. `Follows.judge`
        decides, as for films and series."""
        for sent in self._sent(row["id"]):
            if sent["adopted"]:  # another app's download: its own failure is not ours
                continue
            with self._busy:
                if not any(s["hash"] == sent["hash"] for s in self._sent(row["id"])):
                    continue
                with self.lock:
                    found = self.db.execute(
                        "SELECT watch FROM owner_adult_watch WHERE follow=? AND hash=?",
                        (row["id"], sent["hash"]),
                    ).fetchone()
                watch = json.loads(found["watch"]) if found else {}
                if watch.get("done"):
                    continue
                reason, update = self.f.judge(row["client"], sent["hash"], watch, queue)
                if update is not None:
                    with self.lock, self.db:
                        self.db.execute(
                            "INSERT OR REPLACE INTO owner_adult_watch VALUES (?,?,?)",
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
                    for table in ("owner_adult_sent", "owner_adult_watch"):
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
        """Every adult follow reads the Catalogues and RSS, with adult content on. Returns how
        many were read."""
        read = 0
        queue = self.f._queue_status()
        for row in self._rows():  # nothing while adult content is off
            if row["held_by"]:  # a Source still manages this title
                continue
            self._review_sent(row, queue.get(row["client"], {}))
            self.refresh(row["id"])
            read += 1
        return read

    # -- Workspace ---------------------------------------------------------------------------

    def request(self, parts: list[str], body: dict[str, Any], method: str):
        if parts == ["enabled"] and method == "GET":
            return {"enabled": self.enabled()}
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
                return action(parts[0], str(body.get("target") or "title"))
        raise ValueError("Unknown adult follow operation.")


__all__ = ["SOURCES", "OwnerAdult"]
