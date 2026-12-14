"""L14: native receivers get their selected notifications once, including after an outage."""

from __future__ import annotations

import json
import shutil
import sqlite3
import time
from contextlib import closing
from pathlib import Path

import httpx
import pytest

from tests.release_evidence import release_screen
from tests.test_release_live import ENV, LIVE, sandbox, until
from tests.test_release_sandbox import load
from tests.test_release_upgrade_live import app_boot

pytestmark = pytest.mark.skipif(not LIVE, reason="requires the isolated release sandbox")

CATEGORIES = {"ntfy": ["downloads"], "gotify": ["requests"], "json": ["downloads", "requests"]}


def pending(case, hook, title):
    path = case / "tl/config/webhooks.sqlite"
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        return [
            dict(row)
            for row in db.execute(
                "SELECT id, created, attempts, next_at, state FROM deliveries "
                "WHERE hook=? AND title=?",
                (hook, title),
            )
        ]


def wish(member, owner, title):
    response = member.post("/api/wishes", json={"title": title, "year": "1926"})
    assert response.status_code == 200 and response.json()["state"] == "pending"
    (notice,) = [r for r in owner.get("/api/notifications")["notices"] if r["title"] == title]
    assert notice["event"] == "new-wish"
    return {"category": "requests", "title": title, "message": notice["state"]}


def read_all(receivers):
    return {fmt: receivers.snapshot(fmt) for fmt in CATEGORIES}


def test_selected_categories_survive_receiver_outage_and_app_restart(tmp_path):
    from tests.release_download_notice import completed_film_notice

    base = Path(ENV["TL_REL_DATA"]).resolve()
    case = base / "scenarios" / tmp_path.parent.name
    case.mkdir()
    proof = Path(ENV["TL_REL_EVIDENCE"]) / "webhooks" / case.name
    proof.mkdir(parents=True)
    sandbox.prepare(case)
    shutil.copyfile(base / "pki/bundle.pem", case / "pki/bundle.pem")
    with load("release_receivers").receivers(case) as receivers:
        with app_boot(case, sandbox.IMAGE, role="l14-tl") as (owner, url, image):
            hooks = {}
            for fmt, categories in CATEGORIES.items():
                hook = owner.post(
                    "/api/webhooks",
                    {
                        "name": fmt,
                        "format": fmt,
                        "url": receivers.url(fmt),
                        "categories": categories,
                    },
                )
                assert hook["url"].endswith("/…") and hook["categories"] == categories
                hooks[fmt] = hook["id"]
            assert read_all(receivers) == {fmt: [] for fmt in CATEGORIES}
            owner.post(
                "/api/members",
                {
                    "name": "Camille",
                    "login": "camille",
                    "password": "sandbox-member-password",
                    "permissions": ["films", "wish"],
                },
            )
            with httpx.Client(
                base_url=url, trust_env=False, headers={"X-TorrentLinker": "1"}
            ) as member:
                response = member.post(
                    "/api/login", json={"login": "camille", "password": "sandbox-member-password"}
                )
                assert response.is_success
                first = wish(member, owner, "Le phare en hiver")
                until(
                    lambda: len(receivers.snapshot("gotify")) == 1,
                    "The first wish did not reach Gotify",
                )
                prior = read_all(receivers)
                stopped = receivers.stop_gotify()
                second = wish(member, owner, "Le bateau du matin")
                until(
                    lambda: len(receivers.snapshot("json")) == 2,
                    "The healthy JSON receiver missed the wish",
                )

                def attempt(number):
                    rows = pending(case, hooks["gotify"], second["title"])
                    if rows and rows[0]["attempts"] == number and rows[0]["state"] == "pending":
                        return rows[0]
                    return None

                initial = until(
                    lambda: attempt(1), "No durable retry after the first failed delivery"
                )
                following = until(
                    lambda: attempt(2), "Gotify was not retried during the outage", 105
                )
                assert initial["id"] == following["id"]
                assert initial["next_at"] - initial["created"] >= 30
                assert following["next_at"] - initial["next_at"] >= 60
                assert stopped == receivers.start_gotify()
                until(
                    lambda: len(receivers.snapshot("gotify")) == 2,
                    "Gotify did not receive the waiting wish",
                    110,
                )
                until(
                    lambda: not pending(case, hooks["gotify"], second["title"]),
                    "The delivered event stayed pending",
                )
                (proof / "outage.json").write_text(json.dumps([initial, following], indent=2))
                assert receivers.snapshot("ntfy") == prior["ntfy"] == []
                download = completed_film_notice(case, owner)
                until(
                    lambda: (
                        len(receivers.snapshot("ntfy")) == 1
                        and len(receivers.snapshot("json")) == 3
                    ),
                    "The chosen receivers did not receive the completed film",
                )
            final = read_all(receivers)
            # Gotify returns newest messages first. A native ID identifies the same receipt
            # across a restart, independently of its position in that response.
            gotify = {r["id"]: r for r in final["gotify"]}
            (original,) = prior["gotify"]
            assert len(gotify) == len(final["gotify"]) == 2
            assert gotify[original["id"]] == original
            assert {(r["title"], r["message"], r["priority"]) for r in gotify.values()} == {
                (w["title"], w["message"], 5) for w in (first, second)
            }
            (native,) = final["ntfy"]
            assert (native["title"], native["message"], native["tags"]) == (
                download["title"],
                download["message"],
                ["downloads"],
            )
            assert [{k: r[k] for k in ("category", "title", "message")} for r in final["json"]] == [
                first,
                second,
                download,
            ]
            assert owner.get("/api/webhooks/failures")["failures"] == []

            def shown(page):
                panel = page.frame_locator("#settings-frame")
                panel.get_by_role("button", name="Notifications", exact=True).click()
                card = panel.locator("#webhooks-card")
                card.locator(".hook-row").nth(2).wait_for()
                assert card.locator(".hook-row").count() == 3
                assert all(t.endswith("/…") for t in card.locator(".hook-url").all_text_contents())

            release_screen(url, ENV["TL_REL_PASSWORD"], proof / "canaux.png", "setup", shown)
        with app_boot(case, image, role="l14-tl") as (owner, _, _):
            assert owner.get("/api/webhooks/failures")["failures"] == []
            assert {
                h["format"]: h["categories"] for h in owner.get("/api/webhooks")["webhooks"]
            } == CATEGORIES
            owner.get("/api/notifications")
            # Give the restored worker a full polling interval to replay any persisted jobs.
            time.sleep(16)
            assert read_all(receivers) == final
        shutil.copyfile(case / "evidence/download.json", proof / "download.json")
        (proof / "receipts.json").write_text(
            json.dumps(
                {
                    "image": image,
                    "receivers": final,
                    "outage_attempts": [initial, following],
                },
                indent=2,
            )
        )
