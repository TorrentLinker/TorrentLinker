"""L8: preserve local edits when importing again from native Jellyseerr and Ombi."""

from __future__ import annotations

import json
import shutil
import sqlite3
from pathlib import Path

import pytest

from tests.release_evidence import release_screen
from tests.test_release_live import ENV, LIVE, sandbox
from tests.test_release_sandbox import load
from tests.test_release_upgrade_live import app_boot

pytestmark = pytest.mark.skipif(not LIVE, reason="requires the isolated release sandbox")


def saved_requests(case):
    path = case / "tl/config/accounts.sqlite"
    with sqlite3.connect(path.as_uri() + "?mode=ro", uri=True) as db:
        db.row_factory = sqlite3.Row
        return {
            r["id"]: dict(r)
            for r in db.execute("SELECT id, account, film, state, answer, created FROM requests")
        }


def members(owner):
    return {m["id"]: m for m in owner.get("/api/members")["members"]}


def snapshot(file, source, accounts, requests):
    visible = ("id", "name", "permissions", "caps")
    file.write_text(
        json.dumps(
            {
                "source": source,
                "members": [{k: m[k] for k in visible} for m in accounts.values()],
                "requests": requests,
            },
            indent=2,
        )
    )


def setup(owner):
    owner.post("/api/setup/client", {"client": "transmission", "host": ENV["TL_REL_CLIENT_FOR_TL"]})
    config = owner.get("/api/settings")["connections"]
    owner.post(
        "/api/settings/connections",
        {
            "value": {
                "client": {k: config["client"][k] for k in ("client", "name", "host", "username")},
                "indexer": {"url": ENV["TL_REL_INDEXER_FOR_TL"], "api_key": sandbox.INDEXER_KEY},
                "proxy": {"address": "", "username": "", "torrent_client": False},
                "tmdb_api_key": "sandbox-tmdb-key",
            }
        },
    )


@pytest.mark.parametrize("kind", ["seerr", "ombi"])
def test_second_native_import_keeps_local_member_and_request_edits(tmp_path, kind):
    base = Path(ENV["TL_REL_DATA"]).resolve()
    case = base / "scenarios" / (tmp_path.parent.name + "-" + kind)
    case.mkdir()
    proof = Path(ENV["TL_REL_EVIDENCE"]) / "seerr-import" / case.name
    proof.mkdir(parents=True)
    sandbox.prepare(case)
    shutil.copyfile(base / "pki/bundle.pem", case / "pki/bundle.pem")
    with load("release_seerr").source(case, kind) as native:
        connection = {"kind": kind, "url": native.url, "api_key": native.key}
        payload = {**connection, "base": "http://tlrel-l8-tl:8787"}
        original = native.snapshot()
        with app_boot(case, sandbox.IMAGE, role="l8-tl") as (owner, _, image):
            setup(owner)
            initial = owner.post("/api/seerr/preview", connection)
            assert all(not u["imported"] for u in initial["users"])
            result = owner.post("/api/seerr/import", payload)
            remote_users = {r["id"] for r in original["users"]}
            assert {r["user"] for r in result["invited"]} == remote_users
            before = members(owner)
            assert len(before) == len(remote_users) == 3
            pending = {r["id"] for r in original["requests"] if r["state"] == "pending"}
            assert {r["request"] for r in result["requests"]} == pending
            assert all(r["result"] == "request" for r in result["requests"])
            requested = saved_requests(case)
            assert {r["film"] for r in requested.values()} == (
                {"tmdb-603", "tv-1396:1"} if kind == "seerr" else {"tmdb-603"}
            )
            assert len(requested) == len(pending)
            snapshot(proof / "01-import.json", original, before, requested)
            alice = next(m for m in before.values() if m["name"].lower() == "alice")
            edit = {k: alice[k] for k in ("login", "permissions", "caps")}
            edit.update(name="Camille local", caps={**alice["caps"], "requests_per_week": 3})
            owner.post("/api/members/" + alice["id"], edit)
            film = next(r for r in requested.values() if r["film"] == "tmdb-603")
            assert film["account"] == alice["id"] and film["state"] == "pending"
            note = "Décision locale après le premier import."
            owner.post(f"/api/requests/{film['id']}/refuse", {"note": note})
            kept = saved_requests(case)
            assert kept[film["id"]]["state"] == "refused" and kept[film["id"]]["answer"] == note
        # Both sources make further changes while TorrentLinker is stopped.
        changed = native.stage2()
        assert next(r for r in changed["requests"] if r["tmdb"] == "603")["state"] != "pending"
        with app_boot(case, image, role="l8-tl") as (owner, url, restarted):
            assert restarted == image
            preview = owner.post("/api/seerr/preview", connection)
            (newcomer,) = [u for u in preview["users"] if not u["imported"]]
            assert newcomer["name"].lower() == "dana"
            updated = next(u for u in preview["users"] if u["name"].lower() == "alice upstream")
            assert updated["imported"]
            if kind == "seerr":
                assert updated["requests_per_week"] == 9

            def ready(page):
                panel = page.frame_locator("#settings-frame")
                panel.get_by_role("tab", name="Imports", exact=True).click()
                panel.get_by_role("tab", name="Seerr / Ombi", exact=True).click()
                panel.get_by_role("button", name="Importer depuis Seerr / Ombi").click()
                dialog = panel.get_by_role("dialog")
                dialog.locator("select").first.select_option(kind)
                dialog.get_by_label("Adresse").fill(native.url)
                dialog.get_by_label("Clé API").fill(native.key)
                dialog.get_by_role("button", name="Lire").click()
                selected = dialog.get_by_role("checkbox", name=newcomer["name"], exact=True)
                selected.wait_for()
                assert selected.is_checked()
                assert dialog.get_by_role(
                    "checkbox", name=updated["name"], exact=True
                ).is_disabled()

            release_screen(url, ENV["TL_REL_PASSWORD"], proof / "02-apercu.png", "setup", ready)
            again = owner.post("/api/seerr/import", payload)
            (invited,) = again["invited"]
            assert invited["user"] == newcomer["id"]
            (added,) = again["requests"]
            assert added["tmdb_id"] == "680" and added["result"] == "request"
            (new_id,) = added["requests"]
            current = members(owner)
            assert current.keys() == before.keys() | {invited["account"]}
            assert current[alice["id"]]["name"] == "Camille local"
            assert current[alice["id"]]["caps"]["requests_per_week"] == 3
            after = saved_requests(case)
            assert after.keys() == kept.keys() | {new_id}
            assert all(after[k] == v for k, v in kept.items())
            assert (after[new_id]["account"], after[new_id]["state"]) == (
                invited["account"],
                "pending",
            )
            assert after[new_id]["film"] == "tmdb-680"
            repeat = owner.post("/api/seerr/import", payload)
            assert repeat["invited"] == repeat["requests"] == []
            assert saved_requests(case) == after and members(owner) == current
            assert native.snapshot() == changed
            snapshot(proof / "03-repeat.json", changed, current, after)
