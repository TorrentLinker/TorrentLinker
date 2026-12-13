"""Reconcile indexed videos with the exact releases registered in their torrent client."""

from __future__ import annotations

import json
import re
from collections import defaultdict
from pathlib import Path

from torrentlinker.library_items import is_pack_extra, season_layout_episode
from torrentlinker.library_series import name_key
from torrentlinker.paths import PathMapper
from torrentlinker.reseed_links import relative_path
from torrentlinker.torrent_meta import read_torrent

_SPECIAL = re.compile(r"(?:^|[ ._-])HS[ ._-]*\d+(?=$|[ ._-])", re.I)
_MACHINE = {"filename", "film index", "c411 release description", "registered release"}
_FEATURE = re.compile(r"\b(?:film|movie|feature film)\b")


def _registered_rows(setup, observed, rows, stop):
    """Match client file indices and byte lengths, skipping directories outside the index."""
    from torrentlinker.media import VIDEO

    releases = setup.store.catalogue_metadata([t.hash.lower() for t in observed])
    mapper = PathMapper(setup.settings.path_mappings)
    roots = {Path(r["folder"]) for r in rows.values()}
    matches = {}
    ambiguous = set()
    for torrent in observed:
        if stop.is_set():
            break
        release = releases.get(torrent.hash.lower(), {})
        media = release.get("media") or {}
        if (
            torrent.progress < 1
            or media.get("kind") not in {"movie", "tv"}
            or not media.get("title")
        ):
            continue
        base = Path(mapper.to_local(str(torrent.save_path)))
        content = Path(mapper.to_local(str(torrent.content_path))) if torrent.content_path else base
        if not any(content.is_relative_to(r) or r.is_relative_to(content) for r in roots):
            continue
        try:
            client = setup.client()
            direct = rows.get(content)
            if (
                media["kind"] == "movie"
                and direct is not None
                and torrent.size == direct["size"]
                and torrent.size > 0
                and content.is_relative_to(base)
            ):
                from torrentlinker.domain import TorrentFile

                listing = [TorrentFile(0, content.relative_to(base).as_posix(), torrent.size)]
            else:
                listing = client.file_listing(torrent.hash)
            videos = [f for f in listing if Path(f.name).suffix.lower() in VIDEO]
            if media["kind"] == "movie" and len(videos) != 1:
                continue  # A collection does not identify its individual features.
            originals = {}
            if media["kind"] == "tv":
                data = setup.store.cached_torrent(torrent.hash) or client.export_torrent(
                    torrent.hash
                )
                meta = read_torrent(data)
                files = list(meta.files.items())
                if (
                    meta.infohash.lower() != torrent.hash.lower()
                    or sorted(f.index for f in listing) != list(range(len(files)))
                    or any(f.size != files[f.index][1] for f in listing)
                ):
                    continue
                originals = {f.index: files[f.index][0] for f in videos}
            for f in videos:
                path = base / relative_path(f.name)
                row = rows.get(path)
                if not f.wanted or row is None or row["size"] != f.size:
                    continue
                value = (release, Path(originals.get(f.index, torrent.name)), torrent.hash.lower())
                if path in matches and matches[path][0].get("media") != media:
                    ambiguous.add(path)
                else:
                    matches[path] = value
        except Exception:
            # Offline client, unsupported export, or an active rename: retry on the next scan.
            continue
    for path in ambiguous:
        matches.pop(path, None)
    return matches


def reconcile(library, client_id, setup, observed, stop):
    changed = 0
    if (
        observed
        and hasattr(setup.store, "catalogue_metadata")
        and getattr(setup.store, "tracker", "c411") == "c411"
    ):
        with library.lock:
            rows = {
                Path(r["path"]): r
                for r in library.db.execute(
                    "SELECT id,path,folder,size,body FROM media_items "
                    "WHERE client=? AND c_kind='video'",
                    (client_id,),
                )
            }
        matches = _registered_rows(setup, observed, rows, stop)
        changed = apply(library, client_id, rows, matches, stop)
    if stop.is_set():
        return changed
    return (
        changed
        + _fill_unmatched(library, client_id, stop)
        + _fill_series_siblings(library, client_id, stop)
    )


def apply(library, client_id, rows, matches, stop):
    """Use only matching registrations. Preserve sidecar identities and conflicting editions."""
    titles = defaultdict(set)
    folders = defaultdict(set)
    entries = []
    specific = {}
    locations = defaultdict(set)
    for path, (release, original, digest) in matches.items():
        row = rows[path]
        body = json.loads(row["body"])
        if body.get("identity_source") not in _MACHINE or body.get("incomplete"):
            continue
        media = release["media"]
        tv = media["kind"] == "tv"
        parts = path.relative_to(row["folder"]).parts
        folder = (row["folder"], parts[0])
        tagged = re.search(r"\[tmdbid-(\d+)\]", parts[0], re.I)
        if tagged and media.get("tmdbId") and tagged[1] != str(media["tmdbId"]):
            continue
        extra = is_pack_extra(original) or "extras" in [s.casefold() for s in parts[1:-1]]
        numbering = season_layout_episode(original)
        if tv:
            if (
                extra
                and not body.get("series")
                and not (is_pack_extra(original) or _SPECIAL.search(original.stem) or numbering)
            ):
                continue  # The pack also contains a separately released feature.
            if (
                _FEATURE.search(name_key(original.stem))
                and not body.get("series")
                and not numbering
            ):
                continue
            if not (body.get("series") or extra or numbering or _SPECIAL.search(original.stem)):
                continue
            work = (name_key(media["title"]), str(media.get("year") or ""))
            folders[folder].add(work)
            locations[work].add(folder)
            if not extra:
                label = body.get("series") or media["title"]
                titles[work].add(label)
                aliases = {name_key(media["title"]), name_key(media.get("originalTitle") or "")}
                # Keep regional qualifiers ("Shameless UK") when the source only says
                # "Shameless". A more specific registered name can repair "Star Wars".
                if re.search(
                    r"(?i)(?:^|[. _-])(?:dvdrip|bluray|web[.-]?dl|x26[45])(?:$|[. _-])", label
                ):
                    specific[work] = media["title"]
                if name_key(label) not in aliases and any(
                    alias and alias in name_key(str(original)) and alias not in name_key(label)
                    for alias in aliases
                ):
                    specific[work] = media["title"]
        elif body.get("series"):
            continue
        entries.append((row, body, release, original, digest, folder, extra, numbering))
    owners = defaultdict(set)
    used = {
        value
        for _, body, *_ in entries
        for value in (body.get("remote_artwork"), body.get("description"))
        if value
    }
    with library.lock:
        for table in ("film_c411", "series_c411", "film_meta", "series_meta"):
            for name, original_name, year, overview, poster in library.db.execute(
                f"SELECT title,original_title,year,overview,poster FROM {table}"
            ):
                for value in (poster, overview):
                    if value and value in used:
                        owners[value].add(
                            (name_key(name or ""), name_key(original_name or ""), str(year or ""))
                        )
    labels_by_work = {
        work: specific.get(work) or (next(iter(names)) if len(names) == 1 else None)
        for work, names in titles.items()
    }
    displayed_editions = defaultdict(set)
    undated = defaultdict(set)
    for _, body, release, *_ in entries:
        media = release["media"]
        if media["kind"] == "tv":
            work = name_key(media["title"]), str(media.get("year") or "")
            label = labels_by_work.get(work) or media["title"]
            displayed_editions[label].add(work)
            if not body.get("series_display_year"):
                undated[label].add(work)
    updates = []
    for row, body, release, original, digest, folder, extra, numbering in entries:
        media = release["media"]
        title = media["title"]
        tv = media["kind"] == "tv"
        if tv:
            work = (name_key(title), str(media.get("year") or ""))
            if len(folders[folder]) != 1:
                continue  # Conflicting pack records inside one folder cannot retitle that show.
            label = labels_by_work.get(work) or title
            if (extra or _SPECIAL.search(original.stem)) and not body.get("oav"):
                # Multiple alternate cuts or credit sequences can share a number. Keep
                # their file identities distinct in the special-season shelf.
                body.update(season=0, episode=None, episode_title=original.stem)
                body.pop("episode_numbers", None)
            elif numbering:
                body.update(season=numbering[0], episode=numbering[1])
            if label != body.get("series") or extra or numbering:
                body.update(series=label, series_source="pack")
                body["series_folder_alias"] = re.sub(r" \(\d{4}\)$", "", folder[1])
            if len(displayed_editions[label]) > 1 and len(undated[label]) > 1 and work[1]:
                body["series_display_year"] = work[1]
            elif body.get("series_display_year") != work[1] or len(locations[work]) > 1:
                body.pop("series_display_year", None)
        else:
            body["title"] = title
            if media.get("year"):
                body["year"] = str(media["year"])
        # A local poster or NFO takes precedence. An asset downloaded for another
        # remote poster is invalid once the source URL changes.
        previous_poster = body.get("remote_artwork")
        aliases = {name_key(title), name_key(media.get("originalTitle") or "")} - {""}

        other_poster = _other_work(owners.get(previous_poster), aliases, media.get("year"))

        poster = release.get("posterUrl") or ""
        if (
            poster.startswith("https://image.tmdb.org/")
            and poster != body.get("remote_artwork")
            and (not body.get("remote_artwork") or other_poster)
        ):
            if body.get("remote_artwork") and str(body.get("artwork", "")).startswith("asset:"):
                body.pop("artwork", None)
            body["remote_artwork"] = poster
        for field, key in (
            ("description", "overview"),
            ("original_title", "originalTitle"),
            ("genre", "genres"),
        ):
            value = media.get(key)
            if isinstance(value, list):
                value = ", ".join(
                    str(v.get("name") or "") if isinstance(v, dict) else str(v) for v in value
                )
            if value and (
                not body.get(field)
                or _other_work(owners.get(body.get(field)), aliases, media.get("year"))
                or field in {"genre", "original_title"}
                and other_poster
            ):
                body[field] = value
        if (
            json.dumps(body) != row["body"]
            and media.get("tmdbType") == media["kind"]
            and str(media.get("tmdbId") or "").isdigit()
        ):
            body["tmdb_id"] = str(media["tmdbId"])
        if not (
            body.get("description")
            and body.get("genre")
            and (body.get("artwork") or body.get("remote_artwork"))
        ):
            _fill_from_work(library, body, media)
        if json.dumps(body) == row["body"]:
            continue
        if tv:
            body["registered_series_year"] = work[1]
        body.update(identity_source="registered release", release_details=digest)
        updated = json.dumps(body)
        if updated != row["body"]:
            updates.append((updated, client_id, row["id"], row["body"]))
    if stop.is_set():
        return 0
    with library.lock, library.db:
        # A concurrent move or manual correction wins over this scan snapshot.
        changed = library.db.executemany(
            "UPDATE media_items SET body=? WHERE client=? AND id=? AND body=?", updates
        ).rowcount
    return changed


def _other_work(candidates, aliases, year):
    return bool(candidates) and not any(
        aliases.intersection((title, original)) and (not date or not year or date == str(year))
        for title, original, date in candidates
    )


def _fill_from_work(library, body, media):
    from torrentlinker.media_tracker import film_key

    table = "series_c411" if media["kind"] == "tv" else "film_c411"
    year = str(media.get("year") or body.get("year") or "")
    if not year:
        return
    with library.lock:
        row = library.db.execute(
            f"SELECT * FROM {table} WHERE tkey=? AND year=?",
            (film_key(media["title"], year), year),
        ).fetchone()
    if row and name_key(media["title"]) in {
        name_key(row["title"]),
        name_key(row["original_title"] or ""),
    }:
        from torrentlinker.tracker_films import TrackerFilms

        TrackerFilms._library_fill(body, {**dict(row), "title": ""})


def _fill_unmatched(library, client_id, stop):
    """Match both catalogue languages and the year. Ambiguous names stay unresolved."""
    from torrentlinker.tracker_films import TrackerFilms

    with library.lock:
        items = library.db.execute(
            "SELECT id,body FROM media_items WHERE client=? AND c_kind='video' "
            "AND (COALESCE(json_extract(body,'$.description'),'')='' OR "
            "COALESCE(json_extract(body,'$.genre'),'')='' OR "
            "(COALESCE(json_extract(body,'$.remote_artwork'),'')='' AND "
            "COALESCE(json_extract(body,'$.artwork'),'')=''))",
            (client_id,),
        ).fetchall()
    changes = []
    for tv in (False, True):
        targets = defaultdict(list)
        for row in items:
            body = json.loads(row["body"])
            if bool(body.get("series")) != tv or body.get("identity_source") not in _MACHINE:
                continue
            title, year = body.get("series") or body["title"], str(body.get("year") or "")
            if title and year:
                targets[name_key(title), year].append((row, body))
        if not targets:
            continue
        table = "series_c411" if tv else "film_c411"
        candidates = defaultdict(dict)
        with library.lock:
            for facts in library.db.execute(
                f"SELECT * FROM {table} WHERE year<>'' AND (overview<>'' OR poster<>'') "
                "ORDER BY fetched"
            ):
                work = name_key(facts["original_title"] or facts["title"]), facts["year"]
                for alias in (facts["title"], facts["original_title"]):
                    key = (name_key(alias or ""), facts["year"])
                    if key in targets:
                        candidates[key][work] = facts
        for key, group in targets.items():
            found = list(candidates[key].values())
            if len(found) != 1:
                continue
            for row, body in group:
                if TrackerFilms._library_fill(body, {**dict(found[0]), "title": ""}):
                    changes.append((json.dumps(body), client_id, row["id"], row["body"]))
    if stop.is_set():
        return 0
    with library.lock, library.db:
        return library.db.executemany(
            "UPDATE media_items SET body=? WHERE client=? AND id=? AND body=?", changes
        ).rowcount


def _fill_series_siblings(library, client_id, stop):
    """Reuse a series record verified on a sibling, without copying an episode's own plot."""
    from torrentlinker.media import series_folder
    from torrentlinker.tracker_films import TrackerFilms

    if stop.is_set():
        return 0
    with library.lock:
        records = {
            r[0].removeprefix("c411-details:"): json.loads(r[1])
            for r in library.db.execute(
                "SELECT key,body FROM media_options WHERE key GLOB 'c411-details:*'"
            )
        }
        rows = library.db.execute(
            "SELECT id,path,body FROM media_items WHERE client=? AND c_series!=''", (client_id,)
        ).fetchall()
    groups = defaultdict(dict)
    incomplete = []
    for row in rows:
        path = Path(row["path"])
        if not series_folder(path):
            continue
        body = json.loads(row["body"])
        key = path.parent.parent, name_key(body["series"])
        identifier = str(body.get("tmdb_id") or "")
        if identifier:
            found = records.get(body.get("release_details"), {})
            groups[key].setdefault(identifier, {})
            if (
                found.get("type") == "tv"
                and str(found.get("id")) == identifier
                and key[1]
                in {name_key(found.get("title") or ""), name_key(found.get("originalTitle") or "")}
            ):
                groups[key][identifier] = found
        if body.get("identity_source") in _MACHINE and not (
            body.get("description")
            and body.get("genre")
            and (body.get("remote_artwork") or body.get("artwork"))
        ):
            incomplete.append((row, body, key))
    changes = []
    for row, body, key in incomplete:
        works = groups[key]
        if len(works) != 1:
            continue
        identifier, facts = next(iter(works.items()))
        if not facts:
            continue
        if TrackerFilms._library_fill(
            body,
            dict(
                overview=facts.get("overview"),
                original_title=facts.get("originalTitle"),
                poster=facts.get("posterUrl"),
                genres=json.dumps(facts.get("genres") or []),
            ),
        ):
            body["tmdb_id"] = identifier
            changes.append((json.dumps(body), client_id, row["id"], row["body"]))
    if stop.is_set():
        return 0
    with library.lock, library.db:
        return library.db.executemany(
            "UPDATE media_items SET body=? WHERE client=? AND id=? AND body=?", changes
        ).rowcount
