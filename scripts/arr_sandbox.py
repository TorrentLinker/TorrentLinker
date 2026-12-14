"""Throwaway real Sonarr, Radarr, Lidarr, Readarr, Whisparr, Prowlarr and Transmission containers
on an internal Docker network, seeded offline, for the opt-in live tests (#275).

    base=/storage/claude/torrentlinker/tmp/backlog-20261212/arr-live
    docker network create --internal tl-backlog-net      # once; no Internet, no published ports
    python scripts/arr_sandbox.py up $base sonarr radarr lidarr transmission
    python scripts/arr_sandbox.py seed $base [app ...]   # stops, writes SQLite rows, restarts
    python scripts/arr_sandbox.py env $base              # the TL_ARR_* variables, one per line
    python scripts/arr_sandbox.py down $base             # removes the tlbl-* containers, keeps data

The old apps cannot fetch metadata offline, so `seed` writes the rows a real add would write
straight into each app's SQLite database (see SEEDS). Containers are named tlbl-<app>, carry the
label tl.throwaway=backlog-20261212 and have no published port: the host reaches each one by its
IP on the network. Nothing here touches any other container, network or volume.
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import subprocess
import sys
import time
import urllib.error
import urllib.request
from contextlib import closing
from pathlib import Path

NETWORK = "tl-backlog-net"
LABEL = "tl.throwaway=backlog-20261212"
DISKS = ("extdrivemovies", "extdrive")
# app -> (image, container port, API base, config sub-folder)
APPS = {
    "radarr": ("lscr.io/linuxserver/radarr:latest", 7878, "/api/v3"),
    "sonarr": ("lscr.io/linuxserver/sonarr:latest", 8989, "/api/v3"),
    "radarr4": ("lscr.io/linuxserver/radarr:4.7.5", 7878, "/api/v3"),  # an unsupported major
    "lidarr": ("lscr.io/linuxserver/lidarr:latest", 8686, "/api/v1"),
    "readarr": ("lscr.io/linuxserver/readarr:0.4.18-develop", 8787, "/api/v1"),
    "whisparr": ("ghcr.io/hotio/whisparr:latest", 6969, "/api/v3"),
    "prowlarr": ("lscr.io/linuxserver/prowlarr:latest", 9696, "/api/v1"),
    "jellyseerr": ("fallenbagel/jellyseerr:latest", 5055, "/api/v1"),
    "ombi": ("lscr.io/linuxserver/ombi:latest", 3579, "/api/v1"),
    "mylar": ("lscr.io/linuxserver/mylar3:latest", 8090, ""),
    "kapowarr": ("mrcas/kapowarr:latest", 5656, ""),
    "transmission": ("lscr.io/linuxserver/transmission:4.1.3", 9091, ""),
}


PROBES = {
    "transmission": "/transmission/web/",
    "jellyseerr": "/api/v1/status",
    "ombi": "/api/v1/Status",
    "mylar": "/",
    "kapowarr": "/api/system/about?api_key={key}",
}  # where each app first answers


def run(*args: str, check: bool = True) -> str:
    done = subprocess.run(args, capture_output=True, text=True, check=False)
    if check and done.returncode:
        raise SystemExit(f"{' '.join(args)}\n{done.stdout}{done.stderr}")
    return done.stdout.strip()


def uid() -> list[str]:
    return ["-e", f"PUID={os.getuid()}", "-e", f"PGID={os.getgid()}"]


def ip(app: str) -> str:
    fmt = "{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}"
    return run("docker", "inspect", "-f", fmt, f"tlbl-{app}")


def up(base: Path, apps: list[str]) -> None:
    for disk in DISKS:
        (base / disk).mkdir(parents=True, exist_ok=True)
    for app in apps:
        image, _, _ = APPS[app]
        config = base / "config" / app
        config.mkdir(parents=True, exist_ok=True)
        mounts = []
        if app == "transmission":
            mounts = [f"{base / d}:/client/{d}" for d in DISKS]
            mounts.append(f"{config}:/config")
        else:
            inside = {"jellyseerr": "/app/config", "kapowarr": "/app/db"}.get(app, "/config")
            mounts = [f"{config}:{inside}", *(f"{base / d}:/data/{d}" for d in DISKS)]
            if app == "whisparr":
                mounts[0] = f"{config}:/config"
        if run("docker", "ps", "-aq", "-f", f"name=^tlbl-{app}$"):
            run("docker", "start", f"tlbl-{app}", check=False)
            continue
        cmd = ["docker", "run", "-d", "--name", f"tlbl-{app}", "--label", LABEL]
        cmd += ["--network", NETWORK, *uid()]
        if app == "jellyseerr":  # no PUID: run as the caller, so the config files are theirs
            cmd = [c for c in cmd if not c.startswith(("PUID", "PGID")) and c != "-e"]
            cmd += ["--user", f"{os.getuid()}:{os.getgid()}"]
        for m in mounts:
            cmd += ["-v", m]
        run(*cmd, image)
    wait(base, apps)


def api_key(base: Path, app: str) -> str:
    if app in ("transmission",):
        return ""
    if app == "mylar":
        return "m" * 32
    if app == "kapowarr":
        file = base / "config" / app / "Kapowarr.db"
        if not file.stat().st_size if file.exists() else True:
            return ""
        try:
            conn = sqlite3.connect(f"file:{file}?mode=ro", uri=True)
            found = conn.execute("SELECT value FROM config WHERE key='api_key'").fetchone()
            conn.close()
        except sqlite3.Error:
            return ""
        return str(found[0]) if found else ""
    if app == "ombi":
        conn = sqlite3.connect(base / "config" / app / "OmbiSettings.db")
        row = conn.execute("SELECT Content FROM GlobalSettings WHERE SettingsName='OmbiSettings'")
        content = row.fetchone()
        conn.close()
        return str(json.loads(content[0])["ApiKey"]) if content else ""
    if app == "jellyseerr":
        file = base / "config" / app / "settings.json"
        return json.loads(file.read_text())["main"]["apiKey"] if file.exists() else ""
    file = base / "config" / app / "config.xml"
    found = re.search(r"<ApiKey>(.*?)</ApiKey>", file.read_text()) if file.exists() else None
    return found.group(1) if found else ""


def wait(base: Path, apps: list[str], seconds: int = 240) -> None:
    end = time.monotonic() + seconds
    for app in apps:
        _, port, prefix = APPS[app]
        while True:
            try:
                key = api_key(base, app)
                path = PROBES.get(app, f"{prefix}/system/status").replace("{key}", key)
                req = urllib.request.Request(
                    f"http://{ip(app)}:{port}{path}", headers={"X-Api-Key": key}
                )
                urllib.request.urlopen(req, timeout=30)
                break
            except urllib.error.HTTPError as error:
                if error.code < 500:
                    break
            except (OSError, ValueError, KeyError):
                pass
            if time.monotonic() > end:
                raise SystemExit(f"{app} did not answer within {seconds} s")
            time.sleep(2)


def env(base: Path) -> dict[str, str]:
    out = {"TL_ARR_DATA": str(base)}
    for app in APPS:
        if run("docker", "ps", "-q", "-f", f"name=^tlbl-{app}$"):
            out[f"TL_ARR_{app.upper()}"] = f"http://{ip(app)}:{APPS[app][1]}"
            if key := api_key(base, app):
                out[f"TL_ARR_{app.upper()}_KEY"] = key
    if "TL_ARR_TRANSMISSION" in out:
        out["TL_ARR_TRANSMISSION_HOST"] = ip("transmission")
    return out


def reset(base: Path, apps: list[str]) -> None:
    """Forget what `seed` wrote. Named apps: their containers and config only (their files stay).
    No app: every app, the files on the disks, and the torrents."""
    import shutil

    for app in apps or [a for a in APPS if a != "transmission"]:
        run(
            "docker",
            "exec",
            f"tlbl-{app}",
            "sh",
            "-c",
            "rm -rf /app/config/* /config/* /app/db/*",
            check=False,
        )
        run("docker", "rm", "-f", f"tlbl-{app}", check=False)
        shutil.rmtree(base / "config" / app, ignore_errors=True)
    if apps:  # named apps only: their library folders are emptied; downloads and torrents stay
        for app, disk, library, *_ in TOPOLOGY + MUSIC:
            if app in apps:
                for child in (base / disk / library).glob("*"):
                    shutil.rmtree(child, ignore_errors=True)
        if "radarr" in apps:
            shutil.rmtree(base / "extdrive" / "Orphans", ignore_errors=True)
        return
    if run("docker", "ps", "-q", "-f", "name=^tlbl-transmission$"):
        sys.path[:0] = [str(Path(__file__).resolve().parents[1] / "src")]
        from torrentlinker.transmission import TransmissionApi

        api = TransmissionApi(f"http://{ip('transmission')}:9091")
        for torrent in api.torrents(with_files=False):
            if "tl-arr-live" in torrent.tags:
                api.remove(torrent.hash)
    for disk in DISKS:
        for sub in (base / disk).iterdir() if (base / disk).exists() else []:
            shutil.rmtree(sub, ignore_errors=True)


def down() -> None:
    for name in run("docker", "ps", "-aq", "--filter", f"label={LABEL}").split():
        run("docker", "rm", "-f", name)


# The #236 topology: (app, disk, library folder, category folder, hardlinked, title, TMDb or
# TVDB id). Two disks, five libraries, three of them fed from one category folder.
TOPOLOGY = [
    ("radarr", "extdrivemovies", "Movies", "radarr", True, "The Matrix", 603),
    ("radarr", "extdrive", "Kids animes", "radarr-kids", False, "Inception", 27205),
    # Imported by move: the torrent's file is the library file (a Docker alias of it).
    ("radarr", "extdrivemovies", "Documentaries", None, False, "Pulp Fiction", 680),
    ("sonarr", "extdrive", "Kids TV Show", "tv-sonarr", True, "Breaking Bad", 81189),
    ("sonarr", "extdrive", "Manga animes", "tv-sonarr", False, "Better Call Saul", 273181),
    ("sonarr", "extdrive", "TV Shows", "tv-sonarr", True, "The Wire", 79126),
]
FILE_SIZE = 32
# The app's own storage form of a quality: the id of Bluray-1080p, and the revision.
QUALITY = json.dumps({"quality": 7, "revision": {"version": 1, "real": 0, "isRepack": False}})
ENGLISH = json.dumps([1])
NOW = "2026-12-01 10:00:00"


def database(base: Path, app: str) -> sqlite3.Connection:
    name = "whisparr2" if app == "whisparr" else app
    return sqlite3.connect(base / "config" / app / f"{name}.db")


def insert(conn: sqlite3.Connection, table: str, **values: object) -> int:
    """One row, the way the app writes it: every NOT NULL column the caller left out gets the
    empty value of its type, JSON columns an empty list."""
    columns = conn.execute(f"PRAGMA table_info('{table}')").fetchall()
    values = {k: v for k, v in values.items() if k in {c[1] for c in columns}}
    for _, name, kind, required, default, _ in columns:
        if name in values or not required or default is not None:
            continue
        if name.lower() == "id":
            continue
        json_like = name in ("Images", "Languages", "Tags", "Aliases", "Genres", "Links")
        values[name] = "[]" if json_like else 0 if "INT" in kind.upper() else ""
    cols = ",".join(f'"{c}"' for c in values)
    marks = ",".join("?" for _ in values)
    cursor = conn.execute(f'INSERT INTO "{table}" ({cols}) VALUES ({marks})', list(values.values()))
    return int(cursor.lastrowid or 0)


class Live:
    """One real container's HTTP API, written to like its own web page: only the sandbox does."""

    def __init__(self, base: Path, app: str) -> None:
        self.app, _port, prefix = app, APPS[app][1], APPS[app][2]
        self.url = f"http://{ip(app)}:{_port}{prefix}"
        self.key = api_key(base, app)

    def call(self, method: str, resource: str, body: object = None) -> object:
        data = json.dumps(body).encode() if body is not None else None
        request = urllib.request.Request(
            f"{self.url}/{resource}",
            data=data,
            method=method,
            headers={"X-Api-Key": self.key, "Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(request, timeout=60) as reply:
                raw = reply.read()
        except urllib.error.HTTPError as error:
            raise SystemExit(
                f"{self.app} {method} {resource}: {error.code} {error.read()[:300]!r}"
            ) from None
        return json.loads(raw) if raw else None


def folder(number: int, title: str) -> str:
    return f"{title} ({number})"


def file_name(app: str, title: str) -> str:
    return f"{title} (2020).mkv" if app == "radarr" else f"{title} - S01E01.mkv"


def lay_files(base: Path, apps: list[str]) -> dict[int, tuple[Path, str, str]]:
    """The files of the topology on the host's disks: a download in its category folder, and the
    library file a hardlink of it or a copy. Returns each title's number -> (torrent folder, disk,
    save sub-path)."""
    torrents = {}
    for number, (app, disk, library, category, linked, title, _) in enumerate(TOPOLOGY + MUSIC, 1):
        if app not in apps:
            continue
        root = base / disk
        if app == "lidarr":
            album = ALBUMS[title][0]
            name, season = "01 - Track.flac", ""
            where, own = f"{title}/{album}", f"{title} - {album}"
        else:
            name, season = file_name(app, title), "" if app == "radarr" else "Season 01"
            where = own = folder(number, title)
        library_file = root / library / where / season / name
        if category is None or app == "lidarr":
            library_file.parent.mkdir(parents=True, exist_ok=True)
        if category is None:  # moved: the library file is the torrent's
            library_file.write_bytes(bytes([number]) * FILE_SIZE)
            torrents[number] = (library_file.parent, disk, library)  # saved in the library
            continue
        download = root / "complete" / category / own / name
        download.parent.mkdir(parents=True, exist_ok=True)
        download.write_bytes(bytes([number]) * FILE_SIZE)
        if app in ("radarr", "sonarr"):  # the app itself imports it into the library
            torrents[number] = (download.parent, disk, f"complete/{category}")
            continue
        library_file.unlink(missing_ok=True)
        if linked:
            library_file.hardlink_to(download)
        else:
            library_file.write_bytes(download.read_bytes())
        torrents[number] = (download.parent, disk, f"complete/{category}")
    return torrents


def add_torrents(folders: dict[int, tuple[Path, str, str]]) -> dict[int, str]:
    """Transmission seeds each download folder, which it sees under /client/<disk>."""
    sys.path[:0] = [
        str(Path(__file__).resolve().parents[1] / "src"),
        str(Path(__file__).resolve().parents[1]),
    ]
    from tests.torrents import make_torrent
    from torrentlinker.qbit import AlreadyInClient
    from torrentlinker.torrent_meta import read_torrent
    from torrentlinker.transmission import TransmissionApi

    api = TransmissionApi(f"http://{ip('transmission')}:9091")
    api.turn_off_partial_names()
    hashes = {}
    apps = {n: row[0] for n, row in enumerate(TOPOLOGY + MUSIC, 1)}
    for number, (where, disk, category) in folders.items():  # category: the save sub-path
        save = f"/client/{disk}/{category}"
        data = make_torrent(where)
        try:  # the label is the app's download-client category: it tracks the torrent
            hashes[number] = api.download(data, save, ["tl-arr-live", f"{apps[number]}-live"])
        except AlreadyInClient:  # a re-seed of one app
            hashes[number] = read_torrent(data).infohash
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline:
        done = {t.hash: t for t in api.torrents(with_files=False)}
        if all(h in done and done[h].progress == 1 for h in hashes.values()):
            return hashes
        time.sleep(2)
    raise SystemExit("Transmission did not finish checking the torrents")


def pending_torrent(app: str, name: str) -> str:
    """A torrent that has not downloaded anything and has no peer (the network is closed): the
    app keeps it in its queue. Returns its hash, upper-cased as the apps store it."""
    import tempfile

    sys.path[:0] = [
        str(Path(__file__).resolve().parents[1] / "src"),
        str(Path(__file__).resolve().parents[1]),
    ]
    from tests.torrents import make_torrent
    from torrentlinker.qbit import AlreadyInClient
    from torrentlinker.torrent_meta import read_torrent
    from torrentlinker.transmission import TransmissionApi

    api = TransmissionApi(f"http://{ip('transmission')}:9091")
    with tempfile.TemporaryDirectory() as scratch:
        content = Path(scratch) / name
        content.mkdir()
        (content / f"{name}.mkv").write_bytes(b"queued" * 1000)
        data = make_torrent(content)
    try:
        return api.download(
            data, f"/client/extdrivemovies/pending-{app}", ["tl-arr-live", f"{app}-live"]
        ).upper()
    except AlreadyInClient:
        return str(read_torrent(data).infohash).upper()


def seed_radarr(base: Path, hashes: dict[int, str]) -> None:
    live = Live(base, "radarr")
    for rootfolder in sorted({f"/data/{d}/{lib}" for a, d, lib, *_ in TOPOLOGY if a == "radarr"}):
        (base / rootfolder.removeprefix("/data/")).mkdir(parents=True, exist_ok=True)
        live.call("POST", "rootfolder", {"path": rootfolder})
    (base / "extdrive" / "Orphans").mkdir(parents=True, exist_ok=True)
    common_settings(live, "radarr")
    exclusion = {"tmdbId": 872585, "movieTitle": "Oppenheimer", "movieYear": 2023}
    live.call("POST", "exclusions", exclusion)
    live.call("POST", "rootfolder", {"path": "/data/extdrive/Orphans"})
    naming = live.call("GET", "config/naming")
    live.call("PUT", f"config/naming/{naming['id']}", {**naming, "renameMovies": True})  # type: ignore[index]
    run("docker", "stop", "tlbl-radarr")
    conn = database(base, "radarr")
    for number, (app, disk, library, _cat, _linked, title, tmdb) in enumerate(TOPOLOGY, 1):
        if app != "radarr":
            continue
        meta = insert(
            conn,
            "MovieMetadata",
            TmdbId=tmdb,
            Title=title,
            CleanTitle=title.lower(),
            SortTitle=title.lower(),
            OriginalLanguage=1,
            Status=3,
            Runtime=120,
            Year=2020,
            Images="[]",
            Recommendations="[]",
            ImdbId=f"tt{tmdb:07d}",
        )
        remote = f"/data/{disk}/{library}/{folder(number, title)}"
        movie = insert(
            conn,
            "Movies",
            Path=remote,
            Monitored=1,
            QualityProfileId=1,
            Added=NOW,
            Tags="[]",
            MovieFileId=0,
            MinimumAvailability=4,
            MovieMetadataId=meta,
        )
        if _cat is not None:  # the real app imports these (below); a move stays seeded by hand
            continue
        name = file_name("radarr", title)
        mfile = insert(
            conn,
            "MovieFiles",
            MovieId=movie,
            Quality=QUALITY,
            Size=FILE_SIZE,
            DateAdded=NOW,
            RelativePath=name,
            Languages=ENGLISH,
            IndexerFlags=0,
        )
        conn.execute("UPDATE Movies SET MovieFileId=? WHERE Id=?", (mfile, movie))
        insert(
            conn,
            "History",
            SourceTitle=title,
            Date=NOW,
            Quality=QUALITY,
            EventType=3,
            Data=json.dumps({"importedPath": f"{remote}/{name}"}),
            DownloadId=hashes[number].upper(),
            MovieId=movie,
            Languages=ENGLISH,
        )
    # A monitored film still wanted (no file), one the Owner stopped watching, one without TMDb
    # identity is impossible in Radarr; and one whose torrent is still in the queue.
    for tmdb, title, monitored in ((438631, "Dune", 1), (693134, "Dune Part Two", 0)):
        meta = insert(
            conn,
            "MovieMetadata",
            TmdbId=tmdb,
            Title=title,
            CleanTitle=title.lower(),
            SortTitle=title.lower(),
            OriginalLanguage=1,
            Status=3,
            Runtime=150,
            Year=2021,
            Images="[]",
            Recommendations="[]",
        )
        insert(
            conn,
            "Movies",
            Path=f"/data/extdrivemovies/Movies/{title} (2021)",
            Monitored=monitored,
            QualityProfileId=1,
            Added=NOW,
            Tags="[]",
            MovieFileId=0,
            MinimumAvailability=4,
            MovieMetadataId=meta,
        )
    # A film whose root folder nothing proves: it has a file but no import history (US 8).
    orphan = insert(
        conn,
        "MovieMetadata",
        TmdbId=949,
        Title="Heat",
        CleanTitle="heat",
        SortTitle="heat",
        OriginalLanguage=1,
        Status=3,
        Runtime=170,
        Year=1995,
        Images="[]",
        Recommendations="[]",
    )
    heat = insert(
        conn,
        "Movies",
        Path="/data/extdrive/Orphans/Heat (1995)",
        Monitored=1,
        QualityProfileId=1,
        Added=NOW,
        Tags="[]",
        MovieFileId=0,
        MinimumAvailability=4,
        MovieMetadataId=orphan,
    )
    lonely = base / "extdrive" / "Orphans" / "Heat (1995)"
    lonely.mkdir(parents=True, exist_ok=True)
    (lonely / "Heat.mkv").write_bytes(b"h" * FILE_SIZE)
    heat_file = insert(
        conn,
        "MovieFiles",
        MovieId=heat,
        Quality=QUALITY,
        Size=FILE_SIZE,
        DateAdded=NOW,
        RelativePath="Heat.mkv",
        Languages=ENGLISH,
        IndexerFlags=0,
    )
    conn.execute("UPDATE Movies SET MovieFileId=? WHERE Id=?", (heat_file, heat))
    # A download still in the queue: Dune, grabbed, 0 % done.
    queued = pending_torrent("radarr", "Dune.2021.1080p.BluRay")
    dune = conn.execute(
        "SELECT m.Id FROM Movies m JOIN MovieMetadata d ON d.Id=m.MovieMetadataId "
        "WHERE d.TmdbId=438631"
    ).fetchone()[0]
    insert(
        conn,
        "History",
        SourceTitle="Dune.2021.1080p.BluRay",
        Date=NOW,
        Quality=QUALITY,
        EventType=1,
        DownloadId=queued,
        MovieId=dune,
        Languages=ENGLISH,
        Data=json.dumps(
            {"downloadClient": "Fixture Transmission", "protocol": "1", "indexer": "Fixture"}
        ),
    )
    conn.commit()
    conn.close()
    run("docker", "start", "tlbl-radarr")
    wait(base, ["radarr"])
    real_import(base, "radarr", hashes)


def real_import(base: Path, app: str, hashes: dict[int, str]) -> None:
    """The app's own import of each download (a ManualImport command, which needs no Internet):
    it hardlinks or copies the file into the library by its `copyUsingHardlinks` setting and
    writes the history event with the torrent's hash, exactly as for a finished download."""
    live = Live(base, app)
    refresh = live.call("POST", "command", {"name": "RefreshMonitoredDownloads"})
    for _ in range(60):  # the app must have seen the torrents before an import names its hash
        if live.call("GET", f"command/{refresh['id']}")["status"] == "completed":  # type: ignore[index]
            break
        time.sleep(1)
    quality = {"quality": {"id": 7, "name": "Bluray-1080p"}, "revision": {"version": 1}}
    for number, (kind, disk, _library, category, linked, title, _) in enumerate(TOPOLOGY, 1):
        if kind != app or category is None:
            continue
        config = live.call("GET", "config/mediamanagement")
        live.call(
            "PUT",
            f"config/mediamanagement/{config['id']}",  # type: ignore[index]
            {**config, "copyUsingHardlinks": linked},
        )
        name = file_name(app, title)
        path = f"/data/{disk}/complete/{category}/{folder(number, title)}/{name}"
        item = {
            "path": path,
            "quality": quality,
            "languages": [{"id": 1, "name": "English"}],
            "downloadId": hashes[number].upper(),
        }
        if app == "radarr":
            movies = live.call("GET", "movie")
            item["movieId"] = next(m["id"] for m in movies if m["title"] == title)  # type: ignore[union-attr]
        else:
            series = next(s for s in live.call("GET", "series") if s["title"] == title)  # type: ignore[union-attr]
            episode = next(e for e in live.call("GET", f"episode?seriesId={series['id']}"))  # type: ignore[union-attr]
            item.update(seriesId=series["id"], episodeIds=[episode["id"]])
        sent = live.call(
            "POST", "command", {"name": "ManualImport", "importMode": "copy", "files": [item]}
        )
        for _ in range(60):
            status = live.call("GET", f"command/{sent['id']}")  # type: ignore[index]
            if status["status"] in ("completed", "failed"):  # type: ignore[index]
                break
            time.sleep(1)
        if status["status"] != "completed":  # type: ignore[index]
            raise SystemExit(f"{app} could not import {title}: {status}")
    config = live.call("GET", "config/mediamanagement")
    live.call(
        "PUT",
        f"config/mediamanagement/{config['id']}",  # type: ignore[index]
        {**config, "copyUsingHardlinks": True},
    )


def common_settings(live: Live, app: str) -> None:
    """What a real instance holds beside titles: a Transmission client, naming, hardlinks."""
    host = ip("transmission")
    schema = next(
        e
        for e in live.call("GET", "downloadclient/schema")
        if e["implementation"] == "Transmission"
    )  # type: ignore[union-attr]
    fields = {f["name"]: f for f in schema["fields"]}
    fields["host"]["value"] = host
    category = {"radarr": "movieCategory", "sonarr": "tvCategory", "lidarr": "musicCategory"}
    if app in category:
        fields[category[app]]["value"] = f"{app}-live"
    live.call(
        "POST",
        "downloadclient?forceSave=true",
        {**schema, "name": "Fixture Transmission", "enable": True},
    )
    live.call(
        "POST", "remotepathmapping", {"host": host, "remotePath": "/client/", "localPath": "/data/"}
    )
    if app != "lidarr":
        config = live.call("GET", "config/mediamanagement")
        live.call(
            "PUT",
            f"config/mediamanagement/{config['id']}",  # type: ignore[index]
            {**config, "copyUsingHardlinks": True},
        )
    live.call("POST", "tag", {"label": "kids"})


def series_row(
    conn: sqlite3.Connection,
    app: str,
    path: str,
    title: str,
    tvdb: int,
    tmdb: int,
    kind: int = 0,
    monitored: int = 1,
) -> int:
    values = dict(
        TvdbId=tvdb,
        Title=title,
        TitleSlug=title.lower().replace(" ", "-"),
        CleanTitle=title.lower().replace(" ", ""),
        Status=0,
        Path=path,
        Monitored=monitored,
        Runtime=45,
        SeriesType=kind,
        Seasons=json.dumps([{"seasonNumber": 1, "monitored": True}]),
        Images="[]",
        Added=NOW,
        QualityProfileId=1,
        SeasonFolder=1,
        UseSceneNumbering=0,
        OriginalLanguage=1,
        MonitorNewItems=0,
        Year=2020,
        Tags="[]",
    )
    if app == "sonarr":
        values.update(TmdbId=tmdb, TvRageId=0, TvMazeId=0, MalIds="[]", AniListIds="[]")
    return insert(conn, "Series", **values)


def seed_sonarr(base: Path, hashes: dict[int, str], app: str = "sonarr") -> None:
    live = Live(base, app)
    for rootfolder in sorted({f"/data/{d}/{lib}" for a, d, lib, *_ in TOPOLOGY if a == "sonarr"}):
        (base / rootfolder.removeprefix("/data/")).mkdir(parents=True, exist_ok=True)
        live.call("POST", "rootfolder", {"path": rootfolder})
    common_settings(live, app)
    naming = live.call("GET", "config/naming")
    live.call("PUT", f"config/naming/{naming['id']}", {**naming, "renameEpisodes": True})  # type: ignore[index]
    live.call("POST", "importlistexclusion", {"tvdbId": 121361, "title": "Game of Thrones"})
    run("docker", "stop", f"tlbl-{app}")
    conn = database(base, app)
    for number, (kind, disk, library, _cat, _linked, title, tvdb) in enumerate(TOPOLOGY, 1):
        if kind != "sonarr":
            continue
        remote = f"/data/{disk}/{library}/{folder(number, title)}"
        series = series_row(conn, app, remote, title, tvdb, tvdb + 1000)
        name = file_name("sonarr", title)
        episode = insert(
            conn,
            "Episodes",
            SeriesId=series,
            SeasonNumber=1,
            EpisodeNumber=1,
            Title="Pilot",
            Monitored=1,
            Runtime=45,
            UnverifiedSceneNumbering=0,
            AirDateUtc=NOW,
            AirDate="2020-01-01",
        )
        assert name and episode  # the app imports the file (below)
    # The library file sits in Season 01/ beside the title's folder, as Sonarr names it.
    wanted = series_row(conn, app, "/data/extdrive/TV Shows/Severance", "Severance", 371980, 95396)
    for number in (1, 2):
        insert(
            conn,
            "Episodes",
            SeriesId=wanted,
            SeasonNumber=1,
            EpisodeNumber=number,
            Title=f"Episode {number}",
            Monitored=1,
            Runtime=45,
            UnverifiedSceneNumbering=0,
        )
    series_row(
        conn, app, "/data/extdrive/TV Shows/Daily Show", "The Daily Show", 71256, 2224, kind=1
    )
    series_row(conn, app, "/data/extdrive/TV Shows/Obscure", "Obscure Show", 999001, 0)
    series_row(
        conn, app, "/data/extdrive/TV Shows/Game of Thrones", "Game of Thrones", 121361, 1399
    )
    conn.commit()
    conn.close()
    run("docker", "start", f"tlbl-{app}")
    wait(base, [app])
    real_import(base, app, hashes)


# Music: (app, disk, library, category, linked, artist, MusicBrainz artist id); the album of each
# artist is in ALBUMS. Numbered after TOPOLOGY, so a hash is `hashes[number]`.
MUSIC = [
    (
        "lidarr",
        "extdrive",
        "Music",
        "lidarr",
        True,
        "Daft Punk",
        "056e4f3e-d505-4dad-8ec1-d04f521cbb56",
    ),
    (
        "lidarr",
        "extdrive",
        "Music",
        "lidarr",
        False,
        "Radiohead",
        "a74b1b7f-71a5-4011-9441-d0b5e4122711",
    ),
]
ALBUMS = {
    "Daft Punk": ("Discovery", "48117b82-9e0a-37f9-9d89-5c0e7a1a1c1b"),
    "Radiohead": ("OK Computer", "b4ddfbc6-3d1f-35a3-8f00-bd5e6b08ac3e"),
}
FLAC = json.dumps({"quality": 6, "revision": {"version": 1, "real": 0, "isRepack": False}})
# Books: (author, title, ISBN-13, ForeignBookId); the first has no file yet, the second has one.
BOOKS = [
    ("Frank Herbert", "Dune", "9780441013593", "234225"),
    ("Ursula K. Le Guin", "A Wizard of Earthsea", "9780547773742", "13642"),
]
SCENES = [  # (studio, scene, StashDB id)
    ("Studio One", "Scene A", "7c1f0a3e-1c2d-4e5f-8a9b-0c1d2e3f4a5b"),
    ("Studio Two", "Scene B", "3b2a1c0d-9e8f-4a7b-b6c5-d4e3f2a1b0c9"),
]


def seed_lidarr(base: Path, hashes: dict[int, str]) -> None:
    live = Live(base, "lidarr")
    live.call(
        "POST",
        "rootfolder",
        {
            "path": "/data/extdrive/Music",
            "name": "Music",
            "defaultQualityProfileId": 1,
            "defaultMetadataProfileId": 1,
            "defaultMonitorOption": "all",
            "defaultNewItemMonitorOption": "all",
        },
    )
    common_settings(live, "lidarr")
    live.call(
        "POST",
        "importlistexclusion",
        {"foreignId": "5b11f4ce-a62d-471e-81fc-a69a8278c7da", "artistName": "Nirvana"},
    )
    run("docker", "stop", "tlbl-lidarr")
    conn = database(base, "lidarr")
    conn.execute("DELETE FROM TrackFiles")  # the root folder's scan listed the files unmatched
    for number, (_, disk, library, _cat, _linked, artist, mbid) in enumerate(TOPOLOGY + MUSIC, 1):
        if number <= len(TOPOLOGY):
            continue
        album, group = ALBUMS[artist]
        remote = f"/data/{disk}/{library}/{artist}"
        path = f"{remote}/{album}/01 - Track.flac"
        meta = insert(
            conn,
            "ArtistMetadata",
            ForeignArtistId=mbid,
            Name=artist,
            Status=0,
            Images="[]",
            Aliases="[]",
            OldForeignArtistIds="[]",
        )
        insert(
            conn,
            "Artists",
            CleanName=artist.lower().replace(" ", ""),
            Path=remote,
            Monitored=1,
            QualityProfileId=1,
            MetadataProfileId=1,
            ArtistMetadataId=meta,
            MonitorNewItems=0,
            Tags="[]",
            Added=NOW,
        )
        artist_id = conn.execute("SELECT MAX(Id) FROM Artists").fetchone()[0]
        album_id = insert(
            conn,
            "Albums",
            ForeignAlbumId=group,
            Title=album,
            CleanTitle=album.lower().replace(" ", ""),
            Images="[]",
            Monitored=1,
            ReleaseDate="2001-03-12",
            AlbumType="Album",
            ArtistMetadataId=meta,
            AnyReleaseOk=1,
            OldForeignAlbumIds="[]",
            Added=NOW,
        )
        release_id = insert(
            conn,
            "AlbumReleases",
            ForeignReleaseId=group[::-1],
            AlbumId=album_id,
            Title=album,
            Status="Official",
            Duration=0,
            Monitored=1,
            OldForeignReleaseIds="[]",
        )
        file_id = insert(
            conn,
            "TrackFiles",
            AlbumId=album_id,
            Quality=FLAC,
            Size=FILE_SIZE,
            DateAdded=NOW,
            Modified=NOW,
            Path=path,
            IndexerFlags=0,
        )
        insert(
            conn,
            "Tracks",
            ForeignTrackId=group,
            Title="Track",
            Explicit=0,
            TrackFileId=file_id,
            Duration=1000,
            MediumNumber=1,
            AbsoluteTrackNumber=1,
            TrackNumber="1",
            ForeignRecordingId=group[::-1],
            AlbumReleaseId=release_id,
            ArtistMetadataId=meta,
            OldForeignRecordingIds="[]",
            OldForeignTrackIds="[]",
        )
        insert(
            conn,
            "History",
            ArtistId=artist_id,
            AlbumId=album_id,
            TrackId=0,
            SourceTitle=album,
            Date=NOW,
            Quality=FLAC,
            EventType=8,
            DownloadId=hashes[number].upper(),
            Data=json.dumps({"importedPath": path}),
        )
    # An album wanted: monitored, no file yet.
    meta = insert(
        conn,
        "ArtistMetadata",
        ForeignArtistId="f59c5520-5f46-4d2c-b2c4-822eabf53419",
        Name="Linkin Park",
        Status=0,
        Images="[]",
        Aliases="[]",
        OldForeignArtistIds="[]",
    )
    insert(
        conn,
        "Artists",
        CleanName="linkinpark",
        Path="/data/extdrive/Music/Linkin Park",
        Monitored=1,
        QualityProfileId=1,
        MetadataProfileId=1,
        ArtistMetadataId=meta,
        MonitorNewItems=0,
        Tags="[]",
        Added=NOW,
    )
    conn.commit()
    conn.close()
    run("docker", "start", "tlbl-lidarr")


def seed_readarr(base: Path) -> None:
    live = Live(base, "readarr")
    (base / "extdrive" / "Books").mkdir(parents=True, exist_ok=True)
    live.call(
        "POST",
        "rootfolder",
        {
            "path": "/data/extdrive/Books",
            "name": "Books",
            "defaultQualityProfileId": 1,
            "defaultMetadataProfileId": 1,
            "defaultMonitorOption": "all",
            "defaultNewItemMonitorOption": "all",
        },
    )
    run("docker", "stop", "tlbl-readarr")
    conn = database(base, "readarr")
    for number, (author, title, isbn, foreign) in enumerate(BOOKS, 1):
        meta = insert(
            conn,
            "AuthorMetadata",
            ForeignAuthorId=str(1000 + number),
            TitleSlug=author.lower().replace(" ", "-"),
            Name=author,
            Status=0,
            Images="[]",
            Aliases="[]",
            SortName=author.lower(),
            NameLastFirst=author,
            SortNameLastFirst=author.lower(),
        )
        insert(
            conn,
            "Authors",
            CleanName=author.lower().replace(" ", ""),
            Path=f"/data/extdrive/Books/{author}",
            Monitored=1,
            QualityProfileId=1,
            MetadataProfileId=1,
            AuthorMetadataId=meta,
            MonitorNewItems=0,
            Tags="[]",
            Added=NOW,
        )
        book = insert(
            conn,
            "Books",
            AuthorMetadataId=meta,
            ForeignBookId=foreign,
            TitleSlug=title.lower().replace(" ", "-"),
            Title=title,
            CleanTitle=title.lower().replace(" ", ""),
            Monitored=1,
            AnyEditionOk=1,
            RelatedBooks="[]",
            Added=NOW,
            ReleaseDate="1965-08-01",
        )
        edition = insert(
            conn,
            "Editions",
            BookId=book,
            ForeignEditionId=foreign + "e",
            Isbn13=isbn,
            Title=title,
            TitleSlug=title.lower().replace(" ", "-") + "-e",
            Monitored=1,
            ManualAdd=0,
            Images="[]",
            IsEbook=1,
        )
        if number == 2:
            file = base / "extdrive" / "Books" / author / title / f"{title}.epub"
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_bytes(b"epub" * 8)
            insert(
                conn,
                "BookFiles",
                EditionId=edition,
                CalibreId=0,
                Quality=QUALITY,
                Size=32,
                Path=f"/data/extdrive/Books/{author}/{title}/{title}.epub",
                Part=0,
                DateAdded=NOW,
                IndexerFlags=0,
            )
    conn.commit()
    conn.close()
    run("docker", "start", "tlbl-readarr")


def seed_whisparr(base: Path) -> None:
    live = Live(base, "whisparr")
    (base / "extdrive" / "Adult").mkdir(parents=True, exist_ok=True)
    live.call("POST", "rootfolder", {"path": "/data/extdrive/Adult"})
    run("docker", "stop", "tlbl-whisparr")
    conn = database(base, "whisparr")
    for number, (studio, scene, stash) in enumerate(SCENES, 1):
        remote = f"/data/extdrive/Adult/{studio}"
        series = series_row(conn, "whisparr", remote, studio, 880000 + number, 0)
        insert(
            conn,
            "Episodes",
            SeriesId=series,
            SeasonNumber=1,
            Title=scene,
            Monitored=1,
            Runtime=30,
            AirDate="2024-01-01",
            AirDateUtc=NOW,
            ExternalId=stash,
            TvdbId=0,
            AbsoluteEpisodeNumber=0,
        )
    conn.commit()
    conn.close()
    run("docker", "start", "tlbl-whisparr")


def seed_prowlarr(base: Path) -> None:
    """A Torznab indexer (adding one by API tests it, which needs a reachable tracker) and
    Prowlarr's entries for Radarr and Sonarr in its Apps."""
    run("docker", "stop", "tlbl-prowlarr")
    conn = database(base, "prowlarr")
    torznab = {
        "baseUrl": "http://tracker.invalid",
        "apiPath": "/api",
        "apiKey": "k" * 32,
        "categories": [2000, 5000],
        "minimumSeeders": 1,
    }
    insert(
        conn,
        "Indexers",
        Name="Fixture Torznab",
        Implementation="Torznab",
        ConfigContract="TorznabSettings",
        Settings=json.dumps(torznab),
        Enable=1,
        Priority=25,
        Added=NOW,
        Redirect=0,
        AppProfileId=1,
        DownloadClientId=0,
        Tags="[]",
    )
    for app in ("radarr", "sonarr"):
        if run("docker", "ps", "-q", "-f", f"name=^tlbl-{app}$"):
            settings = {
                "prowlarrUrl": f"http://{ip('prowlarr')}:9696",
                "baseUrl": f"http://{ip(app)}:{APPS[app][1]}",
                "apiKey": api_key(base, app),
                "syncCategories": [2000],
            }
            insert(
                conn,
                "Applications",
                Name=app.title(),
                Implementation=app.title(),
                ConfigContract=f"{app.title()}Settings",
                Settings=json.dumps(settings),
                SyncLevel=2,
                Tags="[]",
            )
    conn.commit()
    conn.close()
    run("docker", "start", "tlbl-prowlarr")


def seed_jellyseerr(base: Path) -> None:
    """Users with a quota, one pending and one approved request: Jellyseerr is "initialized" so
    its API answers, and its database is written the way a real Jellyfin sign-in and a request
    would write it."""
    run("docker", "stop", "tlbl-jellyseerr")
    try:
        seed_jellyseerr_config(base / "config" / "jellyseerr")
    finally:
        run("docker", "start", "tlbl-jellyseerr")


def jellyseerr_user(conn, name, permissions=32, limit=None, days=None):
    return insert(
        conn,
        "user",
        email=f"{name}@example.test",
        username=name,
        permissions=permissions,
        avatar="",
        userType=1,
        movieQuotaLimit=limit,
        movieQuotaDays=days,
    )


def jellyseerr_request(conn, tmdb, kind, requester, status, admin):
    media = insert(conn, "media", mediaType=kind, tmdbId=tmdb, status=2, status4k=1)
    request = insert(
        conn,
        "media_request",
        status=status,
        type=kind,
        mediaId=media,
        requestedById=requester,
        modifiedById=admin if status != 1 else None,
        is4k=0,
    )
    if kind == "tv":
        insert(conn, "season_request", seasonNumber=1, status=status, requestId=request)


def seed_jellyseerr_config(config: Path) -> None:
    settings = config / "settings.json"
    data = json.loads(settings.read_text())
    data["public"]["initialized"] = True
    settings.write_text(json.dumps(data, indent=1))
    with closing(sqlite3.connect(config / "db" / "db.sqlite3")) as conn, conn:
        admin = jellyseerr_user(conn, "admin", 2)
        alice = jellyseerr_user(conn, "alice", limit=5, days=7)
        bob = jellyseerr_user(conn, "bob")
        jellyseerr_request(conn, 603, "movie", alice, 1, admin)
        jellyseerr_request(conn, 1396, "tv", bob, 1, admin)
        jellyseerr_request(conn, 27205, "movie", alice, 2, admin)


def seed_ombi(base: Path) -> None:
    """Three users and two film requests in Ombi's database."""
    run("docker", "stop", "tlbl-ombi")
    try:
        seed_ombi_config(base / "config" / "ombi")
    finally:
        run("docker", "start", "tlbl-ombi")


def ombi_user(conn, name):
    insert(
        conn,
        "AspNetUsers",
        Id=f"u-{name}",
        UserName=name,
        Alias=name.title(),
        Email=f"{name}@example.test",
        NormalizedUserName=name.upper(),
        NormalizedEmail=f"{name.upper()}@EXAMPLE.TEST",
        UserType=1,
        AccessFailedCount=0,
        EmailConfirmed=1,
        LockoutEnabled=0,
        PhoneNumberConfirmed=0,
        TwoFactorEnabled=0,
        StreamingCountry="US",
        MovieRequestLimit=2 if name == "alice" else 0,
        MovieRequestLimitType=1,
        ConcurrencyStamp="x",
        SecurityStamp="y",
    )


def ombi_movie(conn, tmdb, user, approved):
    insert(
        conn,
        "MovieRequests",
        Title=f"Film {tmdb}",
        Approved=approved,
        MarkedAsApproved=NOW,
        RequestedDate=NOW,
        Available=0,
        RequestedUserId=user,
        MarkedAsDenied=NOW,
        RequestType=1,
        ReleaseDate=NOW,
        TheMovieDbId=tmdb,
        RootPathOverride=0,
        QualityOverride=0,
        Has4KRequest=0,
        Approved4K=0,
        Available4K=0,
        MarkedAsApproved4K=NOW,
        MarkedAsDenied4K=NOW,
        RequestedDate4k=NOW,
        Source=0,
    )


def seed_ombi_config(config: Path) -> None:
    with closing(sqlite3.connect(config / "Ombi.db")) as conn, conn:
        for name in ("admin", "alice", "bob"):
            ombi_user(conn, name)
        ombi_movie(conn, 603, "u-alice", 0)
        ombi_movie(conn, 27205, "u-bob", 1)


def seed_mylar(base: Path) -> None:
    """Mylar3's API is off until its config says so; two series are added to its database."""
    run("docker", "stop", "tlbl-mylar")
    config = base / "config" / "mylar" / "mylar" / "config.ini"
    text = config.read_text()
    text = re.sub(r"(?m)^api_enabled = .*$", "api_enabled = True", text)
    text = re.sub(r"(?m)^api_key = .*$", f"api_key = {'m' * 32}", text)
    config.write_text(text)
    comics = base / "extdrive" / "Comics"
    conn = sqlite3.connect(base / "config" / "mylar" / "mylar" / "mylar.db")
    for number, (title, volume) in enumerate((("Saga", 4601), ("Paper Girls", 76405)), 1):
        where = comics / title
        where.mkdir(parents=True, exist_ok=True)
        (where / f"{title} 001.cbz").write_bytes(b"PK" + bytes([number]) * 30)
        insert(
            conn,
            "comics",
            ComicID=str(volume),
            ComicName=title,
            ComicSortName=title,
            ComicYear="2012",
            Status="Active",
            ComicLocation=f"/data/extdrive/Comics/{title}",
            ComicPublisher="Image",
            Have=1,
            Total=1,
        )
    conn.commit()
    conn.close()
    run("docker", "start", "tlbl-mylar")


def seed_kapowarr(base: Path) -> None:
    """Kapowarr's database belongs to root inside its container: the file is replaced by a copy."""
    import shutil

    run("docker", "stop", "tlbl-kapowarr")
    database_file = base / "config" / "kapowarr" / "Kapowarr.db"
    work = database_file.with_name("Kapowarr.seed")
    shutil.copy(database_file, work)
    conn = sqlite3.connect(work)
    (base / "extdrive" / "Comics").mkdir(parents=True, exist_ok=True)
    folder_id = insert(conn, "root_folders", folder="/data/extdrive/Comics")
    for title, volume, monitored in (("Saga", 4601, 1), ("Paper Girls", 76405, 0)):
        where = base / "extdrive" / "Comics" / title
        where.mkdir(parents=True, exist_ok=True)
        (where / f"{title} 001.cbz").write_bytes(b"PK" + b"k" * 30)
        insert(
            conn,
            "volumes",
            comicvine_id=volume,
            title=title,
            year=2012,
            publisher="Image",
            volume_number=1,
            site_url=f"https://comicvine.example/{volume}",
            monitored=monitored,
            monitor_new_issues=1,
            root_folder=folder_id,
            folder=f"/data/extdrive/Comics/{title}",
            custom_folder=0,
            special_version_locked=0,
        )
    conn.commit()
    conn.close()
    work.replace(database_file)
    run("docker", "start", "tlbl-kapowarr")


def seed(base: Path, only: list[str]) -> None:
    """Files on the disks, torrents in Transmission, rows in each app (the apps stop while their
    database is written, then start again)."""
    names = (
        "radarr",
        "sonarr",
        "lidarr",
        "readarr",
        "whisparr",
        "prowlarr",
        "jellyseerr",
        "ombi",
        "mylar",
        "kapowarr",
    )
    apps = [
        a
        for a in names
        if (not only or a in only) and run("docker", "ps", "-q", "-f", f"name=^tlbl-{a}$")
    ]
    hashes = add_torrents(lay_files(base, apps))
    if "radarr" in apps:
        seed_radarr(base, hashes)
    if "sonarr" in apps:
        seed_sonarr(base, hashes)
    if "lidarr" in apps:
        seed_lidarr(base, hashes)
    if "readarr" in apps:
        seed_readarr(base)
    if "whisparr" in apps:
        seed_whisparr(base)
    if "prowlarr" in apps:
        seed_prowlarr(base)
    if "jellyseerr" in apps:
        seed_jellyseerr(base)
    if "ombi" in apps:
        seed_ombi(base)
    if "mylar" in apps:
        seed_mylar(base)
    if "kapowarr" in apps:
        seed_kapowarr(base)
    wait(base, apps)


def main(argv: list[str]) -> None:
    command, base = argv[0], Path(argv[1])
    if command == "up":
        up(base, argv[2:])
    elif command == "reset":
        reset(base, argv[2:])
    elif command == "seed":
        seed(base, argv[2:])
    elif command == "env":
        for key, value in env(base).items():
            print(f"{key}={value}")
    elif command == "down":
        down()
    else:
        raise SystemExit(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
