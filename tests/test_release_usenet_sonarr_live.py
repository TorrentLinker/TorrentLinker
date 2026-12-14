"""L9: Sonarr's real episode import history maps a completed Usenet download."""

import json
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlsplit

import httpx
import pytest

from tests.release_evidence import release_screen
from tests.release_news_case import news_case  # noqa: F401
from tests.test_release_completion_live import remove
from tests.test_release_live import ENV, LIVE, digest, sandbox, until
from tests.test_release_sandbox import load

pytestmark = pytest.mark.skipif(not LIVE, reason="requires the isolated release sandbox")

TITLE = "The Lighthouse Keepers"
RELEASE = "The.Lighthouse.Keepers.S01E01.MULTi.1080p.WEB.x264-L9"
ROLE = "l9-sonarr"


@contextmanager
def sonarr(case):
    checks = load("release_completion_client")
    mounts = {
        "/config": case / "config/sonarr",
        "/data": case / "data",
        **sandbox.runtime_mounts(case, "sonarr"),
    }
    args = sandbox.command("sonarr", case, instance=ROLE)
    cid = sandbox.run(*args[:2], "--pull=never", *args[2:])
    try:
        checks.checked(cid, ROLE, mounts)
        sandbox.wait(["sonarr"], instances={"sonarr": ROLE})
        # Seed offline series metadata while Sonarr is stopped; it writes the actual episode,
        # episode-file and Usenet import history itself through ManualImport below.
        load("release_sonarr").seed_sonarr(case, role=ROLE, downloader="l9-transmission")
        key = load("arr_sandbox").api_key(case, "sonarr")
        with httpx.Client(
            base_url=f"http://{sandbox.ip(ROLE)}:8989/api/v3/",
            headers={"X-Api-Key": key},
            trust_env=False,
            timeout=30,
        ) as api:
            yield api, key
    finally:
        remove(cid, ROLE, mounts, checks)


def command(api, name, **options):
    submitted = api.post("command", json={"name": name, **options}).raise_for_status().json()

    def finished():
        job = api.get(f"command/{submitted['id']}").raise_for_status().json()
        return job if job["status"] in {"completed", "failed", "aborted"} else None

    job = until(finished, f"Sonarr did not finish {name}")
    assert job["status"] == "completed", (name, job["status"], job.get("message"))


def import_episode(api, path, job_id):
    show = next(s for s in api.get("series").raise_for_status().json() if s["title"] == TITLE)
    episodes = api.get("episode", params={"seriesId": show["id"]}).raise_for_status().json()
    episode = next(e for e in episodes if (e["seasonNumber"], e["episodeNumber"]) == (1, 1))
    assert not episode["hasFile"]
    command(api, "RefreshMonitoredDownloads")
    command(
        api,
        "ManualImport",
        importMode="copy",
        files=[
            {
                "path": path,
                "downloadId": job_id,
                "seriesId": show["id"],
                "episodeIds": [episode["id"]],
                "quality": {
                    "quality": {"id": 7, "name": "Bluray-1080p"},
                    "revision": {"version": 1},
                },
                "languages": [{"id": 1, "name": "English"}],
            }
        ],
    )
    ep = api.get(f"episode/{episode['id']}").raise_for_status().json()
    assert ep["hasFile"] and ep["episodeFileId"]
    file = api.get(f"episodefile/{ep['episodeFileId']}").raise_for_status().json()
    events = api.get("history", params={"pageSize": 100}).raise_for_status().json()["records"]
    (event,) = [
        e
        for e in events
        if e["eventType"] == "downloadFolderImported" and e["episodeId"] == ep["id"]
    ]
    assert event["downloadId"].casefold() == job_id.casefold()
    assert event["data"]["importedPath"] == file["path"]
    return file, event


def register_native_sab(api, host, port, key, category):
    # Sonarr creates the imported release history during our explicit ManualImport. Keep
    # its normal polling from racing that operation when it first sees the completed job.
    cfg = api.get("config/downloadclient").raise_for_status().json()
    api.put(
        f"config/downloadclient/{cfg['id']}", json={**cfg, "enableCompletedDownloadHandling": False}
    ).raise_for_status()
    schemas = api.get("downloadclient/schema").raise_for_status().json()
    sab = next(s for s in schemas if s["implementation"].lower() == "sabnzbd")
    fields = {f["name"]: f for f in sab["fields"]}
    for name, value in {"host": host, "port": port, "apiKey": key, "tvCategory": category}.items():
        fields[name]["value"] = value
    client = (
        api.post("downloadclient", json={**sab, "enable": True, "name": "L9 SABnzbd"})
        .raise_for_status()
        .json()
    )
    assert client["protocol"] == "usenet" and client["enable"]
    return client["id"]


def verify_import(house, key, file, event, sonarr_client_id, client_id, downloaded, sha256):
    owner = house.owner
    owner.post(
        "/api/arr/sonarr/connect", {"url": f"http://{sandbox.name(ROLE)}:8989", "api_key": key}
    )
    preview = owner.post("/api/arr/sonarr/preview")
    records = preview["records"]
    diagnostics = {
        "roots": preview["roots"],
        "reasons": {
            bucket: [{k: r[k] for k in ("kind", "id", "reason")} for r in entries]
            for bucket, entries in records.items()
        },
    }
    (house.proof / "sonarr-preview.json").write_text(json.dumps(diagnostics, indent=2) + "\n")
    mapped = {(r["kind"], r["id"]): r["reason"] for r in records["imported"]}
    assert mapped["downloadclient", sonarr_client_id] == "usenet_client"
    assert mapped.get(("episodefile", file["id"])) == "verified_path", diagnostics
    assert not any(
        r["kind"] == "downloadclient" and r["id"] == sonarr_client_id
        for r in records["unsupported"]
    )
    (root,) = [r for r in preview["roots"] if r["source"] == "/data/TV"]
    proof = root["proof"]
    assert proof["download_id"] == event["downloadId"].casefold()
    assert proof["client_id"] == "usenet:" + client_id
    assert proof["source_path"] == file["path"] and proof["size"] == file["size"]
    assert proof["relationship"] in ("hardlink", "independent_copy")
    data = house.case / "data"
    library = data / Path(proof["local_path"]).relative_to("/data")
    source = data / Path(proof["torrent_local_path"]).relative_to("/data")
    assert source.samefile(downloaded) and source != library
    assert digest(library) == digest(source) == sha256
    assert library.samefile(source) == (proof["relationship"] == "hardlink")
    result = owner.post("/api/arr/sonarr/import")
    assert result["status"] == "waiting" and result["source"] == "sonarr"
    held = owner.get("/api/follows/series")["follows"]
    mapped_show = next(s for s in held if s["title"] == TITLE)
    assert mapped_show["library"] == "/data/TV" and mapped_show["held_until_takeover"]
    return {
        "sonarr_history": {k: event[k] for k in ("episodeId", "downloadId", "eventType")},
        "episode_file": {k: file[k] for k in ("id", "path", "size")},
        "mapping": proof,
        "inodes": {"library": library.stat().st_ino, "download": source.stat().st_ino},
        "sha256": sha256,
        "import": result["status"],
        "library": mapped_show["library"],
    }


def test_sonarr_maps_a_completed_usenet_episode(news_case):  # noqa: F811
    house = news_case
    # Setup's media search folder and Organisation's destination library are distinct.
    # Give the importer a configured TV library so it can retain Sonarr's explicit choice.
    for feature in ("files", "organisation"):
        house.owner.post(f"/api/settings/features/{feature}", {"enabled": True})
    house.owner.post(
        "/api/files/organisation/role", {"path": "/data/TV", "role": "lib", "kind": "series"}
    )
    file = sandbox.release_media.video(house.case / "posted" / (RELEASE + ".mkv"), hue=2, seconds=4)
    posted = house.news.post_file(file)
    assert posted.sha256 == digest(file)
    news_clients = load("release_news_clients")
    with (
        news_clients.downloader(house.case, "sabnzbd", house.news.host, house.news.port) as client,
        sonarr(house.case) as (api, key),
    ):
        category = client.category
        client_id = client.register(house.owner, category=category)
        endpoint = urlsplit(client.url)
        sonarr_client = register_native_sab(
            api, endpoint.hostname, endpoint.port or 80, client.key, category
        )
        job_id = client.api.add(posted.filename, posted.nzb, category)
        native = client.completed(job_id)
        assert native["id"] == job_id and native["bytes"] > 0
        storage = client.local_path(native["path"])
        (downloaded,) = [
            p for p in ([storage] if storage.is_file() else storage.rglob("*.mkv")) if p.is_file()
        ]
        assert downloaded.name == file.name and digest(downloaded) == posted.sha256
        remote = "/data/" + downloaded.relative_to(house.case / "data").as_posix()
        episode_file, event = import_episode(api, remote, job_id)

        def archived_record():
            history = client.api._call("history", archive=1, nzo_ids=job_id, limit=1)["history"]
            return next((r for r in history["slots"] if r["nzo_id"] == job_id), None)

        archived = until(archived_record, "Sonarr did not archive its completed SAB job")
        assert archived["storage"] == native["path"] and all(
            j.id != job_id for j in client.api.jobs()
        )
        receipt = verify_import(
            house, key, episode_file, event, sonarr_client, client_id, downloaded, posted.sha256
        )

        def imported_row(page):
            feeds = page.frame_locator("#feeds-frame")
            feeds.get_by_role("tab", name="Suivis", exact=True).click()
            row = feeds.locator("#follows-body tbody tr").filter(has_text=TITLE)
            row.get_by_text("Démarre quand Sonarr s’arrête", exact=True).wait_for()

        release_screen(
            house.url,
            ENV["TL_REL_PASSWORD"],
            house.proof / "import-sonarr-usenet.png",
            "feeds",
            imported_row,
        )
        receipt["owner_http"] = house.owner.calls
        receipt["article"] = {"message_id": posted.message_id, "file": file.name}
        receipt["sab"] = {k: native[k] for k in ("id", "bytes", "status", "path")}
        receipt["sab"]["archived_after_import"] = True
        (house.proof / "sonarr-usenet-history.json").write_text(
            json.dumps(receipt, indent=2) + "\n"
        )
