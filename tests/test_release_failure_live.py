"""L4 live download refusals and recovery, on fresh internal sandbox roles only.

The stall can run with TL_REL_STALL_PHASE=start, then finish later under a separate
locked run with the same TL_REL_STALL_CASE. Without a phase it runs end-to-end.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import sqlite3
import time
from pathlib import Path

import pytest

from tests.release_evidence import release_screen
from tests.test_release_live import ENV, FILM, LIVE, Owner, digest, sandbox, torrents, until
from tests.test_release_sandbox import load
from tests.test_release_sonarr_live import add_release, complete_hashes, metainfo_reads, publish
from torrentlinker.torrent_meta import read_torrent

failure_client = load("release_failure_client")

pytestmark = pytest.mark.skipif(not LIVE, reason="requires the isolated release sandbox")


class Case:
    def __init__(self, path, slug):
        self.path = path
        self.slug = slug
        self.proof = Path(ENV["TL_REL_EVIDENCE"]) / "failures" / path.name
        self.instances = {k: f"l4-{slug}-{k}" for k in ("seeder", "transmission", "indexer", "tl")}
        self.manifest = path / "l4.json"
        self.images = {}
        self.ids = {}
        self.rows = {}

    def save(self):
        incoming = self.manifest.with_suffix(".new")
        incoming.write_text(json.dumps({"ids": self.ids, "images": self.images, "rows": self.rows}))
        incoming.replace(self.manifest)

    def start(self, danger=False):
        net = json.loads(sandbox.run("docker", "network", "inspect", sandbox.NETWORK))[0]
        assert net["Internal"] and net["Labels"]["tl.throwaway"] == "release-beta52"
        self.path.mkdir(exist_ok=False, parents=True)
        sandbox.prepare(self.path)
        self.proof.mkdir(parents=True)
        shutil.copyfile(Path(ENV["TL_REL_DATA"]) / "pki/bundle.pem", self.path / "pki/bundle.pem")
        index = self.path / "indexer"
        (index / "torrents").mkdir()
        for i, key in enumerate(("first", "next")):
            name = f"Nosferatu.1922.MULTi.1080p.BluRay.x264-L4{i + 1}"
            folder = self.path / "seeder/complete" / name
            movie = sandbox.release_media.video(folder / (name + ".mkv"), hue=i, seconds=4)
            (folder / (name + ".nfo")).write_text(self.path.name)
            if danger and key == "first":
                for ext in (".exe", ".lnk"):
                    f = folder / "Extras" / ("preview" + ext)
                    f.parent.mkdir(exist_ok=True)
                    f.write_text("Inert QA fixture. No program or shortcut.")
            files = sorted(p for p in folder.rglob("*") if p.is_file())
            data, infohash = sandbox.release_media.make_torrent(folder)
            (index / "torrents" / (infohash + ".torrent")).write_bytes(data)
            self.rows[key] = {
                "name": name,
                "tmdb": FILM["tmdb"],
                "category": 2040,
                "seeders": 2 - i,
                "size": sum(p.stat().st_size for p in files),
                "infohash": infohash,
                "files": [p.relative_to(folder).as_posix() for p in files],
                "video": movie.name,
            }
        publish(self.path, [])
        self.save()
        for role, name in self.instances.items():
            command = sandbox.command(role, self.path, instance=name)
            image = {
                "seeder": sandbox.TRANSMISSION,
                "transmission": sandbox.TRANSMISSION,
                "indexer": sandbox.PYTHON,
                "tl": sandbox.IMAGE,
            }[role]
            self.images[role] = sandbox.run(
                "docker", "image", "inspect", "--format", "{{.Id}}", image
            )
            identifier = sandbox.run(*command)
            self.check_id(role, identifier, self.images[role])
            self.ids[role] = identifier
            self.save()
        sandbox.wait(list(self.instances), instances=self.instances)
        seed = self.ip("seeder")
        seeded = [self.rows["next"]] if danger else self.rows.values()
        for r in seeded:
            add_release(self.path, seed, r)
        until(
            lambda: complete_hashes(seed) == {r["infohash"] for r in seeded},
            "seeder never verified the generated torrents",
        )

    def check_id(self, role, identifier, image):
        if not re.fullmatch(r"[a-f0-9]{64}", identifier) or not re.fullmatch(
            r"sha256:[a-f0-9]{64}", image
        ):
            raise ValueError("Invalid L4 container or image identifier")
        args = sandbox.command(role, self.path, instance=self.instances[role])
        mounts = {}
        for i, arg in enumerate(args):
            if arg == "-v":
                source, target, *_ = args[i + 1].split(":")
                mounts[target] = Path(source)
        spec = json.loads(sandbox.run("docker", "inspect", identifier))[0]
        if failure_client.checked_id(spec, self.instances[role], image, mounts) != identifier:
            raise ValueError("The L4 container ID no longer matches")
        return identifier

    def resume(self):
        state = json.loads(self.manifest.read_text())
        ids, images = state["ids"], state["images"]
        if set(ids) != set(self.instances) or set(images) != set(self.instances):
            raise ValueError("Incomplete L4 manifest")
        for role, identifier in ids.items():
            self.check_id(role, identifier, images[role])
        self.rows, self.ids, self.images = state["rows"], ids, images

    def lifecycle(self, role, *args):
        identifier = self.check_id(role, self.ids[role], self.images[role])
        return sandbox.run("docker", *args, identifier)

    def close(self):
        for role in reversed(self.ids):
            self.lifecycle(role, "rm", "-f")

    def ip(self, role):
        return sandbox.ip(self.instances[role])

    def url(self):
        return f"http://{self.ip('tl')}:8787"

    def stage(self, owner, feed, keys):
        rows = [self.rows[key] for key in keys]
        publish(self.path, rows)
        result = owner.post(f"/api/feeds/{feed}/refresh")
        assert result["status"] == "refreshed"
        assert {r["infohash"] for r in result["rows"]} == {r["infohash"] for r in rows}

    def configure(self, owner, client_url=None):
        host = client_url or f"http://{sandbox.name(self.instances['transmission'])}:9091"
        owner.post("/api/setup/client", {"client": "transmission", "host": host})
        owner.post(
            "/api/setup/folder",
            {
                "purpose": "download",
                "local": "/data/complete",
                "client_path": "/downloads/complete",
            },
        )
        settings = owner.get("/api/settings")
        client = settings["connections"]["client"]
        owner.post(
            "/api/settings/connections",
            {
                "value": {
                    "client": {k: client[k] for k in ("client", "name", "host", "username")},
                    "indexer": {
                        "url": f"http://{sandbox.name(self.instances['indexer'])}:9117/api",
                        "api_key": sandbox.INDEXER_KEY,
                    },
                    "tmdb_api_key": "sandbox-tmdb-key",
                    "proxy": {"address": "", "username": "", "torrent_client": False},
                }
            },
        )
        owner.post(
            "/api/settings/release_score", {"value": {**settings["release_score"], "threshold": 0}}
        )
        opts = (
            owner.call(
                "PUT",
                "/api/follows/settings",
                json={"auto": True, "retry": True, "stall_hours": 1, "reserve_gb": 0},
            )
            .raise_for_status()
            .json()
        )
        assert opts["retry"] and opts["stall_hours"] == 1
        spec = {
            "name": "Release failure rehearsal",
            "categories": [2000],
            "mode": "review_only",
            "include_current": True,
        }
        owner.post("/api/feeds/preview", spec)
        return owner.post("/api/feeds", {"subscription": spec})["id"]

    def follow(self, owner):
        return owner.post(
            "/api/follows", {"tmdb": FILM["tmdb"], "auto": True, "retry": True, "delay": 0}
        )

    def sql(self, stmt, *args):
        path = self.path / "tl/config/feeds.sqlite"
        with sqlite3.connect(path.as_uri() + "?mode=ro", uri=True) as db:
            return db.execute(stmt, args).fetchall()

    def watch(self):
        values = self.sql("SELECT watch FROM follow WHERE tmdb=?", FILM["tmdb"])
        return json.loads(values[0][0] or "{}") if values else {}

    def capture(self, owner, step, **extra):
        folder = self.proof / step
        folder.mkdir(exist_ok=True)
        state = {
            "time": time.time(),
            "follows": owner.get("/api/follows"),
            "torrents": torrents(
                self.ip("transmission"),
                "status",
                "percentDone",
                "downloadedEver",
                "labels",
                "error",
            ),
            "watch": self.watch(),
            "queue": owner.get("/api/queue"),
            "rejected": self.sql("SELECT infohash FROM follow_rejected"),
            "blocked_reasons": self.sql("SELECT infohash,reason FROM follow_dangerous"),
            **extra,
        }
        (folder / "state.json").write_text(json.dumps(state, indent=2))
        shutil.copyfile(self.path / "indexer/http.jsonl", folder / "indexer-http.jsonl")

        def ready(page):
            rss = page.frame_locator("#feeds-frame")
            rss.get_by_role("tab", name="Suivis", exact=True).click()
            rss.locator("#follows-body tbody tr").filter(has_text="Nosferatu").wait_for()

        release_screen(self.url(), ENV["TL_REL_PASSWORD"], folder / "follow.png", "feeds", ready)


def start_stall(case):
    case.start()
    first = case.rows["first"]["infohash"]
    case.lifecycle("seeder", "stop")
    assert (
        sandbox.run("docker", "inspect", "-f", "{{.State.Running}}", case.ids["seeder"]) == "false"
    )
    owner = Owner(case.url())
    try:
        feed = case.configure(owner)
        case.stage(owner, feed, ["first"])
        case.follow(owner)
        watch = until(
            lambda: w if (w := case.watch()).get("since") and w.get("progress") == 0 else None,
            "no real zero-progress watch for the stopped seeder",
            180,
        )
        assert [r["hashString"] for r in torrents(case.ip("transmission"))] == [first]
        case.stage(owner, feed, ["first", "next"])
        case.capture(owner, "01-stalled", seeder_running=False, first_watch=watch)
        (case.path / "stall-since").write_text(str(watch["since"]))
    finally:
        owner.http.close()


def finish_stall(case):
    since = float((case.path / "stall-since").read_text())
    assert time.time() - since >= 3600, "the live one-hour no-progress interval has not elapsed"
    first, other = (case.rows[k]["infohash"] for k in ("first", "next"))
    owner = Owner(case.url())
    try:
        until(
            lambda: (first,) in case.sql("SELECT infohash FROM follow_rejected"),
            "stalled release was not blocked after one real hour",
            150,
        )
        until(
            lambda: {t["hashString"] for t in torrents(case.ip("transmission"))} == {other},
            "the fallback was not sent, or the rejected release remained",
            150,
        )
        assert metainfo_reads(case.path, first) == 1 and metainfo_reads(case.path, other) == 1
        assert (first, "No progress for 1 hours.") in case.sql(
            "SELECT infohash,reason FROM follow_dangerous"
        )
        case.capture(
            owner, "02-rejected-and-replaced", elapsed=time.time() - since, seeder_running=False
        )
        case.lifecycle("seeder", "start")
        host = case.ip("transmission")
        sandbox.rpc(host, "torrent-reannounce", ids=[other])
        until(
            lambda: other in complete_hashes(host),
            "the fallback did not finish from the seeder",
            240,
        )
        item = case.rows["next"]
        assert digest(case.path / "data/complete" / item["name"] / item["video"]) == digest(
            case.path / "seeder/complete" / item["name"] / item["video"]
        )
        case.capture(owner, "03-recovered")
    finally:
        owner.http.close()


def test_stopped_seeder_exhausts_real_stall_period(tmp_path):
    phase = os.environ.get("TL_REL_STALL_PHASE", "all")
    assert phase in {"start", "finish", "observe", "all"}
    name = os.environ.get("TL_REL_STALL_CASE", tmp_path.parent.name)
    assert re.fullmatch(r"[a-zA-Z0-9-]+", name)
    case = Case(Path(ENV["TL_REL_DATA"]).resolve() / "scenarios" / name, "stall")
    if phase in {"finish", "observe"}:
        case.resume()
        since = float((case.path / "stall-since").read_text())
        if phase == "observe":
            owner = Owner(case.url())
            try:
                assert (
                    sandbox.run("docker", "inspect", "-f", "{{.State.Running}}", case.ids["seeder"])
                    == "false"
                )
                assert case.watch().get("since") == since and case.watch().get("progress") == 0
                assert not any(
                    t["percentDone"] for t in torrents(case.ip("transmission"), "percentDone")
                )
                case.capture(
                    owner, "01-still-stalled", elapsed=time.time() - since, seeder_running=False
                )
            finally:
                owner.http.close()
            return
        assert time.time() - since >= 3600, (
            "the running fixture is still waiting for its stall deadline"
        )
    keep = False
    try:
        if phase != "finish":
            start_stall(case)
            if phase == "start":
                keep = True
                return
            since = float((case.path / "stall-since").read_text())
            time.sleep(max(0, since + 3601 - time.time()))
        finish_stall(case)
    finally:
        if not keep:
            case.close()


def metainfo(case, key):
    return case.path / "indexer/torrents" / (case.rows[key]["infohash"] + ".torrent")


def queue_outcome(owner, infohash, *states):
    return next(
        (r for r in owner.get("/api/queue") if r["hash"] == infohash and r["status"] in states),
        None,
    )


@pytest.mark.parametrize("reason", ["mismatched", "dangerous"])
def test_failed_release_is_not_sent_and_a_safe_alternative_follows(tmp_path, reason):
    case = Case(
        Path(ENV["TL_REL_DATA"]) / "scenarios" / (tmp_path.parent.name + "-" + reason), reason
    )
    try:
        case.start(danger=reason == "dangerous")
        first, other = (case.rows[k]["infohash"] for k in ("first", "next"))
        path = metainfo(case, "first")
        if reason == "mismatched":
            folder = case.path / "mismatched"
            folder.mkdir()
            (folder / "readme.txt").write_text("Different harmless torrent: " + case.path.name)
            data, returned = sandbox.release_media.make_torrent(folder)
            assert returned not in (first, other)
            path.write_bytes(data)
            expected = "The downloaded torrent does not match the selected result."
        else:
            expected = "Dangerous file"
        details = read_torrent(path.read_bytes())
        if reason == "dangerous":
            assert details.infohash == first and {Path(n).suffix for n in details.files} >= {
                ".exe",
                ".lnk",
            }
            blocked_file = next(n for n in sorted(details.files) if Path(n).suffix == ".exe")
            expected = f"Dangerous file: {blocked_file}"
        else:
            assert details.infohash == returned
        with failure_client.held_add(
            case.path,
            app=case.instances["tl"],
            downloader=case.instances["transmission"],
            torrent=metainfo(case, "next").read_bytes(),
            infohash=other,
            hold=False,
        ) as witness:
            owner = Owner(case.url())
            try:
                feed = case.configure(owner, witness.url)
                case.stage(owner, feed, ["first"])
                follow = case.follow(owner)
                terminal = ("failed", "refused") if reason == "mismatched" else ("refused",)
                rejected = until(
                    lambda: queue_outcome(owner, first, *terminal),
                    "the first release did not receive a definitive refusal",
                    150,
                )
                assert rejected["reason"].endswith(expected), rejected
                assert not torrents(case.ip("transmission"))
                assert witness.attempts() == witness.rejected_attempts() == 0
                case.capture(
                    owner,
                    "01-refused",
                    queue_refusal=rejected,
                    returned_hash=details.infohash,
                    manifest=list(details.files),
                    accepted_rpc=0,
                    rejected_rpc=0,
                )
                case.stage(owner, feed, ["first", "next"])
                until(
                    lambda: (first,) in case.sql("SELECT infohash FROM follow_rejected"),
                    "the failed release was not excluded by its follow",
                    150,
                )
                reads_when_blocked = metainfo_reads(case.path, first)
                assert reads_when_blocked >= 1
                host = case.ip("transmission")
                until(
                    lambda: complete_hashes(host) == {other},
                    "the safe runner-up did not finish normally",
                    240,
                )
                for _ in range(2):
                    owner.post(f"/api/follows/{follow['id']}/search")
                assert {r["hashString"] for r in torrents(host)} == {other}
                assert metainfo_reads(case.path, first) == reads_when_blocked
                assert metainfo_reads(case.path, other) >= 1
                assert (
                    witness.attempts() == 1
                    and witness.rejected_attempts() == 0
                    and witness.accepted()
                )
                winner = case.rows["next"]
                assert digest(
                    case.path / "data/complete" / winner["name"] / winner["video"]
                ) == digest(case.path / "seeder/complete" / winner["name"] / winner["video"])
                case.capture(
                    owner,
                    "02-safe-fallback",
                    rejected_descriptor_reads=reads_when_blocked,
                    safe_descriptor_reads=metainfo_reads(case.path, other),
                    accepted_rpc=witness.attempts(),
                    rejected_rpc=witness.rejected_attempts(),
                )
            finally:
                owner.http.close()
    finally:
        case.close()


def test_lost_native_acknowledgement_is_never_retried(tmp_path):
    case = Case(
        Path(ENV["TL_REL_DATA"]) / "scenarios" / (tmp_path.parent.name + "-uncertain"), "uncertain"
    )
    try:
        case.start()
        first, other = (case.rows[k]["infohash"] for k in ("first", "next"))
        with failure_client.held_add(
            case.path,
            app=case.instances["tl"],
            downloader=case.instances["transmission"],
            torrent=metainfo(case, "first").read_bytes(),
            infohash=first,
        ) as witness:
            owner = Owner(case.url())
            try:
                feed = case.configure(owner, witness.url)
                case.stage(owner, feed, ["first"])
                follow = case.follow(owner)
                until(
                    witness.accepted,
                    "native Transmission did not acknowledge the selected metainfo",
                    150,
                )
                native = torrents(case.ip("transmission"), "status", "percentDone")
                assert [r["hashString"] for r in native] == [first]
                witness.interrupt(timeout=150)
                refused = until(
                    lambda: queue_outcome(owner, first, "uncertain"),
                    "the accepted download's lost acknowledgement did not stay uncertain",
                    90,
                )
                assert (
                    sandbox.run(
                        "docker", "inspect", "-f", "{{.State.Running}}", case.ids["transmission"]
                    )
                    == "false"
                )
                (case.proof / "during-disconnect.json").write_text(
                    json.dumps(
                        {
                            "time": time.time(),
                            "native_add_acknowledged": witness.accepted(),
                            "native_before_kill": native,
                            "client_running": False,
                            "row": refused,
                            "attempts": witness.attempts(),
                        },
                        indent=2,
                    )
                )
                witness.restore()
                host = case.ip("transmission")
                assert [r["hashString"] for r in torrents(host)] == [first]
                case.capture(owner, "01-restored-uncertain", attempts=witness.attempts())
                case.stage(owner, feed, ["first", "next"])
                checks = []
                for _ in range(2):
                    # Cross a full automatic follow polling interval on each pass.
                    time.sleep(35)
                    current = owner.post(f"/api/follows/{follow['id']}/search")
                    assert (
                        current["sent"]["hash"] == first
                        and current["sent"]["queue_status"] == "uncertain"
                    )
                    assert queue_outcome(owner, first, "uncertain")
                    assert witness.attempts() == 1 and witness.rejected_attempts() == 0
                    assert (
                        not metainfo_reads(case.path, other)
                        and metainfo_reads(case.path, first) == 1
                    )
                    assert {r["hashString"] for r in torrents(host)} == {first}
                    checks.append(time.time())
                case.capture(
                    owner,
                    "02-no-retry",
                    attempts=witness.attempts(),
                    rejected_rpc=witness.rejected_attempts(),
                    checked_at=checks,
                )
            finally:
                owner.http.close()
    finally:
        case.close()
