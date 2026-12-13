"""Sending the new version of a c411 torrent to a client, for "Remplacer" (#299, #324).

The replacement `.torrent` is fetched by info hash through the Indexer the Download queue
already uses, with the configured c411 API key, and goes to the client through the same send as
a queued download. Nothing is retried here: a send nobody can confirm is reported as uncertain
and the caller never sends it again."""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

SENT, FAILED, UNCERTAIN = "sent", "failed", "uncertain"
CHECK_CLIENT = "An earlier send of this replacement was not confirmed. Check the Torrent Client."


def send(setup: Any, infohash: str, name: str, folder: Path) -> tuple[str, str]:
    """Queue the replacement for `folder` and send it, started, to the client of `setup`.
    Returns ("sent" | "failed" | "uncertain", detail); a failure means nothing reached the
    client."""
    from torrentlinker.download_queue import enqueue, entries, run_queue
    from torrentlinker.indexer import API_KEY_PLACEHOLDER, Candidate
    from torrentlinker.web.storage import DownloadClient

    try:
        indexer = setup.indexer()
    except ValueError as error:
        return FAILED, str(error)
    store = setup.store
    held = [e for e in entries(store) if e.candidate.infohash == infohash]
    if any(
        e.status in {"uncertain", "sending"} or e.status == "failed" and not e.retry_safe
        for e in held
    ):
        return UNCERTAIN, CHECK_CLIENT
    if held:  # refused or failed before anything left: a fresh, explicit attempt
        store.remove_downloads([e.key for e in held])
    # Torznab `t=get` on the configured Indexer (c411's own api URL, or the sandbox's).
    url = f"{indexer.url.rstrip('/')}?t=get&id={infohash}&apikey={API_KEY_PLACEHOLDER}"
    candidate = Candidate(name, 0, indexer.unredact(url), 0, infohash, "")
    detail, ran = "", False
    try:
        enqueue(store, indexer, candidate, folder, origin={"c411-replacement": infohash})
        key = next(e.key for e in entries(store) if e.candidate.infohash == infohash)
        run_queue(
            store,
            indexer,
            DownloadClient(setup),
            setup.settings.indexer_categories,
            threading.Event(),
            lambda _progress: None,
            lambda _delay: True,  # never wait on a rate limit: stop, and say so
            only={key},
            resolve=lambda entry: setup.indexer_for(entry.candidate.tracker),
            stopped=False,
        )
        ran = True
    except Exception as error:  # noqa: BLE001 - what reached the client is read back below
        detail = setup.secrets.redact(str(error) or type(error).__name__)
    after = [e for e in entries(store) if e.candidate.infohash == infohash]
    if not after:  # a sent entry leaves the queue; one that never existed was never sent
        return (SENT, "") if ran else (FAILED, detail or "The replacement could not be queued.")
    entry = after[0]
    reason = setup.secrets.redact(entry.reason) if entry.reason else detail
    if (
        entry.status in {"uncertain", "sending"}
        or entry.status == "failed"
        and not entry.retry_safe
    ):
        return UNCERTAIN, reason or CHECK_CLIENT
    store.remove_downloads([e.key for e in after])  # it never left: nothing stays queued
    if entry.status == "queued":
        reason = reason or "c411 asks to wait before another download. Try again later."
    return FAILED, reason or "The Torrent Client did not take the replacement."
