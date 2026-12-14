"""L6: an Approver checks physical disk space, tracker margin and weekly Member quota."""

from __future__ import annotations

import hashlib
import json
import os
import time

import pytest

from tests.release_request_films import (
    FILM_ID,
    account_page,
    catalogue_index,
    prepare_request_films,
    stage_request_films,
)
from tests.release_request_profile import DOWNLOADED, GIB, UPLOADED, profile_reads, set_profile
from tests.shell_support import shell_navigate
from tests.test_release_live import LIVE
from torrentlinker.profile import FRESH_FOR

pytest_plugins = ["tests.release_members"]
pytestmark = pytest.mark.skipif(
    not LIVE or os.getenv("TL_WEB_BROWSER") != "1",
    reason="requires the isolated Chromium release sandbox",
)


def request_storage(house):
    owner = house.owner
    route = "/api/requests/storage-options"
    board = owner.get(route, params={"client_id": house.client})
    (dest,) = board["destinations"]
    if not dest["verified"]:
        owner.post(route + "/verify", {"client_id": house.client, "destination_id": dest["id"]})
    board = owner.get(route, params={"client_id": house.client, "destination_id": dest["id"]})
    (dest,) = board["destinations"]
    (disk,) = board["disks"]
    assert dest["verified"] and dest["id"] == board["selected_id"] and dest["disk_id"] == disk["id"]
    assert dest["local_path"] == "/data/complete" and dest["client_path"] == "/downloads/complete"
    paths = {"/data/complete", "/data/TV", "/data/Movies"}
    assert set(disk["folders"]) == paths
    local = house.case / "data"
    assert len({(local / p.rsplit("/", 1)[-1]).stat().st_dev for p in paths}) == 1
    measured = os.statvfs(local)
    assert disk["source"] == "mounted-filesystem" and not disk["stale"]
    assert time.time() - 30 < disk["measured_at"] <= time.time()
    assert board["total_bytes"] == disk["total_bytes"] == measured.f_blocks * measured.f_frsize
    assert abs(measured.f_bavail * measured.f_frsize - disk["free_bytes"]) < 128 * 1024**2
    assert 0 < disk["margin_bytes"] < disk["free_bytes"] and disk["reserved_bytes"] == 0
    assert board["available_bytes"] == disk["free_bytes"] - disk["margin_bytes"]
    return board


@pytest.mark.parametrize("member_case", [prepare_request_films], indirect=True)
def test_approver_distinguishes_disk_member_quota_and_tracker_debit(member_case):
    from playwright.sync_api import expect, sync_playwright

    house = member_case
    rows = stage_request_films(house)
    film = rows["catalogue"]
    catalogue_index(house, film)
    storage = request_storage(house)
    # This remote search result advertises more bytes than the destination holds. The
    # Approver previews it only; the household never sends or allocates this payload.
    large = {
        **rows["live"],
        "name": "Nosferatu.1922.MULTi.2160p.DISK-PREVIEW-L6",
        "size": storage["total_bytes"] + GIB,
        "infohash": hashlib.sha1(b"household-capacity-preview", usedforsecurity=False).hexdigest(),
    }
    house.stage([rows["live"], rows["pack"], large])

    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        try:
            member = account_page(browser, house, "rachel", ["films", "request"])
            offered = member.request.post(
                "/api/requests/title",
                data={"type": "movie", "tmdb_id": FILM_ID},
                headers={"X-TorrentLinker": "1"},
            )
            assert offered.ok, offered.text()
            (request,) = offered.json()["requests"]
            member.context.close()
            page = account_page(browser, house, "claude", ["films", "approve"])
            review_route = "/api/requests/review?client_id=" + house.client

            def review():
                response = page.request.get(review_route)
                assert response.ok, response.text()
                return response.json()

            identifier = next(r["id"] for r in review()["members"] if r["name"] == "Rachel")
            cap_body = {"name": "Rachel", "login": "rachel", "permissions": ["films", "request"]}
            metrics = []

            def budgets(label, uploaded, downloaded, *, cap, free=False, silver=False):
                house.owner.post(
                    "/api/members/" + identifier, {**cap_body, "caps": {"bytes_per_week": cap}}
                )
                set_profile(
                    house.case, uploaded=uploaded, downloaded=downloaded, free=free, silver=silver
                )
                current = review()["margin"]
                expected = (uploaded, downloaded, free, silver)
                observed = tuple(
                    current[k] for k in ("uploaded", "downloaded", "freeleech", "silverleech")
                )
                if observed != expected:
                    # Each successful account reading is cached for 30 seconds. Wait for the
                    # actual tracker receipt to age out before asking for the next measurement.
                    receipts = [
                        r["time"]
                        for r in profile_reads(house.case)
                        if r["path"] == "/api/user/profile" and r["status"] == 200
                    ]
                    if receipts:
                        time.sleep(
                            max(0, min(FRESH_FOR + 1, receipts[-1] + FRESH_FOR + 0.3 - time.time()))
                        )
                    house.owner.post("/api/zen/profile/refresh")
                board = review()
                margin = board["margin"]
                counted = max(0, uploaded * 5 // 4 - downloaded)
                assert (margin["uploaded"], margin["downloaded"], margin["counted_margin"]) == (
                    uploaded,
                    downloaded,
                    counted,
                ), margin
                assert (
                    not margin["stale"]
                    and margin["downloading"] == 0
                    and not margin["unavailable_clients"]
                )
                assert margin["capacity"] == counted * (2 if silver else 1)
                assert margin["account_rate"] == (0 if free else 0.5 if silver else 1)
                (entry,) = board["requests"]
                assert entry["id"] == request["id"] and entry["state"] == "pending"
                choices = {r["hash"]: r for r in entry["releases"]}
                assert choices[film["infohash"]]["tracker"] == "c411"
                assert choices[film["infohash"]]["size"] == film["size"]
                assert choices[large["infohash"]]["tracker"] != "c411"
                assert choices[large["infohash"]]["size"] == large["size"]
                person = next(r for r in board["members"] if r["id"] == identifier)
                assert person["bytes_limit"] == cap and person["pending"] == 1
                metrics.append(
                    {
                        "stage": label,
                        "counted_margin": counted,
                        "raw_capacity": margin["capacity"],
                        "account_rate": margin["account_rate"],
                        "quota": cap,
                        "reserved": person["bytes_used"],
                    }
                )
                page.reload()
                shell_navigate(page, "requests")

            def selection(release, warning):
                panel = page.locator(".request-inspector")
                row = (
                    panel.locator(".request-comparison")
                    .get_by_role("row")
                    .filter(has_text=release["name"])
                )
                row.get_by_role("radio").check()
                impact = panel.locator(".request-impact")
                expect(impact).to_contain_text("Disponible à destination")
                warnings = impact.locator(".request-warning")
                expect(warnings).to_have_count(1 if warning else 0)
                if warning:
                    expect(warnings).to_contain_text(warning)

            budgets("disk", UPLOADED, DOWNLOADED, cap=None)
            selection(large, "Disponible à destination")
            selection(film, None)
            budgets("member", UPLOADED, DOWNLOADED, cap=1)
            selection(film, "Quota hebdomadaire dépassé")
            budgets("tracker", film["size"] * 4, film["size"] * 5, cap=None)
            selection(film, "Marge C411")
            page.screenshot(path=str(house.proof / "capacity-tracker.png"), full_page=True)
            budgets("freeleech", film["size"] * 4, film["size"] * 5, cap=None, free=True)
            selection(film, None)
            budgets(
                "silver",
                film["size"] * 4,
                film["size"] * 5 - (film["size"] + 1) // 2,
                cap=None,
                silver=True,
            )
            selection(film, None)
            assert all(r["state"] == "pending" for r in review()["requests"])
            reports = profile_reads(house.case)
            assert (
                sum(r["path"] == "/api/user/profile" and r["status"] == 200 for r in reports) >= 4
            )
            (house.proof / "capacity.json").write_text(
                json.dumps(
                    {
                        "disk": storage,
                        "profile_reads": reports,
                        "budgets": metrics,
                        "selected_bytes": film["size"],
                        "preview_only_bytes": large["size"],
                    },
                    indent=2,
                )
            )
        finally:
            browser.close()
