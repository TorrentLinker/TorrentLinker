"""A persistent queue of torrents the user explicitly selected from Search."""

from __future__ import annotations

import hashlib
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Any, cast

from torrentlinker.category_tags import category_path, category_tag
from torrentlinker.downloads import IndexerCategory
from torrentlinker.indexer import Candidate, Indexer, KeyRefused, RateLimited
from torrentlinker.plan import PlanCandidate
from torrentlinker.qbit import Qbit
from torrentlinker.send import (
    LIMIT_WAITS,
    Refused,
    SendProgress,
    SendReport,
    UncertainSend,
    resolve_stopped,
    send_one,
)
from torrentlinker.store import CatalogueRow, Store
from torrentlinker.torrent_meta import DANGEROUS, TorrentMeta, dangerous_file, read_torrent

SEARCH_TAG = "torrentlinker:search"


@dataclass
class QueueSendReport(SendReport):
    # Preserve exact receipts after successful entries leave the persistent queue.
    sent_keys: list[str] = field(default_factory=list)
    stopped_in_client: bool = False  # how this batch was added


@dataclass(frozen=True)
class QueueEntry:
    key: str
    candidate: Candidate
    folder: Path
    indexer_url: str
    status: str = "queued"
    reason: str = ""
    client_id: str = "default"
    priority: int = 0
    added_at: float = 0
    retry_safe: bool = False
    origin: dict = field(default_factory=dict)
    free_download: bool = False

    @property
    def download_factor(self) -> float:
        return 0.0 if self.free_download else self.candidate.download_factor


def entries(store: Store, *, all_clients: bool = False) -> list[QueueEntry]:
    result = []
    for key, payload, status, reason in store.queued_downloads():
        client_id = str(payload.get("client_id", "default"))
        if not all_clients and client_id != store.client_id:
            continue
        raw = cast(dict[str, Any], payload["candidate"])
        candidate = Candidate(**{**raw, "categories": tuple(raw.get("categories", []))})
        result.append(
            QueueEntry(
                key,
                candidate,
                Path(str(payload["folder"])),
                str(payload["indexer_url"]),
                status,
                reason,
                client_id,
                int(cast(Any, payload.get("priority", 0))),
                float(cast(Any, payload.get("added_at", 0))),
                bool(payload.get("retry_safe", False)),
                cast(dict, payload.get("origin", {})),
                payload.get("free_download") is True,
            )
        )
    return result


def queue_key(indexer: Indexer, candidate: Candidate) -> str:
    identity = (
        candidate.infohash.lower() if candidate.infohash else indexer.redact(candidate.download_url)
    )
    return hashlib.sha256((indexer.url + "\n" + identity).encode()).hexdigest()


def enqueue(
    store: Store,
    indexer: Indexer,
    candidate: Candidate,
    folder: Path,
    *,
    origin: dict | None = None,
) -> bool:
    if not candidate.download_url:
        raise ValueError("This torrent has no download link.")
    clean = replace(
        candidate,
        download_url=indexer.redact(candidate.download_url),
        details_url=indexer.redact(candidate.details_url),
    )
    key = queue_key(indexer, clean)
    if store.client_id != "default":
        key = store.client_id + ":" + key
    added = store.enqueue_download(
        key,
        {
            "candidate": asdict(clean),
            "folder": str(folder),
            "indexer_url": indexer.url,
            "client_id": store.client_id,
            **({"origin": origin} if origin else {}),
        },
    )
    if added and getattr(indexer, "caches_descriptors", False):
        try:
            indexer.fetch_torrent(
                replace(clean, download_url=indexer.unredact(clean.download_url)), retry=False
            )
        except Exception as error:
            # Keep the user's selection. Send can fetch again through the normal path.
            # Transport exception messages may contain a private download URL.
            reason = type(error).__name__
            if isinstance(error, RateLimited):
                reason = f"rate limited, retry after {error.retry_after:.0f}s"
            store.note_download_prefetch_failure(key, f".torrent unavailable ({reason})")
    return added


def run_queue(
    store: Store,
    indexer: Indexer,
    client: Qbit,
    categories: Mapping[int, IndexerCategory],
    stop: threading.Event,
    progress: Callable[[SendProgress], None],
    wait: Callable[[float], bool] | None = None,
    *,
    only: set[str] | None = None,
    order: list[str] | None = None,
    resolve: Callable[[QueueEntry], Any] | None = None,
    stopped: bool | None = None,
) -> QueueSendReport:
    """Send in order, removing successful entries while retaining unfinished work. `resolve`
    names the Indexer an entry is fetched through when it is not `indexer`'s (ADR-0032): its
    pacer and limits then apply to that download. `stopped` adds this batch stopped or started;
    None follows the client's own preference."""
    report = QueueSendReport()
    report.stopped_in_client = resolve_stopped(client, stopped)
    pending = [
        entry
        for entry in entries(store)
        if entry.status == "queued" and (only is None or entry.key in only)
    ]
    if order is not None:
        positions = {key: i for i, key in enumerate(order)}
        if any(entry.key not in positions for entry in pending):
            raise ValueError("The send order must explicitly include every selected queue entry.")
        pending.sort(key=lambda entry: positions[entry.key])
    wait = wait or stop.wait

    def ahead(start: int) -> None:
        # With session downloads on, the next torrents are already on their way.
        if not hasattr(indexer, "prefetch"):  # test stubs have none
            return
        indexer.prefetch(
            [
                replace(e.candidate, download_url=indexer.unredact(e.candidate.download_url))
                for e in pending[start : start + 100]
                if not e.free_download and e.candidate.tracker in ("", "c411")
            ]
        )

    try:
        return _send_pending(
            store, indexer, client, categories, stop, progress, wait, pending, report, ahead,
            resolve,
        )  # fmt: skip
    finally:
        if hasattr(indexer, "drop_prefetch"):
            indexer.drop_prefetch()


def screen_follow_torrent(
    store: Store, meta: TorrentMeta, redact: Callable[[str], str], *, queue_key: str | None = None
) -> None:
    """Refuse an executable in the exact media descriptor. A manual selection has no follow."""
    if (bad := dangerous_file(meta.files)) and (
        queue_key is None or store.follow_download(queue_key)
    ):
        reason = redact(f"{DANGEROUS}: {bad}")
        store.reject_media_torrent(meta.infohash, reason)
        raise Refused(reason)


def _send_pending(
    store, indexer, client, categories, stop, progress, wait, pending, report, ahead, resolve=None
):
    for position, entry in enumerate(pending):
        ahead(position)
        if stop.is_set():
            report.stopped = True
            break
        c = entry.candidate
        source = indexer  # the Indexer this entry is fetched through
        if not store.claim_download(entry.key, free_download=entry.free_download):
            continue

        def show(retry_at: float | None = None, title: str = c.title) -> None:
            progress(
                SendProgress(
                    report.handled,
                    len(pending),
                    title,
                    len(report.added),
                    len(report.refused),
                    len(report.failed),
                    retry_at,
                )
            )

        show()
        accepted = False
        free_granted = False
        try:
            if resolve is not None and c.tracker not in ("", "c411"):
                source = resolve(entry)
            if entry.indexer_url != source.url:
                raise Refused("The Indexer changed. Search again before downloading this torrent.")
            if c.infohash and client.torrent(c.infohash) is not None:
                raise Refused("Already in the torrent client.")
            if not entry.folder.is_dir():
                raise Refused("The Download Folder is not accessible.")
            c = replace(c, download_url=source.unredact(c.download_url))
            limited = 0
            while True:
                try:
                    if entry.free_download:
                        data = source.free_download(c)
                        free_granted = True
                    else:
                        data = source.fetch_torrent(c, retry=False)
                    break
                except RateLimited as error:
                    delay = max(error.retry_after, LIMIT_WAITS[min(limited, len(LIMIT_WAITS) - 1)])
                    limited += 1
                    show(time.time() + delay)
                    if wait(delay):
                        stop.set()
                        break
            if stop.is_set() and not free_granted:
                store.download_outcome(entry.key, "queued")
                report.stopped = True
                break
            meta = read_torrent(data)
            if c.infohash and c.infohash.lower() != meta.infohash.lower():
                raise Refused("The downloaded torrent does not match the selected result.")
            category = max(
                c.categories, key=lambda cid: len(category_path(cid, categories)), default=None
            )
            screen_follow_torrent(store, meta, source.redact, queue_key=entry.key)
            tags = [SEARCH_TAG]
            if client.supports_category_tags and (tag := category_tag(category, categories)):
                tags.append(tag)
            planned = PlanCandidate(
                meta.infohash, c.title, c.size, c.seeders, category, entry.folder
            )
            send_one(client, planned, data, tags=tags, stopped=report.stopped_in_client)
            accepted = True
            store.save_catalogue(
                [
                    CatalogueRow(
                        meta.infohash,
                        c.title,
                        c.size,
                        c.seeders,
                        category,
                        source.redact(c.download_url),
                        source.redact(c.details_url),
                        time.time(),
                    )
                ]
            )
        except Refused as error:
            reason = source.redact(str(error))
            store.download_outcome(entry.key, "uncertain" if free_granted else "refused", reason)
            report.refused.append((c.title, reason))
        except Exception as error:
            reason = source.redact(str(error) or type(error).__name__)
            store.download_outcome(
                entry.key,
                "uncertain"
                if accepted or free_granted or isinstance(error, UncertainSend)
                else "failed",
                reason,
                retry_safe=not accepted
                and not free_granted
                and not isinstance(error, UncertainSend),
            )
            report.failed.append((c.title, reason))
            if isinstance(error, KeyRefused):
                report.stopped = True
                show()
                break
        else:
            store.remove_downloads([entry.key])
            report.sent_keys.append(entry.key)
            report.added.append(c.title)
        show()
    return report
