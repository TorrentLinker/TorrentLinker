"""L20: a real unpacked Chromium companion reads an internal c411 catalogue over TLS."""

import json
import os
import sqlite3
from contextlib import ExitStack, closing
from pathlib import Path

import pytest

from tests.test_release_live import ENV, LIVE, Owner, sandbox
from tests.test_release_sandbox import load

pytestmark = pytest.mark.skipif(
    not LIVE or os.getenv("TL_WEB_BROWSER") != "1",
    reason="requires the isolated release browser sandbox",
)
ROLES = {"c411": "l20-browser-c411", "tl": "l20-browser-tl"}
REQUEST = {"action": "replacement-refresh", "body": {"client_id": "all"}}


def notifications(case):
    path = sandbox.folders(case)["tl"] / "catalogue.sqlite"
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        return db.execute(
            "SELECT id, type, rowid, read_at, infohash FROM c411_notifications "
            "WHERE account=? ORDER BY id",
            ("42040",),
        ).fetchall()


def http_events(case):
    return [json.loads(line) for line in (case / "c411/log/http.jsonl").read_text().splitlines()]


def test_extension_reads_incrementally_across_browser_and_app_restart(tmp_path):
    companion = load("release_companion")
    catalogue = load("release_c411")
    guard = load("release_completion_client")
    base = Path(ENV["TL_REL_DATA"]).resolve()
    case = base / "scenarios" / (tmp_path.parent.name + "-browser")
    case.mkdir(parents=True, exist_ok=False)
    sandbox.prepare(case)
    descriptors = case / "indexer/torrents"
    descriptors.mkdir(exist_ok=True)
    seeds = []
    for edition in ("Old", "New"):
        folder = case / "seeder/complete" / ("Fixture." + edition)
        folder.mkdir(parents=True)
        (folder / "fixture.txt").write_text(edition)
        raw, infohash = sandbox.release_media.make_torrent(folder)
        (descriptors / (infohash + ".torrent")).write_bytes(raw)
        seeds.append({"name": folder.name, "infohash": infohash})
    records = catalogue.prepare(case, *seeds, paged_history=True)
    expected = set(records) - {catalogue.NEXT_ID}

    def cleanup(identifier, role, mounts):
        guard.checked(identifier, role, mounts)
        sandbox.run("docker", "rm", "-f", identifier)

    with ExitStack() as stack:
        ids = {}
        for role, name in ROLES.items():
            cmd = sandbox.command(role, case, instance=name)
            binds = {}
            for i, token in enumerate(cmd):
                if token == "-v":
                    src, dst, *_ = cmd[i + 1].split(":")
                    if Path(src).resolve().is_relative_to(case):
                        binds[dst] = Path(src).resolve()
            ident = sandbox.run(*cmd)
            ids[role] = ident

            stack.callback(cleanup, ident, name, binds)
        sandbox.wait(list(ROLES), instances=ROLES)
        owner = Owner(f"http://{sandbox.ip(ROLES['tl'])}:8787")
        stack.callback(owner.http.close)
        options = {"app_role": ROLES["tl"], "catalogue_role": ROLES["c411"]}
        with companion.connected(case, owner, **options):
            start = len(http_events(case))
            owner.post("/api/torrents/workspace", REQUEST)
            first = notifications(case)
            assert {r[0] for r in first} == expected and len(first) == 51
            assert {r[1] for r in first} == set(catalogue.TYPES)
            initial = http_events(case)[start:]
        guard.checked(ids["tl"], ROLES["tl"], {"/config": sandbox.folders(case)["tl"]})
        sandbox.run("docker", "restart", ids["tl"])
        sandbox.wait(["tl"], instances=ROLES)
        owner = Owner(f"http://{sandbox.ip(ROLES['tl'])}:8787")
        stack.callback(owner.http.close)
        catalogue.publish_next(case)
        with companion.connected(case, owner, **options, pair=False):
            start = len(http_events(case))
            owner.post("/api/torrents/workspace", REQUEST)
            second = notifications(case)
            assert [r for r in second if r[0] != catalogue.NEXT_ID] == first
            assert {r[0] for r in second} == set(records)
            incremental = http_events(case)[start:]
            catalogue.set_account(case, catalogue.WRONG_ACCOUNT)
            start = len(http_events(case))
            refused = owner.call("POST", "/api/torrents/workspace", json=REQUEST)
            assert 400 <= refused.status_code < 500
            wrong = http_events(case)[start:]
            assert any(r["path"] == catalogue.PROFILE for r in wrong)
            assert all(r["path"] != catalogue.NOTIFICATIONS for r in wrong)
            assert notifications(case) == second

        for events, offsets, unread in ((initial, [0, 50], 51), (incremental, [0], 52)):
            pages = [r for r in events if r["path"] == catalogue.NOTIFICATIONS]
            assert [r["offset"] for r in pages] == offsets
            assert all(r["types"] == list(catalogue.TYPES) and r["unread"] == unread for r in pages)
            for i, event in enumerate(events):
                if event["path"] == catalogue.NOTIFICATIONS:
                    assert i and events[i - 1]["path"] == catalogue.PROFILE
        first_pages = [r for r in initial if r["path"] == catalogue.NOTIFICATIONS]
        next_pages = [r for r in incremental if r["path"] == catalogue.NOTIFICATIONS]
        events = http_events(case)
        assert all(
            r["method"] == "GET" and r["host"] == "c411.org" and r["status"] == 200 for r in events
        )
        proof = Path(ENV["TL_REL_EVIDENCE"]) / "c411-companion" / case.name
        proof.mkdir(parents=True, exist_ok=False)
        (proof / "verified.json").write_text(
            json.dumps(
                {
                    "account": catalogue.ACCOUNT,
                    "app_image": guard.checked(ids["tl"], ROLES["tl"], {})["Image"],
                    "extension_id": companion.EXTENSION_ID,
                    "extension_version": json.loads(
                        (companion.EXTENSION / "manifest.json").read_text()
                    )["version"],
                    "first_offsets": [r["offset"] for r in first_pages],
                    "second_offsets": [r["offset"] for r in next_pages],
                    "rows_before": len(first),
                    "rows_after": len(second),
                    "unread_before": first_pages[0]["unread"],
                    "unread_after_delivery": next_pages[0]["unread"],
                    "wrong_account_fetches": [r["path"] for r in wrong],
                    "requests": events,
                },
                indent=2,
            )
        )
