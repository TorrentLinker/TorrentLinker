"""Small indexed records for the first paint of the local video shelves."""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

from torrentlinker.domain import ContentKind

# SQLite maintains this expression in the index on every insert/update, including old imports.
# Keep full descriptions, streams and artwork out of the scan. Read those for displayed IDs only.
_FIELDS = (
    "kind",
    "series",
    "series_display_year",
    "oav",
    "anime",
    "content_id",
    "genre",
    "season",
    "episode",
    "episode_numbers",
    "release",
    "missing",
    "incomplete",
)
_PROJECTION = (
    "json_object("
    + ",".join(f"'{key}',json_extract(body,'$.{key}')" for key in _FIELDS)
    + ",'has_art', (coalesce(json_extract(body,'$.artwork'),'')<>'' "
    "OR coalesce(json_extract(body,'$.remote_artwork'),'')<>''))"
)
_INDEX = "media_video_shelves"


def index(db):
    db.execute(
        f"CREATE INDEX IF NOT EXISTS {_INDEX} ON media_items"
        f"(client, (coalesce(c_series,'')<>''), added DESC, id, folder, path, {_PROJECTION}) "
        "WHERE c_kind='video'"
    )

    # Only shelf membership and aggregate counts are reusable. Progress, playback
    # rights, availability and display metadata are read for this viewer on each visit.
    db.execute(
        "CREATE TABLE IF NOT EXISTS media_opening_shelves ("
        "client TEXT, filters TEXT, generation TEXT DEFAULT (hex(randomblob(16))), "
        "plan TEXT, PRIMARY KEY(client,filters))"
    )
    for table in ("media_items", "media_ratings"):
        for event in ("INSERT", "UPDATE", "DELETE"):
            client = "old.client" if event == "DELETE" else "new.client"
            db.execute(
                f"CREATE TRIGGER IF NOT EXISTS opening_{table}_{event} AFTER {event} ON {table} "
                f"BEGIN DELETE FROM media_opening_shelves WHERE client={client}; END"
            )


def opening(media, client, scope, actor, limit, genres):
    from torrentlinker.media import _unfinished_path

    settings = media.setup(client).settings
    if scope == "adult" and not settings.adult_content:
        return {"rows": []}
    folders = {
        str(folder.path.absolute())
        for folder in settings.library_folders
        if (folder.kind is ContentKind.ADULT) == (scope == "adult")
    }
    if not folders:
        return {"rows": []}
    sees = media.visibility(client, actor)
    filters = json.dumps(
        [
            1,
            scope,
            limit,
            genres,
            sorted(folders),
            actor.owner,
            sorted(actor.permissions),
            actor.age_limit,
            None if actor.folders is None else sorted(actor.folders),
        ]
    )
    with media.lock, media.db:
        cached = media.db.execute(
            "SELECT generation,plan FROM media_opening_shelves WHERE client=? AND filters=?",
            (client, filters),
        ).fetchone()
        if cached is None:
            # Bound the cache even when a client is visited with many filter combinations.
            media.db.execute(
                "DELETE FROM media_opening_shelves WHERE rowid IN (SELECT rowid FROM "
                "media_opening_shelves WHERE client=? ORDER BY rowid DESC LIMIT -1 OFFSET 31)",
                (client,),
            )
            cached = media.db.execute(
                "INSERT INTO media_opening_shelves(client,filters) VALUES(?,?) "
                "ON CONFLICT(client,filters) DO UPDATE SET filters=excluded.filters "
                "RETURNING generation,plan",
                (client, filters),
            ).fetchone()
    if cached["plan"] is None:
        shelves = _group(media, client, scope, folders, sees, limit, genres)
        with media.lock, media.db:
            # An edit or rescan deletes the marker. Never reinstall a plan built before it.
            media.db.execute(
                "UPDATE media_opening_shelves SET plan=? WHERE client=? AND filters=? "
                "AND generation=?",
                (json.dumps(shelves), client, filters, cached["generation"]),
            )
    else:
        shelves = json.loads(cached["plan"])

    ids = {card["id"] for shelf in shelves for card in shelf["rows"]}
    ids.update(
        card["artwork_url"] for shelf in shelves for card in shelf["rows"] if card["artwork_url"]
    )
    if ids:
        placeholders = ",".join("?" for _ in ids)
        unfinished = media.incomplete_paths(client, cached_only=True)
        with media.lock:
            records = media.db.execute(
                f"SELECT * FROM media_items WHERE client=? AND id IN ({placeholders})",
                (client, *ids),
            ).fetchall()
            cards = {}
            for record in records:
                if record["folder"] not in folders or not sees(record):
                    continue
                item = media.row(record, check=False, account=actor.account, viewer=actor.viewer)
                if _unfinished_path(Path(record["path"]), unfinished):
                    item.update(
                        available=False, availability="unfinished", reason="File is unfinished."
                    )
                for key in ("subtitles", "embedded_subtitles", "release_details"):
                    item.pop(key, None)  # The detail panel requests these when opened.
                cards[record["id"]] = item
        for shelf in shelves:
            visible = []
            for card in shelf["rows"]:
                item = cards.get(card["id"])
                if item is None:
                    continue
                if card.get("series_card"):
                    item = {
                        **item,
                        **{
                            k: card[k]
                            for k in (
                                "title",
                                "series_card",
                                "episode_count",
                                "seasons",
                                "content_id",
                            )
                        },
                    }
                    if art := cards.get(card["artwork_url"]):
                        item["artwork_url"] = art["artwork_url"]
                visible.append(item)
            shelf["rows"] = visible
    return {"rows": shelves}


def _group(media, client, scope, folders, sees, limit, genres):
    from torrentlinker.media import genres_of, is_anime

    series_filter = {
        "films": "AND (coalesce(c_series,'')<>'')=0",
        "series": "AND (coalesce(c_series,'')<>'')=1",
    }.get(scope, "")
    with media.lock:
        records = media.db.execute(
            f"SELECT id,folder,path,{_PROJECTION} AS body FROM media_items INDEXED BY {_INDEX} "
            f"WHERE client=? AND c_kind='video' {series_filter} ORDER BY added DESC,id",
            (client,),
        ).fetchall()

    films = []
    videos = []
    for record in records:
        if record["folder"] not in folders or not sees(record):
            continue
        row = json.loads(record["body"])
        if scope in {"series", "films", "anime"} and is_anime(row, record["path"]) != (
            scope == "anime"
        ):
            continue
        row["id"] = record["id"]
        # _series_cards can inherit a poster from another visible episode.
        row["artwork_url"] = record["id"] if row["has_art"] else ""
        row["oav"] = bool(row["oav"])
        row["available"] = not (row["missing"] or row["incomplete"])
        if row["series"] and row["series_display_year"]:
            row["series"] += f" ({row['series_display_year']})"
        if not row["series"]:
            films.append(row)
        videos.append(row)

    def editions(rows):
        by_content = {}
        for row in rows:
            key = row["content_id"] or row["id"]
            previous = by_content.get(key)
            if previous is None or (not previous["available"] and row["available"]):
                by_content[key] = row
        return list(by_content.values())

    film_cards = editions(films)
    if scope == "series":
        recent = media._series_cards(videos)
    elif scope == "films":
        recent = film_cards
    else:
        recent = editions(media._fold_series(videos))
    apart = {"anime": scope == "anime"} if scope in {"anime", "series", "films"} else {}
    if scope == "adult":
        apart = {"adult": True}
    shelves = []

    def add(key, title, rows, filters):
        if rows:
            shelves.append(
                dict(key=key, title=title, rows=rows[:limit], total=len(rows), filters=filters)
            )

    add(
        "recent", "", recent, {"view": scope if scope in {"films", "series"} else "recent", **apart}
    )
    if scope == "anime":
        for key, oav in (("series", False), ("oav", True)):
            # Series shelves use episode order rather than the mixed recent order.
            series = media._series_cards([r for r in videos if r["series"] and r["oav"] == oav])
            add(key, "", series, {"view": "series", "anime": True, "oav": oav})
        add("films", "", film_cards, {"view": "films", "anime": True})

    genre_view = {"anime": "all", "adult": "all", "series": "series"}.get(scope, "films")
    genre_cards = film_cards if genre_view == "films" else recent
    counts = Counter(genre for row in genre_cards for genre in genres_of(row["genre"]))
    minimum = 2 if scope in {"series", "anime"} else 3
    top = [
        g
        for g, n in sorted(counts.items(), key=lambda item: (-item[1], item[0]))[:genres]
        if n >= minimum
    ]
    groups: dict[str, list] = {g: [] for g in top}
    for row in films if genre_view == "films" else videos:
        for genre in genres_of(row["genre"]):
            if genre in groups:
                groups[genre].append(row)
    for genre, matching in groups.items():
        if genre_view == "series":
            matches = media._series_cards(matching)
        elif genre_view == "all":
            matches = editions(media._fold_series(matching))
        else:
            matches = editions(matching)
        add("genre", genre, matches, {"view": genre_view, "genre": genre, **apart})

    for shelf in shelves:
        shelf["rows"] = [
            {
                key: card[key]
                for key in (
                    "id",
                    "artwork_url",
                    "title",
                    "series_card",
                    "episode_count",
                    "seasons",
                    "content_id",
                )
                if key in card
            }
            for card in shelf["rows"]
        ]
    return shelves
