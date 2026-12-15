"""Read-only inventory and file evidence for the Sonarr/Radarr migration screen."""

from __future__ import annotations

from collections import Counter, defaultdict
from pathlib import Path, PurePosixPath

import httpx

from torrentlinker import net
from torrentlinker.arr_profiles import metadata_types, translate
from torrentlinker.arr_whisparr import identities, identity, readable
from torrentlinker.paths import PathMapper
from torrentlinker.ranger import same_media
from torrentlinker.tmdb import Tmdb

BUCKETS = ("imported", "skipped", "conflicted", "unsupported")
# What each app calls the import of a download: Sonarr and Radarr, then Lidarr.
IMPORTED = ("downloadfolderimported", "downloadimported")


def rows(source, resource, **params):
    result = source.request("GET", resource, **params)
    if not isinstance(result, list) or not all(isinstance(row, dict) for row in result):
        raise ValueError(f"Invalid {resource} inventory.")
    return sorted(result, key=lambda row: row["id"])


def pages(source, resource):
    collected = {}
    page = 1
    while True:
        result = source.request("GET", resource, page=page, pageSize=250)
        records = result["records"]
        before = len(collected)
        collected.update((row["id"], row) for row in records)
        if len(collected) >= result["totalRecords"]:
            return [collected[key] for key in sorted(collected)]
        if len(collected) == before:
            raise ValueError(f"The {resource} inventory changed during the preview. Retry.")
        page += 1


def rooted(remote, roots):
    path = PurePosixPath(remote or "")
    if not path.is_absolute() or ".." in path.parts:
        return None
    return next((root for root in roots if path.is_relative_to(root)), None)


def source_mapping(remote, candidates):
    """Translations may remove a container prefix, retaining whole path components."""
    if not remote.is_absolute() or ".." in remote.parts:
        return None
    ranked = defaultdict(set)
    for candidate in candidates:
        candidate = Path(candidate)
        parts = remote.parts[1:]
        for count in range(len(parts), 0, -1):
            suffix = parts[-count:]
            # A configured directory can itself be the root or contain the suffix.
            proposal = (
                candidate if candidate.parts[-count:] == suffix else candidate.joinpath(*suffix)
            )
            resolved = proposal.resolve()
            if resolved.is_relative_to(candidate.resolve()) and resolved.is_dir():
                ranked[count].add(resolved)
                break
    if not ranked:
        return None
    best = ranked[max(ranked)]
    return best.pop() if len(best) == 1 else None


def registrations(setup, wanted):
    found = defaultdict(list)
    if not wanted:
        return found
    wanted_keys = {identifier.casefold() for identifier in wanted}
    for profile in setup.settings.client_profiles:
        scope = setup.for_client(profile.id)
        client = scope.client()
        mapper = PathMapper(scope.settings.path_mappings)
        for torrent in client.torrents(with_files=False):
            hash_ = torrent.hash.casefold()
            if hash_ in wanted_keys:
                found[hash_].append((profile.id, torrent, mapper, client.files(torrent.hash)))
    from torrentlinker.usenet_clients import registrations as usenet_registrations

    for hash_, entries in usenet_registrations(setup, wanted).items():  # SABnzbd, NZBGet (#290)
        found[hash_].extend(entries)
    return found


def local_file(setup, path, size):
    try:
        path = setup.path_under_root(str(path), directory=False)
        return path if path.is_file() and path.stat().st_size == size else None
    except (OSError, RuntimeError, ValueError):
        return None


def proof(setup, item, root, local, events, found):
    source = PurePosixPath(item["path"])
    size = item["size"]
    original = local_file(setup, local.joinpath(*source.relative_to(root).parts), size)
    if not original or not original.is_relative_to(local):
        return None, "file_missing_or_size_differs"
    matches = set()
    for event in events:
        data = event.get("data") or {}
        if str(event.get("eventType", "")).lower() not in IMPORTED:
            continue
        if data.get("importedPath") and data["importedPath"] != str(source):
            continue
        if event.get("downloadId"):
            matches.add(event["downloadId"].casefold())
    if not matches:
        return None, "no_import_history"
    if len(matches) != 1:
        return None, "ambiguous_import_history"
    hash_ = matches.pop()
    clients = found.get(hash_, [])
    if len(clients) != 1:
        return None, "ambiguous_torrent" if clients else "torrent_missing"
    profile, torrent, mapper, files = clients[0]
    choices = []
    for name, length in files.items():
        relative = PurePosixPath(name)
        if relative.is_absolute() or ".." in relative.parts or length != size:
            continue
        raw = str(torrent.save_path.joinpath(*relative.parts))
        path = local_file(setup, mapper.to_local(raw), size)
        if not path:
            continue
        if path == original:
            relation = "docker_path_alias"
        elif path.samefile(original):
            relation = "hardlink"
        elif same_media(path, original):
            relation = "independent_copy"
        else:
            continue
        choices.append(
            dict(
                source_path=str(source),
                local_path=str(original),
                size=size,
                download_id=hash_,
                client_id=profile,
                client_path=raw,
                torrent_local_path=str(path),
                relationship=relation,
            )
        )
    if len(choices) == 1:
        return choices[0], "verified"
    return None, "ambiguous_torrent_file" if choices else "torrent_file_differs"


def follows_title(bucket, record):
    """Whether Import gives this film a follow: monitored, identified, and either held with a
    verified path or without a file yet (wanted)."""
    if not record.get("monitored") or not record.get("tmdb_id"):
        return False
    return (bucket == "imported" and record["reason"] == "verified_path") or (
        bucket == "skipped" and record["reason"] == "no_file"
    )


def adoption(queue, parent_key, found, titles):
    """The downloads still pending in the Source's queue, as Import would adopt them (#258):
    the title's follow, and whether TorrentLinker ranges the torrent once it completes after
    the takeover (it needs the follow's title and a torrent in a client)."""
    adopted = []
    for row in queue:
        download = str(row.get("downloadId") or "").casefold()
        title = titles.get(row.get(parent_key))
        queued = row.get("title") or ""
        size, left = row.get("size") or 0, row.get("sizeleft") or 0
        done = round(100 * (size - left) / size) if size > 0 else 0
        entry = dict(
            title=queued,
            film=(title[1].get("title") if title else "") or queued,
            release=queued,
            progress=max(0, min(100, done)),
            movie_id=row.get(parent_key),
            download_id=download,
            follow=bool(title and follows_title(*title)),
            range=False,
            folder=None,
            client_id=None,
            reason="adopted",
        )
        if parent_key == "seriesId":  # a series' download is one episode, or a pack of several
            entry.update(episode_id=row.get("episodeId"), season=row.get("seasonNumber"))
        if parent_key == "artistId":  # an artist's download is one album
            entry.update(album_id=row.get("albumId"))
        if not found.get(download):
            entry["reason"] = (
                "usenet_missing"
                if str(row.get("protocol", "")).lower() == "usenet"
                else "torrent_missing"
            )
        else:
            profile, torrent, mapper, _ = found[download][0]
            entry["progress"] = max(0, min(100, round(100 * float(torrent.progress or 0))))
            entry.update(
                folder=str(Path(mapper.to_local(str(torrent.save_path))))
                if str(torrent.save_path) != "."  # a Usenet job still downloading has none
                else None,
                client_id=profile,
            )
            entry["range"] = entry["follow"]
            if not entry["follow"]:
                entry["reason"] = "no_follow"
        adopted.append(entry)
    return adopted


def series_identities(setup, titles):
    ids = {t["id"]: t.get("tmdbId") for t in titles}
    missing = {
        t["tvdbId"]
        for t in titles
        if not ids[t["id"]] and t.get("tvdbId") and t.get("seriesType") != "daily"
    }
    if not missing or not (key := setup.secrets.get("tmdb-api-key")):
        return ids
    with net.client(timeout=15) as session:
        tmdb = Tmdb(key, http=session)
        translations = {}
        for tvdb in sorted(missing):
            try:
                translations[tvdb] = tmdb.series_from_tvdb(tvdb)
            except httpx.HTTPStatusError as failure:
                if failure.response.status_code != 404:
                    raise ValueError(
                        "TMDb lookup failed. Check the TMDb connection and retry."
                    ) from None
                translations[tvdb] = None
            except httpx.HTTPError:
                raise ValueError(
                    "TMDb lookup failed. Check the TMDb connection and retry."
                ) from None
        return {t["id"]: ids[t["id"]] or translations.get(t.get("tvdbId")) for t in titles}


def preview(setup, source, app, scene_ids=None):
    status = source.status(app)
    if app == "readarr":  # its import reads root folders, authors and books itself (#270)
        return {
            "source": status,
            "roots": [{"source": r["path"], "local": None, "proof": None}
                      for r in rows(source, "rootfolder")],
            "counts": {b: 0 for b in BUCKETS}, "records": {b: [] for b in BUCKETS},
            "profiles": [], "metadata_profiles": [], "adoption": [],
        }  # fmt: skip
    adult = app == "whisparr"  # a title is a scene or a film, by its StashDB or TPDB id (#286)
    if adult:
        source = readable(source, status, scene_ids)  # a v2 is read as the movies of a Radarr
    series = app == "sonarr"
    music = app == "lidarr"
    kind = "series" if series else "artist" if music else "movie"
    file_kind = "episodefile" if series else "trackfile" if music else "moviefile"
    parent_key = "seriesId" if series else "artistId" if music else "movieId"
    exclusion_kind = "importlistexclusion" if series or music else "exclusions"
    roots = sorted(
        (PurePosixPath(r["path"]) for r in rows(source, "rootfolder")),
        key=lambda r: (-len(r.parts), str(r)),
    )
    candidates = [*setup.roots, *(folder.path for folder in setup.settings.library_folders)]
    mappings = {r: source_mapping(r, candidates) for r in roots}
    titles = rows(source, kind)
    if adult:  # a scene is identified by its StashDB or TPDB id, never by its name
        ids = {t["id"]: identity(t) for t in titles}
    elif music:  # an artist is identified by its MusicBrainz id, never by its name
        ids = {t["id"]: str(t.get("foreignArtistId") or "").lower() for t in titles}
    elif series:
        ids = series_identities(setup, titles)
    else:
        ids = {t["id"]: t.get("tmdbId") for t in titles}
    inventory = {
        key: rows(source, key) for key in ("downloadclient", "qualityprofile", exclusion_kind)
    }
    translated = translate(
        inventory["qualityprofile"], [] if music else rows(source, "customformat"), app
    )
    queue = pages(source, "queue")
    history = pages(source, "history")
    events = defaultdict(list)
    for row in history:
        events[row.get(parent_key)].append(row)
    found = registrations(
        setup,
        {
            str(row["downloadId"])
            for row in history
            if row.get("downloadId") and str(row.get("eventType", "")).lower() in IMPORTED
        }
        | {str(row["downloadId"]) for row in queue if row.get("downloadId")},
    )
    records = {bucket: [] for bucket in BUCKETS}

    def add(bucket, kind, row, reason, **details):
        records[bucket].append(
            dict(
                kind=kind,
                id=row["id"],
                title=row.get("title") or row.get("name") or row.get("artistName") or "",
                reason=reason,
                **details,
            )
        )

    files = []
    episodes = {}
    albums = {}
    file_episodes = defaultdict(set)
    for title in titles:
        params = {parent_key: title["id"]}
        if music:
            albums[title["id"]] = rows(source, "album", **params)
        if series:
            episodes[title["id"]] = rows(source, "episode", **params)
            for episode in episodes[title["id"]]:
                file_episodes[episode.get("episodeFileId")].add(episode["id"])
        for row in rows(source, file_kind, **params):
            path = row.get("path") or str(PurePosixPath(title["path"]) / row["relativePath"])
            files.append((title, {**row, "path": path}))
    root_proofs = {}
    attempted = {}
    repeated_paths = Counter(row["path"] for _, row in files)
    for title, row in files:
        root = rooted(row["path"], roots)
        if (
            root is None
            or not mappings[root]
            or root in root_proofs
            or repeated_paths[row["path"]] > 1
        ):
            continue
        history_rows = events[title["id"]]
        if series:
            history_rows = [
                e
                for e in history_rows
                if e.get("episodeId") in file_episodes[row["id"]]
                or (e.get("data") or {}).get("importedPath") == row["path"]
            ]
        if music:
            history_rows = [
                e
                for e in history_rows
                if e.get("albumId") == row.get("albumId")
                or (e.get("data") or {}).get("importedPath") == row["path"]
            ]
        evidence, reason = proof(setup, row, root, mappings[root], history_rows, found)
        attempted[row["id"]] = reason
        if evidence:
            root_proofs[root] = evidence
    summary = [
        {
            "source": str(r),
            "local": str(mappings[r]) if mappings[r] else None,
            "proof": root_proofs.get(r),
        }
        for r in roots
    ]
    exclusion_key = "tvdbId" if series else "foreignId" if music else "tmdbId"
    excluded = {
        str(r[exclusion_key]).lower() if music else r[exclusion_key]
        for r in inventory[exclusion_kind]
        if r.get(exclusion_key)
    }
    if adult:
        excluded = {identity(r) for r in inventory[exclusion_kind]} - {""}
    identity_counts = Counter(ids.values())
    title_issues = {}
    for title in titles:
        identified = ids[title["id"]]
        if series and title.get("seriesType") == "daily":
            title_issues[title["id"]] = ("unsupported", "daily_series")
        elif not identified:
            title_issues[title["id"]] = (
                "conflicted",
                "untranslated_tvdb_id"
                if series
                else "missing_musicbrainz_id"
                if music
                else "missing_stash_or_tpdb_id"
                if adult
                else "missing_tmdb_id",
            )
        elif identity_counts[identified] > 1:
            title_issues[title["id"]] = ("conflicted", "duplicate_tmdb_id")
        elif (identified if music or adult else title.get(exclusion_key)) in excluded:
            title_issues[title["id"]] = ("skipped", "excluded")
    file_results = {}
    by_title = defaultdict(list)
    for title, row in files:
        root = rooted(row["path"], roots)
        local = None
        if title["id"] in title_issues:
            bucket, reason = title_issues[title["id"]]
        elif root is None or not mappings[root]:
            bucket, reason = "skipped", "unmapped_root"
        elif repeated_paths[row["path"]] > 1:
            bucket, reason = "conflicted", "duplicate_destination"
        elif root not in root_proofs:
            reason = attempted.get(row["id"], "unproven_root")
            bucket = "conflicted" if reason.startswith("ambiguous_") else "skipped"
        else:
            local = local_file(
                setup, mappings[root] / PurePosixPath(row["path"]).relative_to(root), row["size"]
            )
            if local and local.is_relative_to(mappings[root]):
                bucket, reason = "imported", "verified_path"
            else:
                local = None
                bucket, reason = "conflicted", "file_missing_or_size_differs"
        file_results[row["id"]] = (bucket, reason, str(local) if local else None)
        add(
            bucket,
            file_kind,
            row,
            reason,
            local_path=str(local) if local else None,
            parent_id=title["id"],
            **({"album_id": row.get("albumId")} if music else {}),
        )
        by_title[title["id"]].append((bucket, reason))
    for title in titles:
        parent = title["id"]
        bucket, reason = title_issues.get(parent) or next(
            iter(by_title[parent]), ("skipped", "no_file")
        )
        extra = (
            dict(tvdb_id=title.get("tvdbId"), new_items=title.get("monitorNewItems"))
            if series
            else dict(mbid=ids[parent], new_items=title.get("monitorNewItems"))
            if music
            else dict(ids=identities(title), studio=title.get("studio") or "")
            if adult
            else {}
        )
        add(
            bucket,
            kind,
            title,
            reason,
            tmdb_id=ids[parent],
            monitored=bool(title.get("monitored")),
            year=title.get("year"),
            imdb_id=title.get("imdbId"),
            source_root=str(rooted(title.get("path"), roots) or ""),
            quality_profile_id=title.get("qualityProfileId"),
            **({"metadata_profile_id": title.get("metadataProfileId")} if music else {}),
            **extra,
        )
        if music:
            for album in albums[parent]:
                mine = [
                    file_results[f["id"]] for t, f in files if t["id"] == parent
                    and f.get("albumId") == album["id"]
                ]  # fmt: skip
                if parent in title_issues:
                    place = title_issues[parent]
                elif not mine:
                    place = ("skipped", "no_file")
                else:
                    place = next(((b, r) for b, r, _ in mine if b != "imported"), mine[0][:2])
                add(
                    place[0],
                    "album",
                    album,
                    place[1],
                    artist_id=parent,
                    mbid=str(album.get("foreignAlbumId") or "").lower(),
                    monitored=bool(album.get("monitored")),
                    year=str(album.get("releaseDate") or "")[:4],
                    album_type=album.get("albumType") or "",
                )
        if series:
            for season in sorted(title.get("seasons", []), key=lambda s: s["seasonNumber"]):
                add(
                    bucket,
                    "season",
                    {"id": f"{parent}:{season['seasonNumber']}"},
                    reason,
                    series_id=parent,
                    number=season["seasonNumber"],
                    monitored=bool(season.get("monitored")),
                )
            for episode in episodes[parent]:
                location = file_results.get(
                    episode.get("episodeFileId"), ("skipped", "no_file", None)
                )
                ep_bucket, ep_reason = title_issues.get(parent, location[:2])
                add(
                    ep_bucket,
                    "episode",
                    episode,
                    ep_reason,
                    series_id=parent,
                    season=episode.get("seasonNumber"),
                    number=episode.get("episodeNumber"),
                    absolute_number=episode.get("absoluteEpisodeNumber"),
                    monitored=bool(episode.get("monitored")),
                    file_id=episode.get("episodeFileId"),
                    local_path=location[2],
                )
    by_parent = {
        r["id"]: (bucket, r)
        for bucket, entries in records.items()
        for r in entries
        if r["kind"] == kind
    }
    usenet_ready = bool(getattr(setup.settings, "usenet_clients", []))
    for kind, entries in {**inventory, "queue": queue}.items():
        for row in entries:
            if kind == "downloadclient" and str(row.get("protocol", "")).lower() == "usenet":
                # A Usenet client is connected by hand (its login is never read from the Source):
                # nothing is lost, and the Owner is told whether one is ready (#290).
                add(
                    "imported" if usenet_ready else "skipped",
                    kind,
                    row,
                    "usenet_client" if usenet_ready else "connect_usenet_client",
                )
            else:
                add("imported", kind, row, "read")
    return {
        "source": status,
        "roots": summary,
        "counts": {k: len(v) for k, v in records.items()},
        "records": records,
        "profiles": translated,
        "metadata_profiles": [
            {"id": p["id"], "name": p.get("name") or "", "types": metadata_types(p)}
            for p in (rows(source, "metadataprofile") if music else [])
        ],
        "adoption": adoption(queue, parent_key, found, by_parent),
    }
