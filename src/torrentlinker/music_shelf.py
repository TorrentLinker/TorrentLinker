"""Médias › Musique: the visitor's whole music at once, their plays, favourites and playlists.

The page sorts, filters and searches in the browser, so it reads the library once, as short
rows, and again only when it changed. Plays, favourites and playlists are one account's or one
Viewer's, as watch progress is; what an actor may not see is never in their answer."""

from __future__ import annotations

import hashlib
import json
import re
import time
from collections import Counter
from itertools import takewhile
from pathlib import Path
from typing import Any
from urllib.parse import unquote

from torrentlinker import media_artwork
from torrentlinker.accounts import OWNER, Actor
from torrentlinker.media_tracker import plain
from torrentlinker.music_compare import disc_of

LOSSLESS = ("FLAC", "ALAC", "WAV", "APE", "AIFF", "WAVPACK", "DSD", "DSF")
BITRATES = (96, 128, 160, 192, 224, 256, 320)
HEARD_SHARE, HEARD_SECONDS = 0.5, 240.0  # a play counts at half the track, or four minutes
FAVOURITES = ("track", "album")
RULE_FIELDS = ("genre", "artist", "after", "before", "heart")
ORDERS = ("", "title", "artist", "album", "seconds", "added")
MAX_TRACKS = 1000
DISC_FOLDER = re.compile(r"(?:cd|dis[ck]|disque)[ ._-]*\d{1,2}", re.IGNORECASE)
TABLES = ("media_plays", "media_favourites")


def quality_of(codec: str, suffix: str, size: int, seconds: float) -> str:
    """« FLAC », « MP3 320 »: the format, and the bitrate of a lossy one from the file's size."""
    name = (codec or suffix.lstrip(".")).upper().split(" ")[0].split("/")[0]
    if name in LOSSLESS or not (size and seconds):
        return name
    rate = size * 8 / seconds / 1000
    return f"{name} {min(BITRATES, key=lambda b: abs(b - rate))}"


def checked_rules(rules: Any) -> dict[str, Any]:
    """An automatic playlist's rules, or ValueError."""
    if not isinstance(rules, dict) or not isinstance(rules.get("rules"), list):
        raise ValueError("Give the rules of the playlist.")
    kept = []
    for rule in rules["rules"][:20]:
        name = rule.get("field") if isinstance(rule, dict) else None
        value = str(rule.get("value") or "").strip()[:200] if name else ""
        if name not in RULE_FIELDS:
            raise ValueError("Unknown playlist rule.")
        if name in ("after", "before") and not value.isdigit():
            raise ValueError("Give a year.")
        if name in ("genre", "artist") and not value:
            raise ValueError("Complete each rule of the playlist.")
        kept.append({"field": name, "value": value})
    if not kept:
        raise ValueError("Give the rules of the playlist.")
    limit = rules.get("limit") or 0
    if not isinstance(limit, int) or isinstance(limit, bool) or not 0 <= limit <= MAX_TRACKS:
        raise ValueError(f"A playlist holds at most {MAX_TRACKS} tracks.")
    return {"match": "any" if rules.get("match") == "any" else "all", "limit": limit, "rules": kept}


class MusicShelf:
    def __init__(self, media: Any):
        self.media = media
        self._kept: dict[Any, tuple[Any, list[dict[str, Any]]]] = {}
        with media.lock, media.db:
            media.db.executescript("""
                CREATE TABLE IF NOT EXISTS media_plays
                    (client TEXT, item TEXT, account TEXT NOT NULL, viewer TEXT NOT NULL,
                    count INTEGER NOT NULL, last REAL NOT NULL,
                    PRIMARY KEY(client,item,account,viewer));
                CREATE TABLE IF NOT EXISTS media_favourites
                    (client TEXT, kind TEXT, item TEXT, account TEXT NOT NULL,
                    viewer TEXT NOT NULL, added REAL NOT NULL,
                    PRIMARY KEY(client,kind,item,account,viewer));
            """)
            columns = {r[1] for r in media.db.execute("PRAGMA table_info(media_playlists)")}
            for name, kind in (
                ("description", "TEXT NOT NULL DEFAULT ''"),
                ("rules", "TEXT NOT NULL DEFAULT ''"),
                ("sort", "TEXT NOT NULL DEFAULT ''"),
                ("updated", "REAL NOT NULL DEFAULT 0"),
            ):
                if name not in columns:
                    media.db.execute(f"ALTER TABLE media_playlists ADD COLUMN {name} {kind}")

    # -- The library ---------------------------------------------------------------------------

    def albums(self, client_id: str, actor: Actor) -> list[dict[str, Any]]:
        """Every album the actor sees, each with its tracks. Tracks without an album are in one
        entry per folder marked `loose`, which the page lists under Pistes only."""
        client_id = client_id or self.media.agent.setup.settings.default_client_id
        totals = self.media.album_totals()
        settings = self.media.setup(client_id).settings
        state = (
            self._files(client_id),
            tuple(sorted((str(f.path), str(f.kind)) for f in settings.library_folders)),
            settings.adult_content,
            json.dumps(sorted(totals.items())),
        )
        kept = self._kept.get((client_id, actor))
        if kept and kept[0] == state:
            return kept[1]
        albums = self._read(client_id, actor, totals)
        while len(self._kept) >= 8:
            self._kept.pop(next(iter(self._kept)))
        self._kept[client_id, actor] = (state, albums)
        return albums

    def _files(self, client_id: str) -> str:
        """What the music files are. The library's own revision counts and adds up, so it does
        not see a file renamed to another name of the same length."""
        found = hashlib.sha256()
        with self.media.reading() as db:
            for row in db.execute(
                "SELECT id, size, modified, length(body) FROM media_items"
                " WHERE client=? AND c_kind='music' ORDER BY id",
                (client_id,),
            ):
                found.update(repr(tuple(row)).encode())
        return found.hexdigest()

    def _read(self, client_id: str, actor: Actor, totals: dict[str, Any]) -> list[dict[str, Any]]:
        media = self.media
        folders = media.setup(client_id).settings.library_folders
        registered = {str(f.path.absolute()) for f in folders}
        with media.reading() as db:
            records = db.execute(
                "SELECT id, client, path, folder, size, added, body FROM media_items"
                " WHERE client=? AND c_kind='music' ORDER BY path",
                (client_id,),
            ).fetchall()
        sees = media.visibility(client_id, actor)
        groups: dict[tuple[str, str], list[tuple[Any, dict[str, Any]]]] = {}
        for record in records:
            if record["folder"] not in registered or not sees(record):
                continue
            body = json.loads(record["body"])
            if body.get("missing") or body.get("incomplete"):
                continue
            # One folder's album is one album, whoever plays on each of its tracks.
            # Its discs are often folders of their own, or named in the album's title.
            folder = Path(record["path"]).parent
            title, disc = disc_of(body.get("album") or "")
            if DISC_FOLDER.fullmatch(folder.name):
                disc, folder = int(re.sub(r"\D", "", folder.name)), folder.parent
            body.update(album=title, disc=disc)
            groups.setdefault((str(folder), plain(title)), []).append((record, body))
        albums = [
            self._album(client_id, folder, title, files, totals)
            for (folder, title), files in groups.items()
        ]
        return sorted(albums, key=lambda a: a["added"], reverse=True)

    @staticmethod
    def _album(client_id, folder, title, files, totals) -> dict[str, Any]:
        files.sort(key=lambda f: (f[1].get("disc") or 0, f[1].get("track") or 0, f[0]["path"]))

        def common(field: str) -> str:
            named = Counter(b.get(field) for _, b in files if b.get(field))
            return str(named.most_common(1)[0][0]) if named else ""

        artists = {b.get("artist") for _, b in files if b.get("artist")}
        artist = common("artist")
        # A compilation: no artist on most of its tracks.
        several = len(artists) > 2 and len(artists) * 2 > len(files)
        pictured = next(((r, b) for r, b in files if b.get("artwork")), files[0])
        ids = sorted({b["album_id"] for _, b in files if b.get("album_id")})
        album: dict[str, Any] = {
            "id": ids[0] if ids else hashlib.sha256(f"{folder}|{title}".encode()).hexdigest()[:32],
            "album": common("album") or Path(folder).name,
            "artist": "" if several else artist,
            "several": several,
            "loose": not title,
            "year": common("year")[:4],
            "genre": common("genre").split("/")[0].split(";")[0].strip(),
            "added": max(r["added"] or 0 for r, _ in files),
            "quality": Counter(
                quality_of(
                    b.get("codec") or "", Path(r["path"]).suffix, r["size"], b.get("duration") or 0
                )
                for r, b in files
            ).most_common(1)[0][0],
            "artwork_url": media_artwork.link(pictured[0]["id"], client_id, pictured[1]),
            # id, title, seconds, number, and the artist when it is not the album's
            "tracks": [
                [
                    r["id"],
                    b.get("title") or Path(r["path"]).stem,
                    round(b.get("duration") or 0),
                    b.get("track") or 0,
                    b.get("artist") if several or b.get("artist") != artist else "",
                ]
                for r, b in files
            ],
        }
        known = [totals[i] for i in ids if i in totals]
        if known:
            album["matched"], album["total"] = max(known)
        return album

    def library(self, client_id: str, actor: Actor, revision: str = "") -> dict[str, Any]:
        """The page's data; `albums` is left out when `revision` is still the current one."""
        client_id = client_id or self.media.agent.setup.settings.default_client_id
        albums = self.albums(client_id, actor)
        text = json.dumps(albums, ensure_ascii=False, separators=(",", ":"))
        current = hashlib.sha256(text.encode()).hexdigest()[:16]
        who = (client_id, actor.account, actor.viewer)
        with self.media.reading() as db:
            plays = db.execute(
                "SELECT item, count, last FROM media_plays WHERE client=? AND account=?"
                " AND viewer=?",
                who,
            ).fetchall()
            hearts = db.execute(
                "SELECT kind, item FROM media_favourites WHERE client=? AND account=?"
                " AND viewer=? ORDER BY added DESC",
                who,
            ).fetchall()
        seen = {t[0] for a in albums for t in a["tracks"]}
        return {
            "revision": current,
            **({} if revision == current else {"albums": albums}),
            "plays": {r["item"]: [r["count"], r["last"]] for r in plays if r["item"] in seen},
            "favourites": {
                "tracks": [r["item"] for r in hearts if r["kind"] == "track" and r["item"] in seen],
                "albums": [r["item"] for r in hearts if r["kind"] == "album"],
            },
            "scanning": client_id in self.media.scanning,
        }

    # -- Plays and favourites --------------------------------------------------------------------

    def heard(self, state: dict[str, Any], client_id: str, account: str, viewer: str) -> None:
        """Count a play from a player's report (lock held): once per time a track is played,
        when half of it, or four minutes, went by. `state` is the player's own."""
        item, position = state["current_id"], float(state["position"] or 0)
        play = state.get("play") or {}
        # Another track, the same one queued twice, or the same one started again.
        if (
            play.get("item") != item
            or play.get("index") != state["index"]
            or (position < 5 and play.get("position", 0) > 30)
        ):
            play = {"item": item, "index": state["index"], "counted": False}
        play["position"] = position
        state["play"] = play
        duration = float(state["duration"] or 0)
        if play["counted"] or duration <= 0:
            return
        if position < min(duration * HEARD_SHARE, HEARD_SECONDS):
            return
        play["counted"] = True
        db = self.media.db
        music = db.execute(
            "SELECT 1 FROM media_items WHERE client=? AND id=? AND c_kind='music'",
            (client_id, item),
        ).fetchone()
        if music:
            db.execute(
                "INSERT INTO media_plays (client, item, account, viewer, count, last)"
                " VALUES (?,?,?,?,1,?) ON CONFLICT(client,item,account,viewer)"
                " DO UPDATE SET count=count+1, last=excluded.last",
                (client_id, item, account, viewer, time.time()),
            )

    def favourite(
        self, client_id: str, kind: str, item: str, on: bool, *, account=OWNER, viewer=""
    ) -> dict[str, Any]:
        if kind not in FAVOURITES:
            raise ValueError("Choose a track or an album.")
        client_id = client_id or self.media.agent.setup.settings.default_client_id
        with self.media.lock, self.media.db:
            if on:
                self.media.db.execute(
                    "INSERT OR IGNORE INTO media_favourites"
                    " (client, kind, item, account, viewer, added) VALUES (?,?,?,?,?,?)",
                    (client_id, kind, item, account, viewer, time.time()),
                )
            else:
                self.media.db.execute(
                    "DELETE FROM media_favourites WHERE client=? AND kind=? AND item=?"
                    " AND account=? AND viewer=?",
                    (client_id, kind, item, account, viewer),
                )
        return {"id": item, "on": on}

    # -- Automatic playlists ---------------------------------------------------------------------

    def matching(self, client_id: str, actor: Actor, rules: dict[str, Any]) -> list[str]:
        """The tracks an automatic playlist holds now, by artist, album and track number."""
        rules = checked_rules(rules)
        client_id = client_id or self.media.agent.setup.settings.default_client_id
        with self.media.reading() as db:
            hearts = {
                r["item"]
                for r in db.execute(
                    "SELECT item FROM media_favourites WHERE client=? AND kind='track'"
                    " AND account=? AND viewer=?",
                    (client_id, actor.account, actor.viewer),
                )
            }

        def passes(album: dict[str, Any], track: list[Any], rule: dict[str, str]) -> bool:
            name, value = rule["field"], rule["value"]
            year = int(album["year"]) if album["year"].isdigit() else 0
            if name == "genre":
                return plain(album["genre"]) == plain(value)
            if name == "artist":
                return plain(value) in plain(track[4] or album["artist"])
            if name == "after":
                return year >= int(value)
            if name == "before":
                return 0 < year < int(value)
            return track[0] in hearts

        every = all if rules["match"] == "all" else any
        albums = sorted(
            self.albums(client_id, actor), key=lambda a: (plain(a["artist"]), plain(a["album"]))
        )
        found = [
            track[0]
            for album in albums
            for track in album["tracks"]
            if every(passes(album, track, rule) for rule in rules["rules"])
        ]
        return found[: rules["limit"] or MAX_TRACKS]

    # -- Files other players read ----------------------------------------------------------------

    def _paths(self, client_id: str, seen: set[str]) -> dict[str, str]:
        """Each track's file, relative to its Library Folder and with forward slashes."""
        with self.media.reading() as db:
            rows = db.execute(
                "SELECT id, path, folder FROM media_items WHERE client=? AND c_kind='music'",
                (client_id,),
            ).fetchall()
        return {
            r["id"]: Path(r["path"]).relative_to(r["folder"]).as_posix()
            for r in rows
            if r["id"] in seen
        }

    def export(self, client_id: str, actor: Actor, media_ids: list[str]) -> str:
        """An .m3u8 of these tracks. Its paths start at the Library Folder: saved there, the file
        plays in any player."""
        client_id = client_id or self.media.agent.setup.settings.default_client_id
        tracks = {t[0]: (a, t) for a in self.albums(client_id, actor) for t in a["tracks"]}
        paths, lines = self._paths(client_id, set(media_ids) & set(tracks)), ["#EXTM3U"]
        for item in media_ids:
            if item in paths:
                album, track = tracks[item]
                name = " - ".join(filter(None, (track[4] or album["artist"], track[1])))
                lines += [f"#EXTINF:{track[2]},{' '.join(name.split())}", paths[item]]
        return "\n".join(lines) + "\n"

    def imported(self, client_id: str, actor: Actor, text: str) -> dict[str, Any]:
        """The tracks an .m3u or .m3u8 names, in its order: by the end of their path, else by
        artist and title. `missing` are the lines the library has nothing for."""
        client_id = client_id or self.media.agent.setup.settings.default_client_id
        albums = self.albums(client_id, actor)
        names: dict[tuple[str, str], str] = {}
        for album in albums:
            for track in album["tracks"]:
                names.setdefault((plain(track[4] or album["artist"]), plain(track[1])), track[0])
        files: dict[str, list[tuple[list[str], str]]] = {}
        seen = {t[0] for a in albums for t in a["tracks"]}
        for item, path in self._paths(client_id, seen).items():
            parts = path.lower().split("/")
            files.setdefault(parts[-1], []).append((parts, item))

        def by_path(line: str) -> str:
            parts = unquote(line).replace("\\", "/").lower().split("/")

            def shared(known: list[str]) -> int:
                pairs = zip(reversed(parts), reversed(known), strict=False)
                return sum(1 for _ in takewhile(lambda p: p[0] == p[1], pairs))

            found = sorted(((shared(known), item) for known, item in files.get(parts[-1], [])))
            # Two files of the same name, equally far from the line: neither is the one meant.
            if not found or (len(found) > 1 and found[-1][0] == found[-2][0]):
                return ""
            # "01.mp3" alone says nothing of the track.
            telling = found[-1][0] > 1 or re.search(r"[^\W\d_]{3}", Path(parts[-1]).stem)
            return found[-1][1] if telling else ""

        kept: list[str] = []
        missing: list[str] = []
        label = ""
        for line in map(str.strip, text.lstrip("\ufeff").splitlines()):
            if line.startswith("#EXTINF:"):
                label = line.partition(",")[2].strip()
            if not line or line.startswith("#"):
                continue
            artist, _, title = label.partition(" - ")
            item = names.get((plain(artist), plain(title)), "") if title else ""
            if item := by_path(line) or item:
                kept.append(item)
            else:
                missing.append(label or re.split(r"[\\/]", unquote(line))[-1])
            label = ""
        return {"media_ids": list(dict.fromkeys(kept))[:MAX_TRACKS], "missing": missing}
