"""Owner follows of music (#267, ADR-0034): a standing wish for an artist or an album.

A follow is identified by MusicBrainz ids only: an artist id, or a release-group id (an album,
whatever its pressings). It finds releases in the Tracker music Catalogues and in the releases
RSS reads whose own listing carries the release group (the listing's id, or the match the
Catalogue enrichment made); a title alone never makes a release this album.

* An album follow wants one release of its release group.
* An artist follow wants one release of each album of the artist that was not out when the
  follow was made (its baseline), unless the Owner chose "existing": then every album it finds.
* An album the Library holds, or that the follow already sent, is not taken again.
* With the music lookup on, MusicBrainz says what else the artist made (#46): the Owner asks for
  older albums one by one ("wanted"). Such an album is also found by its artist and title, since
  most listings carry no release group.
* "Lossless" or "lossy" is part of the follow's rules (a preferred `format`); the rules' own
  requirements, size and seeders apply as for a film.

The best release (the rules' preferences, then the Indexer order, then seeders) waits for the
Owner's Valider, or goes through the follows' grant (daily limits, disk reserve) when the follow
downloads automatically. Music has no ReleaseScore: automatic needs no score.
"""

from __future__ import annotations

import json
import re
import threading
import time
import uuid
from collections.abc import Callable
from typing import Any

from torrentlinker.feeds import Preferences as Rules
from torrentlinker.feeds import evaluate
from torrentlinker.indexer import Candidate
from torrentlinker.music_discography import Discographies
from torrentlinker.music_matching import artist_id, base_music_key

MUSIC_CATEGORY = 3000
MBID = re.compile(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}")
LOSSLESS = ["FLAC", "ALAC", "WAV", "APE", "WV", "AIFF", "DSD"]
LOSSY = ["MP3", "AAC", "OGG", "OPUS", "WMA", "M4A"]
FIELDS = (
    "client", "library", "delay", "profile", "auto", "retry", "upgrade", "cutoff", "keep_library",
    "rules", "upgrade_to", "types",
)  # fmt: skip
# What an artist follow takes by default, as Lidarr's default metadata profile does: studio
# albums. EP and single are opt-in, and so are live and compilation albums.
TYPES = ("album", "ep", "single", "live", "compilation", "other")
_FORMAT = re.compile(
    r"(?<![a-z0-9])(" + "|".join(LOSSLESS + LOSSY) + r")(?![a-z0-9])", re.IGNORECASE
)


def format_of(name: str) -> str:
    """The audio format a release name states (FLAC, MP3, ...), or ""."""
    found = _FORMAT.search(name)
    return found[1].upper() if found else ""


def type_of(music: dict[str, Any], matched: dict[str, Any]) -> str:
    """The release type of a listing: album, ep, single, live, compilation or other. The
    listing's own type first, else MusicBrainz's (a live or compilation secondary type wins);
    a listing that says nothing is an album."""
    stated = str(music.get("type") or "").casefold()
    if not stated:
        secondary = {str(t).casefold() for t in matched.get("secondary_types") or []}
        stated = next(
            (t for t in ("live", "compilation") if t in secondary),
            str(matched.get("type") or "").casefold() or "album",
        )
    return stated if stated in TYPES else "other"


def _facts(meta: dict[str, Any]) -> dict[str, Any]:
    """What a listing's metadata says of the album: its release group, its artists, its names.
    Both the Catalogue's `music` block and a flat RSS one are read."""
    music: dict[str, Any] = meta["music"] if isinstance(meta.get("music"), dict) else meta
    matched = meta.get("musicbrainz_release_group")
    matched = matched if isinstance(matched, dict) else {}
    group = str(music.get("musicbrainzReleaseGroupId") or matched.get("id") or "").lower()
    artists = {str(a).lower() for a in matched.get("artist_ids") or []}
    indexer_artist = str(music.get("musicbrainzArtistId") or "").lower()
    if MBID.fullmatch(indexer_artist):
        artists.add(indexer_artist)
    if known := artist_id(music):
        artists.add(known)
    return {
        "group": group if MBID.fullmatch(group) else "", "artists": artists,
        "artist": str(music.get("artist") or ""), "type": type_of(music, matched),
        "title": str(music.get("title") or music.get("album") or matched.get("title") or ""),
    }  # fmt: skip


class OwnerMusic:
    def __init__(self, follows) -> None:
        self.f = follows
        self.db, self.lock = follows.db, follows.lock
        self._busy = threading.RLock()
        # MusicBrainz, as a factory: tests put a fake here, so nothing reaches the network.
        self.client: Callable[[], Any] = _musicbrainz
        self.lookup: Any = None  # the Library's music lookup (#46), when it runs here
        self.discographies = Discographies(self.db, self.lock, lambda: follows.clock())
        with self.lock, self.db:
            self.db.executescript(
                """
                CREATE TABLE IF NOT EXISTS owner_music (
                    id TEXT PRIMARY KEY, kind TEXT NOT NULL, artist_mbid TEXT DEFAULT '',
                    group_mbid TEXT DEFAULT '', artist TEXT DEFAULT '', title TEXT DEFAULT '',
                    year TEXT DEFAULT '', client TEXT NOT NULL, library TEXT DEFAULT 'auto',
                    delay INTEGER DEFAULT 0, profile TEXT DEFAULT '', auto INTEGER DEFAULT 0,
                    retry INTEGER DEFAULT 0, upgrade INTEGER DEFAULT 0, cutoff INTEGER DEFAULT 90,
                    upgrade_to TEXT DEFAULT '', rules TEXT DEFAULT '', keep_library INTEGER
                    DEFAULT 0, baseline TEXT DEFAULT '[]', created REAL,
                    types TEXT DEFAULT '["album"]', wanted TEXT DEFAULT '[]',
                    recent INTEGER DEFAULT 0,
                    held_by TEXT DEFAULT '', note TEXT DEFAULT '', detail TEXT DEFAULT '');
                CREATE TABLE IF NOT EXISTS owner_music_target (
                    follow TEXT, target TEXT, first REAL, release TEXT,
                    PRIMARY KEY(follow, target));
                CREATE TABLE IF NOT EXISTS owner_music_watch (
                    follow TEXT, hash TEXT, watch TEXT, PRIMARY KEY(follow, hash));
                CREATE TABLE IF NOT EXISTS owner_music_sent (
                    follow TEXT, hash TEXT, target TEXT, name TEXT, size INTEGER, at REAL,
                    auto INTEGER, adopted INTEGER DEFAULT 0, PRIMARY KEY(follow, hash));
                """
            )
            known = {r["name"] for r in self.db.execute("PRAGMA table_info(owner_music)")}
            for column, ddl in (("wanted", "TEXT DEFAULT '[]'"), ("recent", "INTEGER DEFAULT 0")):
                if column not in known:
                    self.db.execute(f"ALTER TABLE owner_music ADD COLUMN {column} {ddl}")

    # -- Reading -----------------------------------------------------------------------------

    @staticmethod
    def _decode(row) -> dict[str, Any]:
        found = dict(row)
        for key in ("auto", "retry", "upgrade", "keep_library"):
            found[key] = bool(found[key])
        found["baseline"] = json.loads(found["baseline"] or "[]")
        found["types"] = json.loads(found["types"] or '["album"]')
        found["wanted"] = json.loads(found["wanted"] or "[]")
        found["rules"] = json.loads(found["rules"]) if found.get("rules") else {}
        return found

    def _row(self, identifier: str) -> dict[str, Any]:
        with self.lock:
            row = self.db.execute("SELECT * FROM owner_music WHERE id=?", (identifier,)).fetchone()
        if row is None:
            raise ValueError("This follow does not exist.")
        return self._decode(row)

    def _rows(self) -> list[dict[str, Any]]:
        with self.lock:
            rows = self.db.execute("SELECT * FROM owner_music ORDER BY created DESC").fetchall()
        return [self._decode(r) for r in rows]

    def by_mbid(self, *, artist: str = "", group: str = "") -> dict[str, Any] | None:
        with self.lock:
            row = self.db.execute(
                "SELECT id FROM owner_music WHERE kind=? AND "
                + ("group_mbid=?" if group else "artist_mbid=?"),
                ("album" if group else "artist", group or artist),
            ).fetchone()
        return self.follow(row["id"]) if row else None

    def listing(self) -> dict[str, Any]:
        owned: dict[str, Any] = {}  # the Library is read once for all of them
        return {
            "follows": [self._public(r, owned) for r in self._rows()],
            "settings": self.f.settings(),
            "options": self.f.options(),
        }

    def follow(self, identifier: str) -> dict[str, Any]:
        return self._public(self._row(identifier))

    @staticmethod
    def quality_of(rules: dict[str, Any]) -> str:
        formats = (rules.get("preferred") or {}).get("format") or []
        return "lossless" if formats[:1] == LOSSLESS[:1] else "lossy" if formats else ""

    def _public(self, row: dict[str, Any], owned: dict[str, Any] | None = None) -> dict[str, Any]:
        sent = self._sent(row["id"])
        targets = self._targets(row["id"])
        now = self.f.clock()
        in_library = row["kind"] == "album" and self._held(row, row["title"], row["artist"])
        state = (
            "managed" if row["held_by"]
            else "found" if any(t["ready_at"] <= now for t in targets)
            else "waiting" if targets
            else "sent" if sent and row["kind"] == "album"
            else "library" if in_library
            else "none"
        )  # fmt: skip
        return {
            "id": row["id"], "kind": row["kind"], "artist_mbid": row["artist_mbid"],
            "group_mbid": row["group_mbid"], "artist": row["artist"], "title": row["title"],
            "year": row["year"], "client_id": row["client"], "state": state,
            "library": row["library"], "delay": row["delay"], "profile": row["profile"],
            "auto": row["auto"], "retry": row["retry"], "upgrade": row["upgrade"],
            "cutoff": row["cutoff"], "upgrade_to": row["upgrade_to"], "rules": row["rules"],
            "quality": self.quality_of(row["rules"]), "types": row["types"],
            "keep_library": row["keep_library"],
            "baseline": len(row["baseline"]), "missing": sum(
                not a["wanted"] and not a["sent"] for a in self._missing(row, owned)[1]
            ), "held_until_takeover": bool(row["held_by"]),
            "held_source": row["held_by"].partition(":")[0],
            "targets": [
                {**t, "state": "found" if t["ready_at"] <= now else "waiting"} for t in targets
            ],
            "sent": sent, "note": row["note"], "detail": row["detail"],
        }  # fmt: skip

    def _targets(self, identifier: str) -> list[dict[str, Any]]:
        with self.lock:
            rows = self.db.execute(
                "SELECT * FROM owner_music_target WHERE follow=? ORDER BY target", (identifier,)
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
                "SELECT * FROM owner_music_sent WHERE follow=? ORDER BY at", (identifier,)
            ).fetchall()
        return [
            {k: v for k, v in dict(r).items() if k != "follow"}
            | {"auto": bool(r["auto"]), "adopted": bool(r["adopted"])}
            for r in rows
        ]  # fmt: skip

    # -- The library -------------------------------------------------------------------------

    def _library(self, client: str) -> set[tuple[str, str]]:
        """The (artist, album) keys of the music the Library holds."""
        media = self.f.service.media
        try:
            with media.lock:
                rows = media.db.execute(
                    "SELECT json_extract(body,'$.artist'), json_extract(body,'$.album')"
                    " FROM media_items WHERE client=? AND json_extract(body,'$.kind')='music'",
                    (client,),
                ).fetchall()
        except Exception:  # noqa: BLE001 - no Media database yet: nothing is held
            return set()
        return {base_music_key({"artist": a, "title": t}) for a, t in rows if a and t}

    def _held(self, row: dict[str, Any], title: str, artist: str) -> bool:
        return base_music_key({"artist": artist, "title": title}) in self._library(row["client"])

    # -- Creating and changing ---------------------------------------------------------------

    def _checked(self, body: dict[str, Any], base: dict[str, Any]) -> dict[str, Any]:
        out = self.f._checked(body, base)
        if "types" in body:
            types = body["types"]
            if not isinstance(types, list) or not types or any(t not in TYPES for t in types):
                raise ValueError(f"Choose at least one of: {', '.join(TYPES)}.")
            out["types"] = json.dumps([t for t in TYPES if t in types])
        if "quality" in body:
            quality = str(body["quality"] or "")
            if quality not in ("", "lossless", "lossy"):
                raise ValueError("Choose lossless, lossy, or no preference.")
            rules = json.loads(out["rules"]) if out.get("rules") else dict(base.get("rules") or {})
            preferred = dict(rules.get("preferred") or {})
            preferred.pop("format", None)
            if quality:
                preferred["format"] = list(LOSSLESS if quality == "lossless" else LOSSY)
            rules = (
                {**rules, "preferred": preferred}
                if preferred
                else {k: v for k, v in rules.items() if k != "preferred"}
            )
            out["rules"] = json.dumps(rules) if rules else ""
        return out

    def _ask(self, call: str, mbid: str) -> dict[str, Any]:
        try:
            return dict(getattr(self.client(), call)(mbid))
        except Exception:  # noqa: BLE001 - MusicBrainz unavailable or unaware of the id
            return {}

    def create(self, body: dict[str, Any]) -> dict[str, Any]:
        artist = str(body.get("artist_mbid") or "").lower()
        group = str(body.get("group_mbid") or "").lower()
        if not (artist or group) or any(m and not MBID.fullmatch(m) for m in (artist, group)):
            raise ValueError("Give a MusicBrainz artist id, or a release-group id.")
        if existing := self.by_mbid(artist=artist, group=group):
            return existing
        client = str(body.get("client_id") or self.f.service.setup.settings.default_client_id)
        self.f.service.setup.settings.profile(client)
        if group:
            given = bool(body.get("title") and body.get("artist"))
            facts = {} if given else self._ask("release_group", group)
            ids = [str(i).lower() for i in facts.get("artist_ids") or []]
            artist = artist or (ids[0] if ids else "")
            title = facts.get("title") or str(body.get("title") or "").strip()
            name = facts.get("artist") or str(body.get("artist") or "").strip()
            year = facts.get("year") or str(body.get("year") or "")[:4]
            if not title:
                raise ValueError("MusicBrainz does not know this album: give its title.")
        else:
            facts = {} if body.get("artist") else self._ask("artist", artist)
            title, year = "", ""
            name = facts.get("name") or str(body.get("artist") or "").strip()
            if not name:
                raise ValueError("MusicBrainz does not know this artist: give its name.")
        settings = self.f.settings()
        row = {
            "id": uuid.uuid4().hex[:12], "kind": "album" if group else "artist",
            "artist_mbid": artist, "group_mbid": group, "artist": name[:300],
            "title": title[:300], "year": year, "client": client, "library": "auto", "delay": 0,
            "profile": "", "auto": int(settings["auto"]), "retry": int(settings["retry"]),
            "upgrade": int(settings["upgrade"]), "cutoff": settings["upgrade_cutoff"],
            "keep_library": int(settings["keep_library"]), "baseline": "[]",
            "created": self.f.clock(), "held_by": str(body.get("held_by") or ""),
            **self._checked(body, {}),
        }  # fmt: skip
        if not group and not body.get("existing"):
            # MusicBrainz adds the old albums no Catalogue has to this list (_read_discography).
            row["recent"] = int(not isinstance(body.get("baseline"), list))
            # An artist's albums already out are not "new": a Source's own list, else the
            # Catalogue's as it is now.
            known = body.get("baseline")
            if not isinstance(known, list):
                known = sorted({r["group"] for r in self._releases() if artist in r["artists"]})
            row["baseline"] = json.dumps([str(g).lower() for g in known])
        with self.lock, self.db:
            self.db.execute(
                f"INSERT INTO owner_music ({','.join(row)}) VALUES ({','.join('?' * len(row))})",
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
        artist = self._row(identifier)["artist_mbid"]
        with self.lock, self.db:
            self.db.execute("DELETE FROM owner_music WHERE id=?", (identifier,))
            for table in ("owner_music_target", "owner_music_sent", "owner_music_watch"):
                self.db.execute(f"DELETE FROM {table} WHERE follow=?", (identifier,))
            self.db.execute("DELETE FROM follow_rejected WHERE follow=?", (identifier,))
        if not self.by_mbid(artist=artist):
            self.discographies.forget(artist)

    def facts(self, identifier: str) -> dict[str, Any]:
        """The Owner-set fields of a follow, to tell later which one changed."""
        row = self._row(identifier)
        return {k: row[k] for k in FIELDS}

    def adopt(self, identifier: str, infohash: str, name: str, groups: list[str]) -> bool:
        """A download another app started for this album or artist: the follow counts the
        release groups it holds as sent, so it does not take them again. Nothing is adopted when
        the follow already sent this torrent."""
        self._row(identifier)
        key = infohash.lower()
        if any(s["hash"] == key for s in self._sent(identifier)) or not groups:
            return False
        with self.lock, self.db:
            self.db.execute(
                "INSERT OR REPLACE INTO owner_music_sent (follow, hash, target, name, size, at,"
                " auto, adopted) VALUES (?,?,?,?,0,?,0,1)",
                (identifier, key, json.dumps(sorted(g.lower() for g in groups)), name,
                 self.f.clock()),
            )  # fmt: skip
        return True

    def unadopt(self, identifier: str, infohash: str) -> None:
        with self.lock, self.db:
            self.db.execute(
                "DELETE FROM owner_music_sent WHERE follow=? AND hash=? AND adopted=1",
                (identifier, infohash.lower()),
            )

    def release_holds(self, source: str) -> int:
        """Takeover of a Source: its imported music follows start on the next tick."""
        with self.lock, self.db:
            return self.db.execute(
                "UPDATE owner_music SET held_by='' WHERE held_by LIKE ?", (f"{source}:%",)
            ).rowcount

    def _write(self, identifier: str, fields: dict[str, Any]) -> None:
        with self.lock, self.db:
            self.db.execute(
                f"UPDATE owner_music SET {','.join(f'{k}=?' for k in fields)} WHERE id=?",
                [*fields.values(), identifier],
            )

    def _note(self, identifier: str, note: str, detail: str) -> None:
        self._write(identifier, {"note": note, "detail": detail})

    # -- Finding -----------------------------------------------------------------------------

    def _releases(self, followed=None, *, search=False) -> list[dict[str, Any]]:
        """Every music release the Catalogues and RSS know with a release group, as one list; one
        without is that of the album the follow wants, by its artist and title."""
        found: dict[str, dict[str, Any]] = {}
        titles = self._titles(followed) if followed else {}

        def named(facts: dict[str, Any]) -> dict[str, Any]:
            key = base_music_key({"artist": facts["artist"], "title": facts["title"]})
            if facts["group"] or key not in titles:
                return facts
            return {**facts, "group": titles[key], "artists": {followed["artist_mbid"]}}

        setup = self.f.service.setup
        media = self.f.service.media
        for site in media._catalogue_trackers(setup):
            store = media._site_store(setup, site)
            if not hasattr(store, "catalogue_music"):
                continue
            for row, meta in store.catalogue_music():
                facts = named(_facts(meta))
                infohash = row.infohash.lower()
                if facts["group"] and infohash not in found:
                    found[infohash] = {
                        "hash": infohash, "name": row.title, "size": row.size,
                        "seeders": row.seeders, "indexer": site,
                        "download_url": row.download_url or "",
                        "categories": [row.category or MUSIC_CATEGORY], "published_at": None,
                        "verified": True, "source": "catalogue", **facts,
                    }  # fmt: skip
        live = self.f.newznab.releases(followed, MUSIC_CATEGORY, force=search) if followed else []
        for raw in [*self.f._feed_releases(), *live]:
            facts = named(_facts(raw.get("metadata") or {}))
            infohash = str(raw.get("infohash") or "").lower()
            if (
                not facts["group"] or infohash in found
                or not re.fullmatch(r"[a-f0-9]{40}", infohash) or not raw.get("download_url")
            ):  # fmt: skip
                continue
            categories = list(raw.get("categories") or [])
            found[infohash] = {
                "hash": infohash, "name": raw["title"], "size": raw.get("size") or 0,
                "seeders": raw.get("seeders") or 0,
                "indexer": (raw.get("metadata") or {}).get("tracker") or "c411",
                "download_url": raw["download_url"], "categories": categories or [MUSIC_CATEGORY],
                "published_at": raw.get("published_at"), "verified": True,
                "source": "search" if raw.get("protocol") == "usenet" else "rss",
                **({"protocol": "usenet"} if raw.get("protocol") == "usenet" else {}),
                **facts,
            }  # fmt: skip
        return list(found.values())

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
        """The release each wanted album is taken from: for an album follow its release group,
        for an artist follow each group of the artist outside its baseline."""
        rejected = self._rejected(row["id"])
        covered = {g for s in self._sent(row["id"]) for g in self._groups(s["target"])}
        library = self._library(row["client"])
        # An album the lookup recognised is held whatever its tags call it (#46).
        identified = self.lookup.groups() if self.lookup else set()
        by_group: dict[str, list[dict[str, Any]]] = {}
        for r in releases:
            wanted = (
                r["group"] == row["group_mbid"] if row["kind"] == "album"
                else row["artist_mbid"] in r["artists"]
                and self._sought(row, r["group"], r["type"])
            )  # fmt: skip
            if (
                not wanted or r["hash"] in rejected or r["group"] in covered
                or r["group"] in identified
                or base_music_key({"artist": r["artist"], "title": r["title"]}) in library
            ):  # fmt: skip
                continue
            by_group.setdefault(r["group"], []).append(r)
        targets = []
        for group, pool in sorted(by_group.items()):
            if best := self._best(row, pool):
                targets.append({"target": group, "release": {
                    k: v for k, v in best.items() if k not in ("fit", "artists")
                }})  # fmt: skip
        return targets

    def _best(self, row: dict[str, Any], pool: list[dict[str, Any]]) -> dict[str, Any] | None:
        order = [c["id"] for c in self.f.service.setup.indexer_choices()]
        return min(
            self._allowed(row, pool),
            key=lambda r: (
                r["fit"],
                order.index(r["indexer"]) if r["indexer"] in order else len(order),
                -r["seeders"],
            ),
            default=None,
        )

    # -- The albums the Library does not have ------------------------------------------------

    @staticmethod
    def _sought(row: dict[str, Any], group: str, kind: str) -> bool:
        """Whether an artist follow takes this album when it finds it."""
        return group in row["wanted"] or (group not in row["baseline"] and kind in row["types"])

    def _titles(self, row: dict[str, Any]) -> dict[tuple[str, str], str]:
        """The albums asked for one by one, by artist and title."""
        if not row["wanted"]:
            return {}
        return {
            base_music_key({"artist": row["artist"], "title": a["title"]}): a["group"]
            for a in self.discographies.of(row["artist_mbid"]) or []
            if a["group"] in row["wanted"]
        }

    def _discography(self) -> bool:
        """The discographies are read only by an Owner who turned the music lookup on."""
        return bool(self.lookup and self.lookup.config()["on"])

    def _missing(
        self, row: dict[str, Any], owned: dict[str, Any] | None = None
    ) -> tuple[int, list[dict[str, Any]]]:
        """How many of the artist's albums the Library holds, and those it does not."""
        if row["kind"] != "artist" or not self._discography():
            return 0, []
        albums = [
            a for a in self.discographies.of(row["artist_mbid"]) or []
            if a["type"] in row["types"] or a["group"] in row["wanted"]
        ]  # fmt: skip
        if not albums:
            return 0, []
        owned = {} if owned is None else owned
        if row["client"] not in owned:
            owned[row["client"]] = self._library(row["client"])
        if "groups" not in owned:
            owned["groups"] = self.lookup.groups()
        covered = {g for s in self._sent(row["id"]) for g in self._groups(s["target"])}
        missing = [
            {
                **a, "year": a["date"][:4], "sent": a["group"] in covered,
                "wanted": self._sought(row, a["group"], a["type"]),
            }
            for a in albums
            if a["group"] not in owned["groups"]
            and base_music_key({"artist": row["artist"], "title": a["title"]})
            not in owned[row["client"]]
        ]  # fmt: skip
        return len(albums) - len(missing), missing

    def missing(self, identifier: str) -> dict[str, Any]:
        """The albums of a followed artist the Library does not have, and the release the follow
        would take of each."""
        row = self._row(identifier)
        if row["kind"] != "artist" or not self._discography():
            raise ValueError("Turn the music lookup on to see an artist's missing albums.")
        if self.discographies.of(row["artist_mbid"]) is None:
            self._read_discography(row["artist_mbid"])
            row = self._row(identifier)
        owned, albums = self._missing(row)
        browse = self.f.service.media.browse
        if browse.unread():
            browse.refresh_albums()
        listed = {a.key: a.releases for a in browse.albums() or []}
        proposed = {t["target"]: t["release"] for t in self._targets(identifier)}
        for album in albums:
            key = base_music_key({"artist": row["artist"], "title": album["title"]})
            best = proposed.get(album["group"]) or self._best(row, [
                {**r, "indexer": r["tracker"], "categories": [r["category"] or MUSIC_CATEGORY]}
                for r in listed.get(key, [])
            ])  # fmt: skip
            album["release"] = best and {
                "name": best["name"], "size": best["size"], "seeders": best["seeders"],
                "indexer": best["indexer"], "format": format_of(best["name"]),
            }  # fmt: skip
        return {"owned": owned, "albums": albums}

    def want(self, identifier: str, groups: list[str], on: bool) -> dict[str, Any]:
        """The Owner asks for albums out before the follow, or no longer does."""
        with self._busy:
            row = self._row(identifier)
            known = {a["group"] for a in self.discographies.of(row["artist_mbid"]) or []}
            asked = {str(g).lower() for g in groups} & known
            wanted, baseline = set(row["wanted"]), set(row["baseline"])
            wanted, baseline = (
                (wanted | asked, baseline) if on else (wanted - asked, baseline | asked)
            )
            self._write(identifier, {
                "wanted": json.dumps(sorted(wanted)), "baseline": json.dumps(sorted(baseline)),
            })  # fmt: skip
            self.refresh(identifier)
        return self.missing(identifier)

    def _read_discography(self, artist: str) -> None:
        """Read an artist's albums. Those out before a follow made for the new ones only join
        its baseline: an old album that reaches a Tracker later is not new."""
        from torrentlinker.musicbrainz import Busy

        try:
            albums = self.discographies.read(artist, self.client(), lambda g: type_of({}, g))
        except Busy as error:
            raise ValueError(f"{error} Try again in a moment.") from error
        for row in self._rows():
            if not row["recent"] or row["kind"] != "artist" or row["artist_mbid"] != artist:
                continue
            made = time.strftime("%Y-%m-%d", time.gmtime(row["created"]))
            old = {
                a["group"] for a in albums if a["date"] < made[: len(a["date"])] or not a["date"]
            }
            baseline = (set(row["baseline"]) | old) - set(row["wanted"])
            if baseline != set(row["baseline"]):
                self._write(row["id"], {"baseline": json.dumps(sorted(baseline))})
                self.refresh(row["id"])

    def _read_discographies(self) -> None:
        """A few artists a tick, those never read first; each once a week."""
        if not self._discography():
            return
        followed = {r["artist_mbid"] for r in self._rows() if r["kind"] == "artist"}
        for artist in self.discographies.stale(followed)[:3]:
            try:
                self._read_discography(artist)
            except ValueError:  # MusicBrainz is busy: the next tick asks again
                return

    @staticmethod
    def _groups(target: str) -> list[str]:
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
                        "SELECT target, first FROM owner_music_target WHERE follow=?",
                        (identifier,),
                    )
                }
                self.db.execute("DELETE FROM owner_music_target WHERE follow=?", (identifier,))
                for t in targets:
                    self.db.execute(
                        "INSERT INTO owner_music_target VALUES (?,?,?,?)",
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
                    "INSERT OR REPLACE INTO owner_music_watch VALUES (?,?,?)",
                    (identifier, release["hash"], json.dumps({"usenet": release["usenet"]})),
                )
            self.db.execute(
                "INSERT OR REPLACE INTO owner_music_sent (follow, hash, target, name, size, at,"
                " auto) VALUES (?,?,?,?,?,?,?)",
                (identifier, release["hash"], json.dumps([target]), release["name"],
                 release["size"], self.f.clock(), int(auto)),
            )  # fmt: skip
            self.db.execute(
                "DELETE FROM owner_music_target WHERE follow=? AND target=?", (identifier, target)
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
                        "SELECT watch FROM owner_music_watch WHERE follow=? AND hash=?",
                        (row["id"], sent["hash"]),
                    ).fetchone()
                watch = json.loads(found["watch"]) if found else {}
                if watch.get("done"):
                    continue
                reason, update = self.f.judge(row["client"], sent["hash"], watch, queue)
                if update is not None:
                    with self.lock, self.db:
                        self.db.execute(
                            "INSERT OR REPLACE INTO owner_music_watch VALUES (?,?,?)",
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
                    for table in ("owner_music_sent", "owner_music_watch"):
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
        """Every music follow reads the Catalogues and RSS. Returns how many were read."""
        read = 0
        queue = self.f._queue_status()
        for row in self._rows():
            if row["held_by"]:  # a Source still manages this artist
                continue
            self._review_sent(row, queue.get(row["client"], {}))
            self.refresh(row["id"])
            read += 1
        self._read_discographies()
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
        if len(parts) == 2 and parts[1] == "missing" and method == "GET":
            return self.missing(parts[0])
        if len(parts) == 2 and parts[1] == "want" and method == "POST":
            return self.want(parts[0], list(body.get("groups") or []), bool(body.get("on")))
        if len(parts) == 2 and method == "POST":
            if parts[1] == "search":
                return self.search_now(parts[0])
            if parts[1] in ("validate", "ignore"):
                action = self.validate if parts[1] == "validate" else self.ignore
                return action(parts[0], str(body.get("target") or ""))
        raise ValueError("Unknown music follow operation.")


def _musicbrainz() -> Any:
    from torrentlinker.musicbrainz import MusicBrainz

    return MusicBrainz()
