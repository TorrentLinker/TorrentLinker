"""Private, native L7 sources. Seed only offline metadata while the new instance is stopped."""

from __future__ import annotations

import os
import re
import sqlite3
import time
from contextlib import closing, contextmanager
from dataclasses import dataclass, field
from pathlib import Path

import arr_sandbox as arr
import httpx
import release_music_catalogue as music
import release_other_catalogues as other
import release_sandbox as sandbox
from release_completion_client import checked

IMAGES = {
    "lidarr": (
        "lscr.io/linuxserver/lidarr@sha256:"
        "d5d36bde027db0f0a220998405133b91f2e0bb72126a581677457c05a251d6e4"
    ),
    "readarr": (
        "lscr.io/linuxserver/readarr@sha256:"
        "baf471a7101b58f361ef960de91cd15f23bae82d0126df6a9edbeaf5c5aa4392"
    ),
    "whisparr": (
        "ghcr.io/hotio/whisparr@sha256:"
        "6b5a0a06d8aa478d0a77baa4b3d9527f4d65a5fa17258dc6a733465be600c781"
    ),
    "mylar": (
        "lscr.io/linuxserver/mylar3@sha256:"
        "2aecfd36a677b596ff2ab41ffc508ee344ef04689828f1a385fcf2f9efe5ed71"
    ),
    "kapowarr": (
        "mrcas/kapowarr@sha256:cd3f004caff59636dde73b06df5b2f8068b485b47ff5fe82f6129562c0f2ac3b"
    ),
}
ROOTS = {
    "lidarr": "Music",
    "readarr": "Books",
    "whisparr": "Adult",
    "mylar": "Comics",
    "kapowarr": "Comics",
}


@dataclass
class Source:
    app: str
    url: str
    native_url: str
    root: str
    key: str = field(repr=False)


def ready(case, app, role):
    port, prefix = arr.APPS[app][1:]
    host = sandbox.ip(role)
    until = time.monotonic() + 120
    with httpx.Client(base_url=f"http://{host}:{port}", trust_env=False, timeout=3) as api:
        while time.monotonic() < until:
            try:
                key = arr.api_key(case, app)
                path = "/home" if app == "mylar" else arr.PROBES.get(app, f"{prefix}/system/status")
                path = path.replace("{key}", key)
                if key and api.get(path, headers={"X-Api-Key": key}).is_success:
                    return Source(
                        app,
                        f"http://{sandbox.name(role)}:{port}",
                        str(api.base_url).rstrip("/"),
                        f"/data/{ROOTS[app]}",
                        key,
                    )
            except (OSError, sqlite3.Error, httpx.TransportError):
                pass
            time.sleep(1)
    raise RuntimeError(f"Native {app} did not become ready")


def configure(source):
    if source.app in {"mylar", "kapowarr"}:
        return
    prefix = arr.APPS[source.app][2]
    with httpx.Client(
        base_url=source.native_url + prefix + "/",
        headers={"X-Api-Key": source.key},
        trust_env=False,
        timeout=20,
    ) as api:
        body = {"path": source.root}
        if source.app in {"lidarr", "readarr"}:
            body.update(
                name=ROOTS[source.app],
                defaultQualityProfileId=1,
                defaultMetadataProfileId=1,
                defaultMonitorOption="all",
                defaultNewItemMonitorOption="all",
            )
        api.post("rootfolder", json=body).raise_for_status()
        schema = next(
            x
            for x in api.get("downloadclient/schema").raise_for_status().json()
            if x["implementation"] == "Transmission"
        )
        for f in schema["fields"]:
            if f["name"] == "host":
                f["value"] = "tlrel-l7-transmission"
        api.post(
            "downloadclient", json={**schema, "name": "Release Transmission", "enable": True}
        ).raise_for_status()


def seed_metadata(case, src):
    app, root = src.app, src.root
    config = case / "config" / app
    db = config / {
        "mylar": "mylar/mylar.db",
        "kapowarr": "Kapowarr.db",
        "whisparr": "whisparr2.db",
    }.get(app, app + ".db")
    if app == "mylar":
        ini = db.with_name("config.ini")
        content = re.sub(r"(?m)^api_enabled = .*", "api_enabled = True", ini.read_text())
        ini.write_text(re.sub(r"(?m)^api_key = .*", "api_key = " + src.key, content))
    # Kapowarr's initial DB may belong to its container UID. Replace the stopped, case-local
    # file with the seeded copy after closing the connection and persisting its transactions.
    target = db
    if app == "kapowarr":
        target = db.with_suffix(".seed")
        with (
            closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as inp,
            closing(sqlite3.connect(target)) as out,
        ):
            inp.backup(out)
    with closing(sqlite3.connect(target.as_uri() + "?mode=rw", uri=True)) as conn, conn:
        if app == "lidarr":
            arr.add_lidarr_artist(conn, music.ARTIST, music.ARTIST_ID, f"{root}/{music.ARTIST}")
        elif app == "readarr":
            author, title, isbn, foreign = arr.BOOKS[0]
            arr.add_readarr_book(conn, 1, author, title, isbn, foreign, root)
        elif app == "whisparr":
            arr.add_whisparr_scene(
                conn,
                1,
                other.STUDIO,
                other.SCENE_TITLE,
                other.SCENE_EXTERNAL,
                f"{root}/{other.STUDIO}",
                tvdb=other.SCENE_TVDB,
            )
        else:
            title = other.COMIC_TITLE
            where = case / "data" / ROOTS[app] / title
            where.mkdir()
            sandbox.release_media.cbz(where / f"{title} 000.cbz")
            if app == "mylar":
                arr.insert(
                    conn,
                    "comics",
                    ComicID=other.COMIC_ID,
                    ComicName=title,
                    ComicSortName=title,
                    ComicYear="1905",
                    Status="Active",
                    ComicLocation=f"{root}/{title}",
                    ComicPublisher="Sandbox Press",
                    Have=1,
                    Total=2,
                )
            else:
                folder = arr.insert(conn, "root_folders", folder=root)
                arr.insert(
                    conn,
                    "volumes",
                    comicvine_id=int(other.COMIC_ID),
                    title=title,
                    year=1905,
                    publisher="Sandbox Press",
                    volume_number=1,
                    site_url="https://comicvine.example/1905",
                    monitored=1,
                    monitor_new_issues=1,
                    root_folder=folder,
                    folder=f"{root}/{title}",
                    custom_folder=0,
                    special_version_locked=0,
                )
    if target != db:
        target.replace(db)


@contextmanager
def other_app(case: Path, app: str):
    if case.parent != Path(os.environ["TL_REL_DATA"]).resolve() / "scenarios" or app not in IMAGES:
        raise ValueError("Expected a native release-sandbox case")
    role = f"l7-{app}"
    config = case / "config" / app
    config.mkdir(parents=True)
    (case / "data" / ROOTS[app]).mkdir()
    mounts = {
        "/app/db" if app == "kapowarr" else "/config": config,
        "/data": case / "data",
        **sandbox.runtime_mounts(case, role),
    }
    for dest in ("/tmp", "/dev/shm"):
        mounts[dest].mkdir(parents=True)
        mounts[dest].chmod(0o1777)
    cmd = [
        "docker",
        "run",
        "-d",
        "--pull=never",
        "--name",
        sandbox.name(role),
        "--label",
        sandbox.LABEL,
        "--network",
        sandbox.NETWORK,
        *arr.uid(),
    ]
    for dest, root in mounts.items():
        cmd.extend(["-v", f"{root}:{dest}"])
    cid = sandbox.run(*cmd, IMAGES[app])
    try:
        checked(cid, role, mounts)
        source = ready(case, app, role)
        configure(source)
        sandbox.run("docker", "stop", cid)
        seed_metadata(case, source)
        sandbox.run("docker", "start", cid)
        yield ready(case, app, role)
    finally:
        checked(cid, role, mounts)
        sandbox.run("docker", "rm", "-f", cid)
