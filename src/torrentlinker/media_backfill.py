"""One resumable, metadata-only pass over C411 film and series releases."""

from __future__ import annotations

import json
import logging
import threading
import time
from datetime import date

import httpx

from torrentlinker.catalogue import PAGE
from torrentlinker.catalogue_sync import FIRST_YEAR, SUBCATS, _native_row, _save_native_rows
from torrentlinker.indexer import KeyRefused, RateLimited
from torrentlinker.ratelimit import BackfillReserve
from torrentlinker.torrent_search import parse_listing_row
from torrentlinker.torznab import retry_after
from torrentlinker.tracker_films import FILM_CATEGORIES
from torrentlinker.tracker_series import SERIES_KINDS

KEY = "c411-media-backfill-v1"
log = logging.getLogger(__name__)


def initial_state() -> dict:
    wanted = set(FILM_CATEGORIES["c411"]) | set(SERIES_KINDS["c411"])
    tasks = [[sub, None, 1] for sub, category in SUBCATS[1].items() if category in wanted]
    return {
        "phase": "listing",
        "tasks": tasks,
        "through_year": date.today().year + 1,
        "after": "",
        "pages": 0,
        "listed": 0,
        "details": 0,
        "unavailable": 0,
        "without_facts": 0,
        "limited_slices": 0,
        "retry_at": 0,
        "failures": 0,
    }


def _cards(media, store, hashes):
    saved = {h: parse_listing_row(r) for h, r in store.catalogue_metadata(hashes).items()}
    for kind, changed in (("movie", media._films_changed), ("tv", media._series_changed)):
        group = {h: listing for h, listing in saved.items() if listing.kind == kind}
        if group and media._enrich_card_page(kind, group):
            changed()


def _listing(state, indexer, store, media):
    sub, year, page = state["tasks"][0]
    params = {
        "category": "1",
        "subcat": str(sub),
        "page": str(page),
        "perPage": str(PAGE),
        "sortBy": "createdAt",
        "sortOrder": "asc",
        "palliative": "include",
        "viewMode": "flat",
    }
    if year is not None:
        params["year"] = str(year)
    payload = indexer.catalogue_json(params)
    items, meta = payload["data"], payload["meta"]
    if not isinstance(items, list) or meta["perPage"] != PAGE or not 0 < meta["page"] <= page:
        raise ValueError("Unexpected C411 listing pagination")
    rows = [_native_row(item, time.time()) for item in items]
    if any(item["category"]["id"] != 1 or item["subcategory"]["id"] != sub for item in items):
        raise ValueError("C411 listing returned a different category")
    _save_native_rows(store, rows, items)
    _cards(media, store, [r.infohash for r in rows])
    state["tasks"].pop(0)
    total, pages = meta["total"], meta["totalPages"]
    if meta["page"] < page:
        state["limited_slices"] += 1
    elif year is None and total > pages * PAGE:
        # Unfiltered pages hide part of this category. Include undated releases in
        # the exact-hash reconciliation after these cheaper bulk requests.
        state["tasks"].extend([sub, y, 1] for y in range(FIRST_YEAR, state["through_year"] + 1))
    elif page < pages and len(rows) == PAGE and page * PAGE < total:
        state["tasks"].append([sub, year, page + 1])
    elif page * PAGE < total or len(rows) < min(PAGE, max(0, total - (page - 1) * PAGE)):
        state["limited_slices"] += 1
    state["pages"] += 1
    state["listed"] += len(rows)
    if not state["tasks"]:
        state["phase"] = "film"


def _reconcile(state, indexer, store, media):
    table = {"film": "film_release", "series": "series_release"}[state["phase"]]
    kind = "movie" if table == "film_release" else "tv"
    with media.lock:
        batch = [
            r[0]
            for r in media.db.execute(
                f"SELECT infohash FROM {table} WHERE tracker='c411' AND infohash>?"
                " ORDER BY infohash LIMIT 500",
                (state["after"],),
            )
        ]
    if not batch:
        state.update(phase="series" if kind == "movie" else "complete", after="")
        return False
    cached = store.catalogue_metadata(batch)
    # The media index can still contain a release removed from the catalogue.
    surviving = {r.infohash for r in store.catalogue(batch)}
    for h in batch:
        record = cached.get(h, {}).get("media") or {}
        if h not in surviving or (
            record.get("kind") == kind
            and record.get("title")
            and (record.get("cast") or record.get("directors"))
            and (record.get("overview") or cached[h].get("posterUrl"))
        ):
            state["after"] = h
            continue
        try:
            payload = indexer.torrent_json(h)
        except httpx.HTTPStatusError as error:
            if error.response.status_code not in (404, 410):
                raise
            state["unavailable"] += 1
        else:
            source = (payload.get("metadata") or {}).get("tmdbData") or {}
            if payload.get("infoHash", h).lower() != h:
                raise ValueError("Unexpected C411 detail identity")
            if source.get("type") == kind and source.get("title"):
                fields = {
                    k: source[k]
                    for k in (
                        "title",
                        "originalTitle",
                        "year",
                        "overview",
                        "genres",
                        "cast",
                        "directors",
                        "runtime",
                        "rating",
                        "imdbId",
                        "backdropUrl",
                    )
                    if source.get(k)
                }
                fields["kind"] = kind
                if str(source.get("id", "")).isdigit():
                    fields.update(tmdbId=source["id"], tmdbType=kind)
                facts = {"media": fields}
                if source.get("posterUrl"):
                    facts["posterUrl"] = source["posterUrl"]
                store.merge_catalogue_metadata(h, facts)
                _cards(media, store, [h])
            else:
                state["without_facts"] += 1
        state["after"] = h
        state["details"] += 1
        return True
    return False


def run(setup, media, stop: threading.Event) -> None:
    """A single worker per server. Save the next position only after the data commits."""
    with media.lock:
        row = media.db.execute("SELECT body FROM media_options WHERE key=?", (KEY,)).fetchone()
    state = json.loads(row[0]) if row else initial_state()
    while state["phase"] != "complete" and not stop.wait(max(0, state["retry_at"] - time.time())):
        # A failed step can change its in-memory position. Retry the last committed one.
        next_state = {**state, "tasks": list(state["tasks"])}
        try:
            ix = setup.indexer()
            with ix.backfill_request(stop):
                if state["phase"] == "listing":
                    _listing(next_state, ix, setup.store, media)
                    requested = True
                else:
                    requested = _reconcile(next_state, ix, setup.store, media)
            state = next_state
            delay = max(ix.account_budget.backfill_delay(), ix.api.next_in()) if requested else 0
            state.update(failures=0, error="")
        except BackfillReserve as reserve:
            delay = reserve.seconds
            state.update(failures=0, error="")
        except InterruptedError:
            if stop.is_set():
                return
            raise
        except Exception as error:
            state["failures"] += 1
            state["error"] = type(error).__name__
            delay = min(3600, 30 * 2 ** min(state["failures"] - 1, 7))
            if isinstance(error, RateLimited):
                delay = max(delay, error.retry_after)
            elif isinstance(error, KeyRefused):
                delay = max(delay, 3600)
            elif isinstance(error, httpx.HTTPStatusError):
                delay = max(delay, retry_after(error.response))
            log.warning("C411 media backfill paused for %.0fs (%s)", delay, state["error"])
        state["retry_at"] = time.time() + delay
        with media.lock, media.db:
            media.db.execute(
                "INSERT OR REPLACE INTO media_options VALUES (?,?)", (KEY, json.dumps(state))
            )


if __name__ == "__main__":
    import os
    import sqlite3
    from pathlib import Path

    path = Path(os.environ.get("TL_CONFIG_DIR", "/config")) / "media.sqlite"
    with sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True) as db:
        row = db.execute("SELECT body FROM media_options WHERE key=?", (KEY,)).fetchone()
    status = json.loads(row[0]) if row else {"phase": "not started"}
    tasks = status.pop("tasks", [])
    print(
        json.dumps(
            {**status, "remaining_slices": len(tasks), "next_slice": next(iter(tasks), None)}
        )
    )
