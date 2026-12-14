"""L12: Radarr owns its folders, and a hardlinked library twin survives real Ranger jobs."""

import base64
import json
import os
import shutil

import httpx
import pytest

from tests.release_evidence import release_screen
from tests.release_files_case import BOARD, files_case  # noqa: F401
from tests.test_release_completion_live import sql
from tests.test_release_live import ENV, LIVE, digest, sandbox, torrents, until

pytestmark = pytest.mark.skipif(not LIVE, reason="requires the isolated release sandbox")


def as_source(owner, root, *, auto=False):
    owner.post(BOARD + "/role", {"path": root, "role": "prov"})
    owner.post(BOARD + "/link", {"path": root, "to": "/data/Archive"})
    owner.post(BOARD + "/auto", {"path": root, "on": auto})


def scan(owner):
    owner.post(BOARD + "/scan")

    def finished():
        board = owner.get(BOARD)
        return None if board["scanning"] else board

    return until(finished, "Ranger did not finish its folder scan")


def guard_refusal(owner, path):
    result = owner.call("POST", BOARD + "/ranger", json={"paths": [path]})
    assert result.status_code == 409, result.text
    reason = result.json()["detail"]
    assert reason.startswith("Radarr") and "manages this folder" in reason, reason
    return reason


def matched(data, sha):
    return [p for p in data.rglob("*.mkv") if p.is_file() and digest(p) == sha]


def add_native(house, generated, destination):
    metainfo, infohash = sandbox.release_media.make_torrent(
        generated.parent, house.announce, private=True, source=house.case.name
    )
    answer = sandbox.rpc(
        house.native,
        "torrent-add",
        metainfo=base64.b64encode(metainfo).decode(),
        **{"paused": False, "download-dir": "/downloads/" + destination},
    )
    assert (
        answer["result"] == "success"
        and answer["arguments"]["torrent-added"]["hashString"].lower() == infohash
    )
    return infohash


def movie(folder, release, hue):
    return sandbox.release_media.video(folder / release / (release + ".mkv"), hue=hue, seconds=4)


def native_state(house):
    return {
        t["hashString"]: t
        for t in torrents(
            house.native, "percentDone", "status", "downloadDir", "haveValid", "leftUntilDone"
        )
    }


def test_manual_ranger_refuses_radarr_again_after_one_owner_override(files_case):  # noqa: F811
    house = files_case
    data, owner = house.case / "data", house.owner
    as_source(owner, "/data/Movies")
    first = movie(data / "Movies", "The.General.1926.1080p.WEB.H264-L12", 1)
    first_sha = digest(first)
    # Keep one unrecognised camera clip in the source so an emptied library is not retired.
    (data / "Movies/IMG_3310.mov").write_bytes(b"case camera clip")
    scan(owner)
    body = {"paths": ["/data/Movies"]}
    summary = owner.post(BOARD + "/summary", body)
    assert summary["n"] == 1, summary
    password = "l12-local-member-test"
    owner.post(
        "/api/members",
        {
            "name": "L12 Files",
            "login": "files-member",
            "password": password,
            "permissions": ["manage-files"],
        },
    )
    with httpx.Client(
        base_url=house.url, headers={"X-TorrentLinker": "1"}, trust_env=False
    ) as member:
        member.post(
            "/api/login", json={"login": "files-member", "password": password}
        ).raise_for_status()
        assert member.post(BOARD + "/ranger", json={**body, "override": True}).status_code == 403
    before = guard_refusal(owner, "/data/Movies")
    assert first.is_file() and not matched(data / "Archive", first_sha)

    def refusal_screen(page):
        frame = page.frame_locator("#files-frame")
        frame.locator('[data-tab="organisation"]').click()
        frame.locator('.og-prov[data-card="/data/Movies"] [data-o="ranger"]').click()
        frame.locator('[data-o="launch"]').click()
        frame.locator(".tl-guard-dialog h2").filter(has_text="Radarr").wait_for()

    release_screen(
        house.url,
        ENV["TL_REL_PASSWORD"],
        house.proof / "ranger-refus-radarr.png",
        "files",
        refusal_screen,
    )
    task = owner.post(BOARD + "/ranger", {**body, "override": True})
    assert task["queued"] == 1
    (destination,) = until(
        lambda: matched(data / "Archive", first_sha), "The manual override did not range its film"
    )
    second = movie(data / "Movies", "The.Kid.1921.1080p.WEB.H264-L12", 2)
    scan(owner)
    second_refusal = guard_refusal(owner, "/data/Movies")
    assert second.is_file() and not matched(data / "Archive", digest(second))
    (house.proof / "ranger-override.json").write_text(
        json.dumps(
            {
                "refused": before,
                "overridden_task": task,
                "destination": str(destination.relative_to(data)),
                "sha256": first_sha,
                "next_refused": second_refusal,
            },
            indent=2,
        )
        + "\n"
    )


def test_auto_protects_radarr_and_skips_a_hardlinked_twin(files_case):  # noqa: F811
    house = files_case
    data, owner = house.case / "data", house.owner
    as_source(owner, "/data/Movies", auto=True)
    as_source(owner, "/data/complete", auto=True)
    owner.post(BOARD + "/link-into-library", {"on": True})
    sources = {
        key: movie(house.case / "generated", name, hue)
        for hue, (key, name) in enumerate(
            {
                "protected": "Metropolis.1927.1080p.WEB.H264-L12",
                "twin": "Nosferatu.1922.1080p.WEB.H264-L12",
                "control": "Safety.Last.1923.1080p.WEB.H264-L12",
            }.items(),
            1,
        )
    }
    folders = {k: "Movies" if k == "protected" else "complete" for k in sources}
    hashes = {k: add_native(house, src, folders[k]) for k, src in sources.items()}
    # Radarr's own native download directory needs its second Transmission mapping. Stage
    # one real sample after the client's empty-payload check, then verify the mapping via Setup.
    guarded = sources["protected"]
    sample = data / "Movies" / guarded.parent.name / guarded.name
    until(
        lambda: native_state(house)[hashes["protected"]]["status"] == 4,
        "Guarded torrent never started downloading",
    )
    sample.parent.mkdir(exist_ok=True)
    shutil.copyfile(guarded, sample)
    mapping = owner.post(
        "/api/setup/folder",
        {
            "purpose": "library",
            "kind": "movie",
            "local": "/data/Movies",
            "client_path": "/downloads/Movies",
            "depth": 2,
        },
    )
    assert (
        mapping["verification"] == "existing-file"
        and mapping["sample"]["size"] == guarded.stat().st_size
    )
    # The normal 60 s monitor must see each download at <100% before a finish can start Auto.
    until(
        lambda: (
            set(hashes.values())
            <= {
                h
                for (h,) in sql(
                    house.case,
                    "auto-tidy.sqlite",
                    "SELECT hash FROM seen WHERE client=?",
                    (house.client,),
                )
            }
        ),
        "Auto never observed the three unfinished native downloads",
        150,
    )
    paths = {}
    for key, src in sources.items():
        path = data / folders[key] / src.parent.name / src.name
        path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, path)
        paths[key] = path
    named = data / "Archive/Nosferatu (1922)/Nosferatu (1922).mkv"
    named.parent.mkdir()
    os.link(paths["twin"], named)
    assert named.samefile(paths["twin"])
    for action in ("torrent-verify", "torrent-start"):
        assert sandbox.rpc(house.native, action, ids=list(hashes.values()))["result"] == "success"

    def complete():
        state = native_state(house)
        return (
            state
            if all(
                state[h]["percentDone"] == 1 and state[h]["status"] == 6 for h in hashes.values()
            )
            else None
        )

    verified = until(complete, "Transmission did not verify all three actual video files")

    def queued():
        outcomes = {r["hash"]: r for r in owner.get(BOARD + "/auto-results")["results"]}
        return outcomes if all(hashes[k] in outcomes for k in ("twin", "control")) else None

    outcomes = until(queued, "Neither free download was handled after completion", 150)
    (house.proof / "auto-observed.json").write_text(
        json.dumps({"outcomes": outcomes, "native": verified, "hashes": hashes}, indent=2) + "\n"
    )
    protected = outcomes.get(hashes["protected"], {})
    assert protected.get("state") == "skipped" and "Radarr" in protected["detail"], outcomes
    assert outcomes[hashes["control"]]["state"] == "queued", outcomes

    def completed_tasks():
        tasks = owner.get("/api/files/tasks")["tasks"]
        items = [i for t in tasks if t["kind"] == "ranger" for i in t["items"]]
        if all(
            any(
                src.parent.name in json.dumps(i) and i["state"] in {"done", "skipped"}
                for i in items
            )
            for src in (sources["control"], sources["twin"])
        ):
            return items
        return None

    items = until(completed_tasks, "Ranger did not finish the control and evaluate the twin")
    twin = [i for i in items if sources["twin"].parent.name in json.dumps(i)]
    assert len(twin) == 1 and twin[0]["state"] == "skipped", twin
    assert not any(sources["protected"].parent.name in json.dumps(i) for i in items)
    assert named.samefile(paths["twin"]) and digest(named) == digest(sources["twin"])
    assert (
        not matched(data / "Archive", digest(sources["protected"])) and paths["protected"].is_file()
    )
    (new,) = matched(data / "Archive", digest(sources["control"]))
    assert new.samefile(paths["control"])
    # Both seeded downloads now have verified library twins. A fresh standalone movie is
    # the only candidate in a manual plan for the very same provenance.
    movie(data / "complete", "Sherlock.Jr.1924.1080p.WEB.H264-L12", 4)
    scan(owner)
    summary = owner.post(BOARD + "/summary", {"paths": ["/data/complete"]})
    assert summary["n"] == 1 and "Sherlock" in json.dumps(summary["examples"]), summary
    assert "Nosferatu" not in json.dumps(summary["examples"]), summary
    assert not any(disk["items"] for disk in owner.get("/api/files/trash")["disks"])

    def ownership_results(page):
        frame = page.frame_locator("#files-frame")
        frame.locator('[data-tab="organisation"]').click()
        row = frame.locator("#og-auto-results tbody tr").filter(has_text=guarded.parent.name)
        row.get_by_text("gère ce dossier", exact=False).wait_for()
        row.scroll_into_view_if_needed()

    release_screen(
        house.url,
        ENV["TL_REL_PASSWORD"],
        house.proof / "auto-refus-radarr.png",
        "files",
        ownership_results,
    )
    owner.post("/api/arr/radarr/disconnect")

    def retry():
        rows = owner.get(BOARD + "/auto-results")["results"]
        guarded_rows = [r for r in rows if r["hash"] == hashes["protected"]]
        if len(guarded_rows) == 1 and guarded_rows[0]["state"] == "queued":
            return guarded_rows[0]
        return None

    retried = until(retry, "Auto did not retry after Radarr disconnected", 150)
    (ranged,) = until(
        lambda: matched(data / "Archive", digest(guarded)), "Metropolis was not ranged after retry"
    )
    assert ranged.samefile(paths["protected"])
    (house.proof / "auto-et-double-lien.json").write_text(
        json.dumps(
            {
                "manual_summary": summary,
                "auto_results": outcomes,
                "tasks": items,
                "hashes": hashes,
                "native": verified,
                "library_twin": {
                    "source_inode": paths["twin"].stat().st_ino,
                    "library_inode": named.stat().st_ino,
                    "sha256": digest(named),
                },
                "control_library": str(new.relative_to(data)),
                "protected_sha256": digest(paths["protected"]),
                "after_disconnect": retried,
                "retried_destination": str(ranged.relative_to(data)),
            },
            indent=2,
        )
        + "\n"
    )
