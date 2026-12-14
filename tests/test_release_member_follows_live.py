"""L6: two Members share each real episode and their Approver releases an over-quota send."""

from __future__ import annotations

import secrets
from contextlib import ExitStack

import httpx
import pytest

from tests.release_evidence import release_screen
from tests.release_members import member_case  # noqa: F401
from tests.test_release_completion_live import start_seeding
from tests.test_release_indexers_live import record
from tests.test_release_live import ENV, LIVE, sandbox, torrents, until
from tests.test_release_sonarr_live import metainfo_reads

pytestmark = pytest.mark.skipif(not LIVE, reason="requires the isolated release sandbox")


def account(stack, case, name, permissions, cap=None):
    password = secrets.token_urlsafe(24)
    case.owner.post(
        "/api/members",
        {
            "name": name,
            "login": name.lower(),
            "permissions": permissions,
            "password": password,
            "caps": {"bytes_per_week": cap},
        },
    )
    client = stack.enter_context(
        httpx.Client(
            base_url=case.url, trust_env=False, timeout=60, headers={"X-TorrentLinker": "1"}
        )
    )
    assert client.post("/api/login", json={"login": name.lower(), "password": password}).is_success
    return client


def charges(member):
    response = member.get("/api/requests")
    response.raise_for_status()
    found = response.json()
    rows = [r for r in found["requests"] if r["origin"] == "follow"]
    assert all(not {"infohash", "release", "quoted", "chosen_size"} & r.keys() for r in rows)
    return {r["id"]: {"title": r["title"], "bytes": r["size"]} for r in rows}, found["quota"][
        "bytes_left"
    ]


def native_rows(case):
    return {
        r["hashString"]: r
        for r in torrents(
            case.native,
            "downloadDir",
            "files",
            "totalSize",
            "downloadedEver",
            "percentDone",
            "leftUntilDone",
        )
    }


def received(case, release):
    def completed():
        row = native_rows(case).get(release["infohash"])
        return (
            row
            if row and row["percentDone"] == 1 and row["downloadedEver"] >= row["totalSize"]
            else None
        )

    row = until(completed, "Transmission did not receive the complete generated episode", 240)
    assert row["downloadDir"] == "/downloads/complete"
    paths = {}
    for item in row["files"]:
        path = (case.case / "data/complete" / item["name"]).resolve()
        assert path.is_relative_to(case.case / "data/complete")
        assert item["bytesCompleted"] == item["length"] == path.stat().st_size
        paths[item["name"]] = item["length"]
    assert sum(paths.values()) == row["totalSize"] == release["size"] > 0
    return {"size": row["totalSize"], "received_bytes": row["downloadedEver"], "files": paths}


def test_shared_follow_holds_the_second_episode_until_approval(member_case):  # noqa: F811
    case = member_case
    first, second = case.episodes
    title, tmdb = case.series["title"], case.series["id"]
    members = ("Alice", "Bruno")
    caps = {"Alice": (first["size"] + 1) // 2, "Bruno": first["size"] + second["size"]}
    with ExitStack() as stack:
        people = {n: account(stack, case, n, ["request", "series"], caps[n]) for n in members}
        approver = account(stack, case, "Camille", ["approve"])
        for name, person in people.items():
            reply = person.post(
                "/api/member-follows",
                json={"tmdb_id": tmdb, "seasons": [first["season"]], "episodes": True},
            )
            reply.raise_for_status()
            assert reply.json()["state"] == "pending" and reply.json()["title"] == title
            assert charges(person) == ({}, caps[name])
        route = "/api/member-follows/review"
        review = approver.get(route)
        review.raise_for_status()
        pending = review.json()["follows"]
        assert {r["member"] for r in pending} == set(members) and len(pending) == 2
        for row in pending:
            assert row["tmdb"] == tmdb and row["state"] == "pending" and row["episodes"]
            reply = approver.post(f"/api/member-follows/{row['id']}/approve", json={})
            reply.raise_for_status()
            assert reply.json()["state"] == "active"
        [series] = [
            r for r in case.owner.get("/api/follows/series")["follows"] if r["tmdb"] == tmdb
        ]
        search = f"/api/follows/series/{series['id']}/search"
        assert not native_rows(case)
        assert all(charges(person)[0] == {} for person in people.values())

        def ledger(count):
            def observed():
                result = {name: charges(person) for name, person in people.items()}
                return result if all(len(rows) == count for rows, _ in result.values()) else None

            return until(observed, f"Both Members did not receive {count} episode charges", 60)

        def release_shares(release, actual, rows):
            label = f"{title} · S{release['season']:02d}E{release['episode']:02d}"
            shares = {}
            for name, (entries, left) in rows.items():
                [charge] = [r for r in entries.values() if r["title"] == label]
                shares[name] = charge["bytes"]
                assert left == max(0, caps[name] - sum(r["bytes"] for r in entries.values()))
            assert max(shares.values()) - min(shares.values()) <= 1
            return {**actual, "member_bytes": shares, "charged_total": sum(shares.values())}

        first_hash = first["infohash"]
        assert sandbox.rpc(case.seeder, "torrent-stop", ids=[first_hash])["result"] == "success"
        until(
            lambda: any(
                t["hashString"] == first_hash and t["status"] == 0
                for t in torrents(case.seeder, "status")
            ),
            "The episode seeder did not stop",
        )
        case.stage([first])
        case.owner.post(search)
        sent_rows = ledger(1)
        queued = until(lambda: native_rows(case).get(first_hash), "First episode was never sent")
        assert queued["downloadedEver"] == 0 and queued["percentDone"] == 0
        record(case.proof, "charged-at-send", {"charges": sent_rows, "transferred_bytes": 0})
        start_seeding(case.seeder, [first_hash])
        first_actual = received(case, first)
        assert set(native_rows(case)) == {first["infohash"]}
        first_rows = ledger(1)
        assert first_rows == sent_rows
        first_bill = release_shares(first, first_actual, first_rows)
        record(case.proof, "first-episode", first_bill)

        case.stage([first, second])
        target = f"s{second['season']}e{second['episode']}"

        def waiting():
            case.owner.post(search)
            result = approver.get(route)
            result.raise_for_status()
            return next((r for r in result.json()["waiting"] if r["target"] == target), None)

        held = until(waiting, "The second episode did not wait for quota approval", 120)
        assert held["series_id"] == series["id"] and held["size"] == second["size"]
        assert set(held["members"]) == set(members)
        send = f"/api/member-follows/series/{series['id']}/send"
        for person in people.values():
            mine = person.get("/api/member-follows")
            mine.raise_for_status()
            [follow] = mine.json()["follows"]
            assert follow["waiting_for_approver"] == 1 and second["name"] not in mine.text
            assert person.post(send, json={"target": target}).status_code == 403
        assert set(native_rows(case)) == {first["infohash"]} and ledger(1) == first_rows
        assert metainfo_reads(case.case, second["infohash"]) == 0
        record(
            case.proof,
            "held-episode",
            {
                "episode": target,
                "release_bytes": held["size"],
                "members": held["members"],
                "first_episode_charges": first_rows,
            },
        )

        def visible(page):
            section = page.locator("#view-requests .request-follows")
            section.get_by_role("button", name="Envoyer quand même").wait_for()
            section.scroll_into_view_if_needed()

        release_screen(
            case.url, ENV["TL_REL_PASSWORD"], case.proof / "quota-atteint.png", "requests", visible
        )

        sent = approver.post(send, json={"target": target})
        sent.raise_for_status()
        assert sent.json()["sent"] and sent.json()["target"] == target
        second_actual = received(case, second)
        assert set(native_rows(case)) == {first["infohash"], second["infohash"]}
        both = ledger(2)
        second_bill = release_shares(second, second_actual, both)
        case.stage([first, second])
        case.owner.post(search)
        assert ledger(2) == both and approver.get(route).json()["waiting"] == []
        assert set(native_rows(case)) == {first["infohash"], second["infohash"]}
        assert [metainfo_reads(case.case, r["infohash"]) for r in (first, second)] == [1, 1]
        record(case.proof, "approved-episode", second_bill)
        for bill in (first_bill, second_bill):
            assert bill["charged_total"] == bill["size"], bill
