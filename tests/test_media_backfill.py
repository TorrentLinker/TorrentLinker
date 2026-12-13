import json
import sqlite3
import threading
from datetime import UTC, datetime
from email.utils import format_datetime
from types import SimpleNamespace

import httpx
import pytest

from torrentlinker import media_backfill as backfill
from torrentlinker.indexer import Indexer, RateLimited
from torrentlinker.store import Store


def test_rate_limit_is_returned_without_trying_another_configured_key():
    headers = []

    def reply(request):
        headers.append(request.headers["authorization"])
        future = datetime.fromtimestamp(backfill.time.time() + 3600, UTC)
        return httpx.Response(429, headers={"Retry-After": format_datetime(future, usegmt=True)})

    ix = Indexer(
        "https://c411.org/api",
        "main",
        extra_keys=["other"],
        http=httpx.Client(transport=httpx.MockTransport(reply)),
    )
    with ix.backfill_request(threading.Event()), pytest.raises(RateLimited) as refused:
        ix.catalogue_json({})
    assert headers == ["Bearer main"] and refused.value.retry_after >= 3598


def test_restart_preserves_retry_deadline_and_committed_page(tmp_path, monkeypatch):
    store = Store(tmp_path / "catalogue")
    db = sqlite3.connect(tmp_path / "media")
    db.execute("CREATE TABLE media_options(key TEXT PRIMARY KEY, body TEXT)")
    media = SimpleNamespace(
        db=db,
        lock=threading.RLock(),
        _films_changed=lambda: None,
        _series_changed=lambda: None,
        _enrich_card_page=lambda *a: 0,
    )
    requests = []
    now = [1000.0]

    class Stop:
        def wait(self, seconds):
            if seconds > 0:
                return True
            return False

        def is_set(self):
            return False

    monkeypatch.setattr(backfill, "time", SimpleNamespace(time=lambda: now[0]))
    h = "1" * 40

    def reply(request):
        requests.append(request.url.params["page"])
        if len(requests) == 1:
            return httpx.Response(429, headers={"Retry-After": "90"})
        return httpx.Response(
            200,
            json={
                "data": [
                    {
                        "infoHash": h,
                        "name": "A",
                        "size": 1,
                        "seeders": 2,
                        "category": {"id": 1},
                        "subcategory": {"id": 6},
                        "media": {"kind": "movie", "title": "A"},
                    }
                ],
                "meta": {"page": 1, "perPage": 100, "total": 1, "totalPages": 1},
            },
        )

    def setup():
        ix = Indexer(
            "https://c411.org/api", "main", http=httpx.Client(transport=httpx.MockTransport(reply))
        )
        return SimpleNamespace(store=store, indexer=lambda: ix)

    def state():
        return json.loads(db.execute("select body from media_options").fetchone()[0])

    cursor = backfill.initial_state()
    cursor["tasks"] = [[6, None, 1], [7, None, 1]]
    db.execute("insert into media_options values (?,?)", (backfill.KEY, json.dumps(cursor)))
    backfill.run(setup(), media, Stop())
    assert state()["pages"] == 0 and state()["tasks"] == cursor["tasks"]
    assert state()["retry_at"] >= 1090
    backfill.run(setup(), media, Stop())
    assert len(requests) == 1
    now[0] = state()["retry_at"] + 1
    backfill.run(setup(), media, Stop())
    assert state()["tasks"] == [[7, None, 1]] and state()["pages"] == 1
    assert store.catalogue_metadata([h])[h]["media"]["title"] == "A"


def test_reconcile_updates_missing_release_and_advances_past_gone(tmp_path):
    from torrentlinker.store import CatalogueRow

    a, b = "1" * 40, "2" * 40
    store = Store(tmp_path / "catalogue")
    store.save_catalogue([CatalogueRow(h, "A", 10, 3, 2030, "", "", 0, root=1) for h in (a, b)])
    db = sqlite3.connect(":memory:")
    db.execute("create table film_release(tracker,infohash)")
    db.executemany("insert into film_release values ('c411',?)", [(a,), (b,)])
    seen = []
    media = SimpleNamespace(
        lock=threading.RLock(),
        db=db,
        _films_changed=lambda: None,
        _series_changed=lambda: None,
        _enrich_card_page=lambda kind, group: seen.extend(group),
    )

    def detail(h):
        if h == b:
            r = httpx.Response(410, request=httpx.Request("GET", "https://c411.org"))
            r.raise_for_status()
        return {"infoHash": h, "metadata": {"tmdbData": {"type": "movie", "id": 9, "title": "A"}}}

    ix = SimpleNamespace(torrent_json=detail)
    state = backfill.initial_state()
    state["phase"] = "film"
    assert backfill._reconcile(state, ix, store, media)
    assert state["after"] == a and seen == [a]
    assert store.catalogue_metadata([a])[a]["media"]["tmdbId"] == 9
    assert backfill._reconcile(state, ix, store, media)
    assert state["after"] == b and state["unavailable"] == 1
    assert not backfill._reconcile(state, ix, store, media)
    assert state["phase"] == "series" and state["after"] == ""


def test_capped_category_splits_into_years_and_clamped_year_reaches_reconciliation(tmp_path):
    store = Store(tmp_path / "catalogue")
    media = SimpleNamespace(_films_changed=lambda: None, _series_changed=lambda: None)
    params = []

    def listing(query):
        params.append(query)
        return {"data": [], "meta": {"page": 1, "perPage": 100, "total": 12000, "totalPages": 100}}

    ix = SimpleNamespace(catalogue_json=listing)
    state = backfill.initial_state()
    state.update(tasks=[[6, None, 1]], through_year=1901)
    backfill._listing(state, ix, store, media)
    assert state["tasks"] == [[6, 1900, 1], [6, 1901, 1]]
    assert params[0]["sortOrder"] == "asc"
    state["tasks"] = [[6, 1900, 2]]
    backfill._listing(state, ix, store, media)
    assert state["phase"] == "film" and state["limited_slices"] == 1


def test_other_key_can_use_reserved_quota_and_backfill_resumes_at_reset():
    from torrentlinker.ratelimit import BackfillReserve

    now = [5000.0]
    seen = []

    def reply(request):
        seen.append(request.headers["authorization"])
        headers = {"x-ratelimit-remaining": "300", "x-ratelimit-reset": "5100"}
        return httpx.Response(200, headers=headers, json={"data": [], "meta": {}})

    ix = Indexer(
        "https://c411.org/api",
        "main",
        extra_keys=["other"],
        clock=lambda: now[0],
        wall=lambda: now[0],
        sleep=lambda seconds: now.__setitem__(0, now[0] + seconds),
        http=httpx.Client(transport=httpx.MockTransport(reply)),
    )
    assert ix.account_budget.backfill_delay() == 4
    with ix.backfill_request(threading.Event()):
        ix.catalogue_json({})
        assert ix.account_budget.backfill_delay() == 100
    ix.catalogue_json({})
    assert seen == ["Bearer main", "Bearer other"]
    with ix.backfill_request(threading.Event()):
        with pytest.raises(BackfillReserve):
            ix.catalogue_json({})
    assert len(seen) == 2
    now[0] = 5101
    with ix.backfill_request(threading.Event()):
        ix.catalogue_json({})
    assert len(seen) == 3


def test_client_created_before_worker_shares_search_queue(tmp_path):
    from torrentlinker.web.app import create_app

    root = create_app(tmp_path, password="test-password-long").state.agent_service.setup
    client = root.for_client(root.settings.active_client_id)
    root.secrets.update({"indexer-api-key": "main"})
    assert client.indexer() is root.indexer()
    assert root.for_client(root.settings.active_client_id).indexer() is client.indexer()
