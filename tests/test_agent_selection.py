import json
from dataclasses import replace
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from tests.test_agent_access import call, rpc
from tests.test_web_jobs import Client, finished, login
from torrentlinker.domain import Torrent
from torrentlinker.web.app import create_app


class SelectionClient(Client):
    def __init__(self, torrents):
        super().__init__()
        self.release.set()
        self.items = torrents

    def torrents(self, **kwargs):
        return self.items

    def torrent(self, hash, **kwargs):
        return next((t for t in self.items if t.hash == hash), None)


def book(number, size, **kwargs):
    return Torrent(
        f"{number:040x}",
        f"Book {number}",
        Path("/media"),
        size=size,
        state=kwargs.pop("state", "uploading"),
        tracker=kwargs.pop("tracker", "https://c411.org/announce/private"),
        swarm_seeders=kwargs.pop("swarm_seeders", 1000),
        category=kwargs.pop("category", "Ebook/Livres"),
        **kwargs,
    )


def connect(browser, **kwargs):
    login(browser)
    browser.post("/api/setup/client", json={"client": "deluge", "host": "https://box.example"})
    grant = browser.post(
        "/api/agents", json={"name": "Selector", "clients": ["default"], **kwargs}
    ).json()
    browser.put("/api/agents", json={"enabled": True})
    return grant["token"]


def select(browser, token, **criteria):
    response = call(
        browser,
        token,
        "select_torrents",
        {"request_id": "select-books", "client_id": "default", "criteria": criteria},
    )
    assert not response.get("isError"), response
    submitted = response["structuredContent"]
    assert "job_id" in submitted, submitted
    assert finished(browser, submitted["job_id"])["status"] == "completed"
    return submitted["job_id"]


def test_unknown_selection_arguments_fail_before_default_scope_is_used(tmp_path):
    client = SelectionClient([book(1, 3000), book(9, 100)])
    with TestClient(
        create_app(tmp_path, password="test-password-long", connector=lambda *args: client)
    ) as browser:
        token = connect(browser)
        tools = rpc(browser, token, "tools/list").json()["result"]["tools"]
        schema = next(t["inputSchema"] for t in tools if t["name"] == "select_torrents")
        assert schema["additionalProperties"] is False
        before = browser.get("/api/agents").json()["proposals"]
        result = call(
            browser,
            token,
            "select_torrents",
            {
                "request_id": "wrong-field",
                "client_id": "default",
                "selection": {"count": 1, "ranking": "largest_size"},
            },
        )
        assert result.get("isError"), result
        assert "selection" in result["content"][0]["text"]
        assert browser.get("/api/agents").json()["proposals"] == before
        assert client.paused == []
        identifier = select(browser, token, count=1, ranking="largest_size")
        saved = finished(browser, identifier)["result"]
        assert saved["selected_count"] == 1
        assert saved["rows"][0]["hash"] == "0" * 39 + "1"


def test_mcp_selects_exactly_1000_across_the_entire_client_not_one_page(tmp_path):
    client = SelectionClient(
        [book(i, i * 1024**2) for i in range(1, 1006)]
        + [book(2000, 10 * 1024**3, seeding_time=365 * 86400)]
        + [book(2001, 20 * 1024**3, category="Films")]
        + [book(2002, 30 * 1024**3, state="pausedUP")]
        + [book(2003, 40 * 1024**3, tags=frozenset({"torrentlinker:verifying"}))]
    )
    with TestClient(
        create_app(tmp_path, password="test-password-long", connector=lambda *args: client)
    ) as browser:
        token = connect(browser, mode="execute", permissions=["controls"])
        names = {t["name"] for t in rpc(browser, token, "tools/list").json()["result"]["tools"]}
        assert "select_torrents" in names
        selection_id = select(browser, token, category="Ebook", count=1000)
        preview = call(browser, token, "job_status", {"job_id": selection_id})["structuredContent"][
            "result"
        ]
        assert preview["selected_count"] == 1000
        assert preview["eligible_count"] == 1006
        assert preview["shortfall"] == 0
        assert preview["total_size_bytes"] == 530055168000
        assert len(preview["rows"]) == 50
        assert preview["rows"][0]["hash"] == f"{1005:040x}"
        last = call(
            browser, token, "job_status", {"job_id": selection_id, "offset": 999, "limit": 1}
        )["structuredContent"]["result"]
        assert last["rows"][0]["hash"] == f"{6:040x}"
        assert client.paused == []
        action = call(
            browser,
            token,
            "manage_selection",
            {"request_id": "pause-1000", "selection_id": selection_id, "action": "pause"},
        )["structuredContent"]
        assert finished(browser, action["job_id"], timeout=30)["status"] == "completed"
        assert len(client.paused) == len(set(client.paused)) == 1000
        assert f"{5:040x}" not in client.paused
        assert f"{2000:040x}" not in client.paused


def test_global_selection_can_exceed_one_thousand_without_model_batching(tmp_path):
    client = SelectionClient([book(i, i * 1024) for i in range(1, 1202)])
    with TestClient(
        create_app(tmp_path, password="test-password-long", connector=lambda *args: client)
    ) as browser:
        token = connect(browser, mode="execute", permissions=["controls"])
        selected = call(
            browser,
            token,
            "select_torrents",
            {
                "request_id": "global-1100",
                "client_ids": ["default"],
                "count_scope": "global",
                "criteria": {
                    "category": "Ebook",
                    "ranking": "largest_size",
                    "count": 1100,
                },
            },
        )["structuredContent"]
        result = finished(browser, selected["job_id"])["result"]
        assert result["selected_count"] == 1100
        assert result["unique_hash_count"] == 1100
        assert result["requested_count"] == 1100
        compared = call(
            browser,
            token,
            "compare_clients",
            {
                "selection_id": selected["job_id"],
                "offset": 1099,
                "limit": 1,
            },
        )["structuredContent"]
        assert len(compared["rows"]) == 1
        assert compared["has_more"] is False
        assert compared["counts_by_client"]["default"]["actively_seeding"] == 1100
        assert compared["single_client_hash_count"] == 1100
        saved = call(
            browser,
            token,
            "create_torrent_list",
            {
                "request_id": "save-global-1100",
                "client_id": "default",
                "name": "Single client global",
                "selection_id": selected["job_id"],
            },
        )["structuredContent"]
        assert saved["torrent_instance_count"] == 1100
        action = call(
            browser,
            token,
            "manage_selection",
            {
                "request_id": "pause-global-1100",
                "selection_id": selected["job_id"],
                "action": "pause",
            },
        )["structuredContent"]
        outcome = finished(browser, action["job_id"], timeout=30)["result"]
        assert outcome["outcomes"] == {"sent": 1100}
        assert len(client.paused) == 1100


def test_multi_client_selection_keeps_same_hash_as_two_instances(tmp_path):
    first = SelectionClient([book(1, 1024), book(2, 2048)])
    second = SelectionClient([book(1, 1024), book(3, 4096)])
    clients = {"https://box.example": first, "https://nas.example": second}
    with TestClient(
        create_app(
            tmp_path, password="test-password-long", connector=lambda _, host, *args: clients[host]
        )
    ) as browser:
        login(browser)
        browser.post("/api/setup/client", json={"client": "deluge", "host": "https://box.example"})
        added = browser.post(
            "/api/clients", json={"name": "NAS", "client": "deluge", "host": "https://nas.example"}
        )
        assert added.status_code == 200, added.text
        nas = added.json()["client_id"]
        grant = browser.post(
            "/api/agents",
            json={
                "name": "Selector",
                "clients": ["default", nas],
                "mode": "execute",
                "permissions": ["controls"],
            },
        ).json()
        browser.put("/api/agents", json={"enabled": True})
        response = call(
            browser,
            grant["token"],
            "select_torrents",
            {
                "request_id": "both",
                "client_ids": ["default", nas],
                "criteria": {"category": "Ebook", "ranking": "largest_size", "count": 4},
                "count_scope": "global",
            },
        )["structuredContent"]
        result = finished(browser, response["job_id"])["result"]
        assert result["selected_count"] == 4
        assert {(r["client_id"], r["hash"]) for r in result["rows"]} == {
            ("default", f"{1:040x}"),
            ("default", f"{2:040x}"),
            (nas, f"{1:040x}"),
            (nas, f"{3:040x}"),
        }
        assert result["unique_hash_count"] == 3
        action = call(
            browser,
            grant["token"],
            "manage_selection",
            {
                "request_id": "pause-both",
                "selection_id": response["job_id"],
                "action": "pause",
            },
        )["structuredContent"]
        completed = finished(browser, action["job_id"])["result"]
        assert completed["outcomes"] == {"sent": 4}
        assert sorted(first.paused) == [f"{1:040x}", f"{2:040x}"]
        assert sorted(second.paused) == [f"{1:040x}", f"{3:040x}"]
        repeated = call(
            browser,
            grant["token"],
            "manage_selection",
            {
                "request_id": "pause-both-again",
                "selection_id": response["job_id"],
                "action": "pause",
            },
        )["structuredContent"]
        assert finished(browser, repeated["job_id"])["result"]["outcomes"] == {"already_sent": 4}
        assert len(first.paused) == len(second.paused) == 2
        comparison = call(
            browser,
            grant["token"],
            "compare_clients",
            {
                "selection_id": response["job_id"],
            },
        )["structuredContent"]
        assert comparison["complete"] is True
        assert comparison["shared_hash_count"] == 1
        assert comparison["single_client_hash_count"] == 2
        only_nas = next(row for row in comparison["rows"] if row["hash"] == f"{3:040x}")
        assert only_nas["clients"] == {"default": "absent", nas: "actively_seeding"}
        legacy = select(browser, grant["token"], category="Ebook", ranking="largest_size", count=1)
        narrowed = call(
            browser,
            grant["token"],
            "refine_selection",
            {
                "request_id": "subtract-legacy",
                "selection_id": response["job_id"],
                "exclude_selection_id": legacy,
            },
        )["structuredContent"]
        narrowed_result = finished(browser, narrowed["job_id"])["result"]
        assert narrowed_result["selected_count"] == 3
        assert narrowed_result["requested_count"] == 3
        assert narrowed_result["shortfall"] == 0
        assert narrowed_result["estimated_zen_per_day"] == sum(
            r["zen"] for r in narrowed_result["rows"] if r["zen"] is not None
        )
        refined = call(
            browser,
            grant["token"],
            "refine_selection",
            {
                "request_id": "without-nas-only",
                "selection_id": response["job_id"],
                "exclude_only_on_client_id": nas,
            },
        )["structuredContent"]
        filtered = finished(browser, refined["job_id"])["result"]
        assert filtered["selected_count"] == 3
        saved = call(
            browser,
            grant["token"],
            "create_torrent_list",
            {
                "request_id": "save-both",
                "client_id": "all",
                "name": "Across clients",
                "selection_id": refined["job_id"],
            },
        )["structuredContent"]
        assert saved["torrent_instance_count"] == 3
        assert saved["unique_hash_count"] == 2
        durable_comparison = call(
            browser,
            grant["token"],
            "compare_torrent_list_client",
            {"list_id": saved["id"], "expected_revision": 1},
        )["structuredContent"]
        assert durable_comparison["groups"]["actively_seeding"]["count"] == 3
        assert {(row["client_id"], row["hash"]) for row in durable_comparison["rows"]} == {
            ("default", f"{1:040x}"),
            (nas, f"{1:040x}"),
            ("default", f"{2:040x}"),
        }
        materialized = call(
            browser,
            grant["token"],
            "select_torrent_list",
            {
                "request_id": "materialize-both",
                "list_id": saved["id"],
                "expected_revision": 1,
                "source": "clients",
            },
        )["structuredContent"]
        assert materialized["selected_count"] == 3
    with TestClient(
        create_app(
            tmp_path, password="test-password-long", connector=lambda _, host, *args: clients[host]
        )
    ) as browser:
        lists = call(
            browser,
            grant["token"],
            "list_torrent_lists",
            {
                "client_id": "all",
            },
        )["structuredContent"]
        assert lists["total"] == 1
        assert lists["lists"][0]["torrent_instance_count"] == 3
        restored = call(
            browser,
            grant["token"],
            "select_torrent_list",
            {
                "request_id": "after-restart",
                "list_id": saved["id"],
                "expected_revision": 1,
                "source": "clients",
            },
        )["structuredContent"]
        assert restored["selected_count"] == 3


def test_multi_client_count_scope_and_unavailable_client_are_explicit(tmp_path):
    class Disconnectable(SelectionClient):
        online = True

        def torrents(self, **kwargs):
            if not self.online:
                raise ConnectionError("Offline")
            return super().torrents(**kwargs)

    first = SelectionClient([book(1, 1024), book(2, 2048)])
    second = Disconnectable([book(3, 4096)])
    clients = {"https://box.example": first, "https://nas.example": second}
    with TestClient(
        create_app(
            tmp_path, password="test-password-long", connector=lambda _, host, *args: clients[host]
        )
    ) as browser:
        login(browser)
        browser.post("/api/setup/client", json={"client": "deluge", "host": "https://box.example"})
        nas = browser.post(
            "/api/clients",
            json={
                "name": "NAS",
                "client": "deluge",
                "host": "https://nas.example",
            },
        ).json()["client_id"]
        grant = browser.post(
            "/api/agents",
            json={
                "name": "Both",
                "clients": ["default", nas],
                "mode": "execute",
                "permissions": ["controls"],
            },
        ).json()
        default_only = browser.post(
            "/api/agents",
            json={
                "name": "Default",
                "clients": ["default"],
            },
        ).json()
        browser.put("/api/agents", json={"enabled": True})
        params = {
            "client_ids": ["default", nas],
            "criteria": {
                "category": "Ebook",
                "ranking": "largest_size",
                "count": 1,
            },
        }
        denied = call(
            browser,
            default_only["token"],
            "select_torrents",
            {
                "request_id": "denied",
                **params,
            },
        )["structuredContent"]
        assert "error" in denied
        global_job = call(
            browser,
            grant["token"],
            "select_torrents",
            {
                "request_id": "global",
                **params,
            },
        )["structuredContent"]
        global_result = finished(browser, global_job["job_id"])["result"]
        assert global_result["selected_count"] == 1
        assert global_result["rows"][0]["client_id"] == nas
        each_job = call(
            browser,
            grant["token"],
            "select_torrents",
            {
                "request_id": "each",
                **params,
                "count_scope": "per_client",
            },
        )["structuredContent"]
        each_result = finished(browser, each_job["job_id"])["result"]
        assert each_result["selected_count"] == 2
        assert each_result["requested_count"] == 2
        refined = call(
            browser,
            grant["token"],
            "refine_selection",
            {
                "request_id": "exclude-nas-only",
                "selection_id": each_job["job_id"],
                "exclude_only_on_client_id": nas,
            },
        )["structuredContent"]
        assert finished(browser, refined["job_id"])["result"]["selected_count"] == 1
        exact = call(
            browser,
            grant["token"],
            "manage_selection",
            {
                "request_id": "pause-refined",
                "selection_id": refined["job_id"],
                "action": "pause",
            },
        )["structuredContent"]
        assert finished(browser, exact["job_id"])["result"]["outcomes"] == {"sent": 1}
        assert first.paused == [f"{2:040x}"]
        assert second.paused == []
        wrong_scope = call(
            browser,
            grant["token"],
            "create_torrent_list",
            {
                "request_id": "wrong-scope",
                "client_id": "default",
                "name": "Wrong scope",
                "selection_id": each_job["job_id"],
            },
        )["structuredContent"]
        assert "client_id=all" in wrong_scope["error"]
        saved = call(
            browser,
            grant["token"],
            "create_torrent_list",
            {
                "request_id": "durable",
                "client_id": "all",
                "name": "One each",
                "selection_id": each_job["job_id"],
            },
        )["structuredContent"]
        edited = call(
            browser,
            grant["token"],
            "edit_torrent_list",
            {
                "request_id": "edit",
                "list_id": saved["id"],
                "expected_revision": 1,
                "action": "remove",
                "subset": {"query": "Book 2"},
            },
        )["structuredContent"]
        assert edited["revision"] == 2
        stale = call(
            browser,
            grant["token"],
            "edit_torrent_list",
            {
                "request_id": "stale",
                "list_id": saved["id"],
                "expected_revision": 1,
                "action": "clear",
            },
        )["structuredContent"]
        assert "revision changed" in stale["error"]
        second.online = False
        offline_job = call(
            browser,
            grant["token"],
            "select_torrents",
            {
                "request_id": "offline",
                **params,
            },
        )["structuredContent"]
        offline = finished(browser, offline_job["job_id"])["result"]
        assert offline["ranking_complete"] is False
        assert offline["shortfall"] is None
        assert any(not o["available"] for o in offline["observations"])
        compared = call(
            browser,
            grant["token"],
            "compare_clients",
            {
                "selection_id": each_job["job_id"],
            },
        )["structuredContent"]
        assert compared["complete"] is False
        assert compared["shared_hash_count"] is None
        assert compared["counts_by_client"][nas]["unavailable"] == 2
        assert all(row["clients"][nas] == "unavailable" for row in compared["rows"])
        refine = call(
            browser,
            grant["token"],
            "refine_selection",
            {
                "request_id": "offline-refine",
                "selection_id": each_job["job_id"],
                "exclude_only_on_client_id": nas,
            },
        )["structuredContent"]
        assert finished(browser, refine["job_id"])["status"] == "failed"
        blocked = call(
            browser,
            grant["token"],
            "manage_selection",
            {
                "request_id": "offline-pause",
                "selection_id": offline_job["job_id"],
                "action": "pause",
            },
        )["structuredContent"]
        assert "unavailable" in blocked["error"]
        cleared = call(
            browser,
            grant["token"],
            "edit_torrent_list",
            {
                "request_id": "clear-after",
                "list_id": saved["id"],
                "expected_revision": 2,
                "action": "clear",
            },
        )["structuredContent"]
        assert cleared["revision"] == 3
        db = browser.app.state.agent_service.access.db
        grant_fields = {
            "name",
            "clients",
            "mode",
            "permissions",
            "daily_bytes",
            "daily_torrents",
            "reserve_bytes",
        }
        narrowed = {key: value for key, value in grant.items() if key in grant_fields}
        narrowed["clients"] = ["default"]
        with db:
            db.execute("UPDATE grants SET body=? WHERE id=?", (json.dumps(narrowed), grant["id"]))
        current = call(
            browser,
            grant["token"],
            "get_torrent_list",
            {
                "list_id": saved["id"],
                "revision": 3,
            },
        )["structuredContent"]
        assert current["count"] == 0
        older = call(
            browser,
            grant["token"],
            "get_torrent_list",
            {
                "list_id": saved["id"],
                "revision": 1,
            },
        )["structuredContent"]
        assert "allowed client" in older["error"]


def test_multi_client_partial_failure_is_not_replayed_and_delete_is_grouped(tmp_path):
    class AcceptedThenFailed(SelectionClient):
        attempts = 0

        def pause(self, hash):
            self.attempts += 1
            super().pause(hash)
            raise ConnectionError("Response lost after acceptance")

    first = SelectionClient([book(1, 1024)])
    second = AcceptedThenFailed([book(1, 1024)])
    clients = {"https://box.example": first, "https://nas.example": second}
    with TestClient(
        create_app(
            tmp_path, password="test-password-long", connector=lambda _, host, *args: clients[host]
        )
    ) as browser:
        login(browser)
        browser.post("/api/setup/client", json={"client": "deluge", "host": "https://box.example"})
        nas = browser.post(
            "/api/clients",
            json={
                "name": "NAS",
                "client": "deluge",
                "host": "https://nas.example",
            },
        ).json()["client_id"]
        grant = browser.post(
            "/api/agents",
            json={
                "name": "Both",
                "clients": ["default", nas],
                "mode": "execute",
                "permissions": ["controls"],
            },
        ).json()
        browser.put("/api/agents", json={"enabled": True})
        selection = call(
            browser,
            grant["token"],
            "select_torrents",
            {
                "request_id": "both",
                "client_ids": ["default", nas],
                "criteria": {"category": "Ebook", "ranking": "largest_size", "count": 2},
            },
        )["structuredContent"]["job_id"]
        finished(browser, selection)
        deletion = call(
            browser,
            grant["token"],
            "manage_selection",
            {
                "request_id": "delete-both",
                "selection_id": selection,
                "action": "delete",
            },
        )["structuredContent"]
        assert deletion["requires_owner_approval"] is True
        review = browser.get(f"/api/agents/proposals/{deletion['id']}/review").json()
        assert {g["client_id"]: g["torrent_instance_count"] for g in review["groups"]} == {
            "default": 1,
            nas: 1,
        }
        assert "share these files" in review["warning"]
        assert all(
            target["folder"] == "/media"
            for group in review["groups"]
            for target in group["targets"]
        )
        paused = call(
            browser,
            grant["token"],
            "manage_selection",
            {
                "request_id": "pause-both",
                "selection_id": selection,
                "action": "pause",
            },
        )["structuredContent"]
        result = finished(browser, paused["job_id"])["result"]
        assert result["outcomes"] == {"sent": 1, "failed": 1}
        retry = call(
            browser,
            grant["token"],
            "manage_selection",
            {
                "request_id": "pause-retry",
                "selection_id": selection,
                "action": "pause",
            },
        )["structuredContent"]
        repeated = finished(browser, retry["job_id"])["result"]
        assert repeated["outcomes"] == {"already_sent": 1, "uncertain": 1}
        assert first.paused == second.paused == [f"{1:040x}"]
        assert second.attempts == 1


def test_selection_action_uses_saved_hashes_and_existing_owner_approval(tmp_path):
    client = SelectionClient([book(1, 1024), book(2, 4096), book(3, 4096)])
    with TestClient(
        create_app(tmp_path, password="test-password-long", connector=lambda *args: client)
    ) as browser:
        token = connect(browser)
        selection_id = select(browser, token, count=2)
        arguments = {
            "request_id": "pause-selection",
            "selection_id": selection_id,
            "action": "pause",
        }
        response = call(browser, token, "manage_selection", arguments)
        assert not response.get("isError"), response
        proposal = response["structuredContent"]
        assert proposal["requires_owner_approval"] is True
        assert client.paused == []
        approved = browser.post(f"/api/agents/proposals/{proposal['id']}/approve")
        assert approved.status_code == 200, approved.text
        done = finished(browser, approved.json()["job_id"])
        assert done["status"] == "completed"
        assert done["result"]["outcomes"] == {"sent": 2}
        assert done["result"]["attempted_count"] == 2
        assert client.paused == [f"{2:040x}", f"{3:040x}"]
        retry = call(browser, token, "manage_selection", arguments)["structuredContent"]
        assert retry["job_id"] == approved.json()["job_id"]
        assert len(client.paused) == 2


def test_selection_excludes_unknown_metrics_and_does_not_pad_a_shortfall(tmp_path):
    client = SelectionClient(
        [
            book(1, 1024, tracker="https://tk.c411.tw/announce/private"),
            book(2, 4096, tracker="https://other.example/announce"),
            book(3, 8192, swarm_seeders=-1),
        ]
    )
    with TestClient(
        create_app(tmp_path, password="test-password-long", connector=lambda *args: client)
    ) as browser:
        token = connect(browser)
        identifier = select(browser, token, count=5)
        result = call(browser, token, "job_status", {"job_id": identifier})["structuredContent"][
            "result"
        ]
        assert result["selected_count"] == 1
        assert result["shortfall"] == 4
        assert result["excluded"]["unknown_metric"] == 2
        assert result["rows"][0]["hash"] == f"{1:040x}"


@pytest.mark.parametrize("change", ["missing", "paused", "new-best", "verifying"])
def test_selection_that_changes_before_approval_fails_without_substitutions(tmp_path, change):
    client = SelectionClient([book(1, 1024), book(2, 4096)])
    with TestClient(
        create_app(tmp_path, password="test-password-long", connector=lambda *args: client)
    ) as browser:
        token = connect(browser)
        identifier = select(browser, token, count=1)
        proposal = call(
            browser,
            token,
            "manage_selection",
            {"request_id": "pause", "selection_id": identifier, "action": "pause"},
        )["structuredContent"]
        if change == "missing":
            client.items.pop()
        elif change == "paused":
            client.items[-1] = replace(client.items[-1], state="pausedUP")
        elif change == "new-best":
            client.items.append(book(3, 8192))
        else:
            client.items[-1] = replace(
                client.items[-1], tags=frozenset({"torrentlinker:verifying"})
            )
        approved = browser.post(f"/api/agents/proposals/{proposal['id']}/approve")
        assert approved.status_code == 200
        result = finished(browser, approved.json()["job_id"])
        assert result["status"] == "failed"
        assert "selection changed" in result["error"]
        assert client.paused == []


def test_selection_is_private_and_remove_always_needs_owner_approval(tmp_path):
    client = SelectionClient([book(1, 1024)])
    with TestClient(
        create_app(tmp_path, password="test-password-long", connector=lambda *args: client)
    ) as browser:
        token = connect(browser, mode="execute", permissions=["controls"])
        identifier = select(browser, token, count=1)
        other = browser.post("/api/agents", json={"name": "Other", "clients": ["default"]}).json()
        arguments = {"request_id": "remove", "selection_id": identifier, "action": "remove"}
        result = call(browser, other["token"], "manage_selection", arguments)["structuredContent"]
        assert "error" in result
        result = call(browser, token, "manage_selection", arguments)["structuredContent"]
        assert result["requires_owner_approval"] is True
        assert client.paused == []


def test_expired_selection_requires_a_new_preview(tmp_path, monkeypatch):
    import time

    client = SelectionClient([book(1, 1024)])
    with TestClient(
        create_app(tmp_path, password="test-password-long", connector=lambda *args: client)
    ) as browser:
        token = connect(browser, mode="execute", permissions=["controls"])
        identifier = select(browser, token, count=1)
        later = time.time() + 901
        monkeypatch.setattr(time, "time", lambda: later)
        result = call(
            browser,
            token,
            "manage_selection",
            {"request_id": "pause", "selection_id": identifier, "action": "pause"},
        )["structuredContent"]
        assert "expired" in result["error"]
        assert client.paused == []


@pytest.mark.parametrize("ranking", ["largest_size", "lowest_zen_per_gib"])
def test_rankings_and_tracker_mirrors_use_the_same_selection_workflow(tmp_path, ranking):
    client = SelectionClient(
        [
            # 1 GB and 3 GB weigh exactly 0.25 and 0.75: equal Zen per GiB, so the tie goes to size.
            book(1, 1_000_000_000, tracker="https://tk.c411.tw/announce/private"),
            book(2, 3_000_000_000),
            book(3, 50 * 1024**3, tracker="https://other.example/announce"),
        ]
    )
    with TestClient(
        create_app(tmp_path, password="test-password-long", connector=lambda *args: client)
    ) as browser:
        token = connect(browser)
        identifier = select(browser, token, count=5, tracker="tk.c411.tw", ranking=ranking)
        preview = call(browser, token, "job_status", {"job_id": identifier})["structuredContent"][
            "result"
        ]
        assert [r["hash"] for r in preview["rows"]] == [f"{2:040x}", f"{1:040x}"]
        assert preview["selected_count"] == 2
        assert preview["shortfall"] == 3


def test_failed_refresh_cannot_reuse_an_earlier_selection_snapshot(tmp_path):
    class DisconnectableClient(SelectionClient):
        online = True

        def torrents(self, **kwargs):
            if not self.online:
                raise ConnectionError("Offline")
            return super().torrents(**kwargs)

    client = DisconnectableClient([book(1, 1024)])
    with TestClient(
        create_app(tmp_path, password="test-password-long", connector=lambda *args: client)
    ) as browser:
        token = connect(browser, mode="execute", permissions=["controls"])
        identifier = select(browser, token, count=1)
        client.online = False
        action = call(
            browser,
            token,
            "manage_selection",
            {"request_id": "pause", "selection_id": identifier, "action": "pause"},
        )["structuredContent"]
        assert finished(browser, action["job_id"])["status"] == "failed"
        assert client.paused == []


def test_selection_cannot_be_retargeted_or_given_extra_hashes(tmp_path):
    client = SelectionClient([book(1, 1024), book(2, 4096)])
    with TestClient(
        create_app(tmp_path, password="test-password-long", connector=lambda *args: client)
    ) as browser:
        token = connect(browser, mode="execute", permissions=["controls"])
        identifier = select(browser, token, count=1)
        result = call(
            browser,
            token,
            "propose_action",
            {
                "request_id": "tampered",
                "operation": {
                    "kind": "manage",
                    "client_id": "default",
                    "action": "pause",
                    "selection_id": identifier,
                    "selection": {"count": 1},
                    "hashes": [f"{1:040x}", f"{2:040x}"],
                },
            },
        )["structuredContent"]
        assert "error" in result
        assert client.paused == []


def test_smallest_client_selection_supports_title_and_size_filters(tmp_path):
    client = SelectionClient([book(1, 0), book(2, 10), book(3, 20), book(4, 30), book(5, 40)])
    with TestClient(
        create_app(tmp_path, password="test-password-long", connector=lambda *args: client)
    ) as browser:
        token = connect(browser)
        identifier = select(
            browser,
            token,
            category="Ebook",
            ranking="smallest_size",
            query="Book",
            min_size_bytes=15,
            max_size_bytes=35,
            count=10,
        )
        result = call(browser, token, "job_status", {"job_id": identifier})["structuredContent"][
            "result"
        ]
        assert [r["hash"] for r in result["rows"]] == [f"{3:040x}", f"{4:040x}"]
        assert result["total_size_bytes"] == 50
        assert result["shortfall"] == 8


def test_client_counters_are_listed_and_counted_across_categories_before_limit(tmp_path):
    import time

    now = int(time.time())
    client = SelectionClient(
        [
            book(
                1,
                200,
                seeding_time=30 * 86400,
                uploaded=70,
                downloaded=30,
                added_at=100,
                completed_at=200,
                last_activity_at=now - 8 * 86400,
            ),
            book(2, 150, category="Films", seeding_time=91 * 86400, uploaded=0),
            book(3, 100, seeding_time=29 * 86400, uploaded=200),
            book(4, 500, seeding_time_known=False),
        ]
    )
    with TestClient(
        create_app(tmp_path, password="test-password-long", connector=lambda *args: client)
    ) as browser:
        token = connect(browser)
        job = select(browser, token, min_seed_days=30, status="seeding", count=1)
        result = finished(browser, job)["result"]
        assert result["eligible_count"] == 2 and result["selected_count"] == 1
        row = result["rows"][0]
        assert [
            row[k]
            for k in (
                "category",
                "seed_days",
                "uploaded",
                "downloaded",
                "added_at",
                "completed_at",
                "last_activity_at",
            )
        ] == ["Ebook/Livres", 30, 70, 30, 100, 200, now - 8 * 86400]
        totals = result["eligible_totals"]
        assert totals["by_category"]["Films"] == {"count": 1, "bytes": 150}
        assert totals["by_seed_age"]["30_to_90"] == {"count": 1, "bytes": 200}
        assert totals["by_seed_age"]["over_90"] == {"count": 1, "bytes": 150}
        assert totals["uploaded_bytes"] == 70 and totals["unknown_uploaded_count"] == 0
        cached = call(
            browser, token, "list_items", {"client_id": "default", "collection": "torrents"}
        )["structuredContent"]
        assert cached["total"] == 4
        assert next(r for r in cached["rows"] if r["hash"] == row["hash"]) == row
        unknown = next(r for r in cached["rows"] if r["hash"].endswith("4"))
        assert unknown["uploaded"] is None and unknown["seed_days"] is None
        for ranking, expected, filters in [
            ("longest_seeding", [2, 1, 3], {}),
            ("least_uploaded", [2, 1, 3], {}),
            ("most_uploaded", [3, 1], {"min_uploaded_bytes": 1, "max_seed_days": 30}),
            ("longest_inactive", [1], {"inactive_days": 7}),
        ]:
            submitted = call(
                browser,
                token,
                "select_torrents",
                {
                    "request_id": ranking,
                    "client_ids": ["default"],
                    "count_scope": "per_client",
                    "criteria": {"ranking": ranking, **filters},
                },
            )["structuredContent"]
            ranked = finished(browser, submitted["job_id"])["result"]
            assert [int(r["hash"], 16) for r in ranked["rows"]] == expected
            assert sum(
                b["count"] for b in ranked["eligible_totals"]["by_seed_age"].values()
            ) == len(expected)
