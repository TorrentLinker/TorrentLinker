"""Outgoing webhooks (#265): the Owner's notices, sent to a URL in the format that URL expects.

A webhook is a URL and a format (generic JSON, Discord, ntfy or Gotify) with the categories of
notice it receives: downloads, Requests, Cross-seed, failures. The URL often holds a token, so
it lives with the credentials and the API only ever shows it masked. A delivery that fails is
retried a few times with a growing wait; one that still fails is kept, with the reason, for the
Owner to read: nothing is dropped silently. Members' notices keep their own channels (email,
browser): only what the Owner receives goes to a webhook.
"""

from __future__ import annotations

import base64
import json
import logging
import sqlite3
import threading
import time
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

import httpx

from torrentlinker import net

if TYPE_CHECKING:
    from torrentlinker.store import Store

logger = logging.getLogger(__name__)
FORMATS = ("json", "discord", "ntfy", "gotify")
REPLACEMENT_CATEGORY = "c411-replacements"
DEFAULT_CATEGORIES = ("downloads", "requests", "cross-seed", "failures")
CATEGORIES = (*DEFAULT_CATEGORIES, REPLACEMENT_CATEGORY)
ATTEMPTS = 4  # the first try and three more
BACKOFF = 30.0  # seconds, doubled after each failed try
TIMEOUT = 10.0

_CATEGORY_OF = {
    "new-request": "requests", "new-wish": "requests", "cancelled": "requests",
    "accepted": "requests", "refused": "requests", "available": "requests",
    "wish-resolved": "requests", "request-cancelled": "requests",
    "cross-added": "cross-seed", "cross-review": "cross-seed", "cross-orphan": "cross-seed",
    "cross-failed": "failures", "disk": "failures", "margin": "failures", "locked": "failures",
    "c411-session": "failures", "torrent-damaged": "failures",
}  # fmt: skip


def category_of(event: str) -> str:
    """The webhook category of an app notice event ("" when no webhook receives it)."""
    return _CATEGORY_OF.get(event, "")


def masked(url: str) -> str:
    """The host only: the path and query often carry the token."""
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.hostname}/…" if parts.hostname else ""


def check_url(url: str) -> str:
    parts = urlsplit(url.strip())
    if parts.scheme not in {"http", "https"} or not parts.hostname:
        raise ValueError("Enter an http:// or https:// address.")
    if len(url) > 1000 or any(c.isspace() for c in url.strip()):
        raise ValueError("This address is not valid.")
    return url.strip()


def render(fmt: str, category: str, title: str, message: str) -> dict[str, Any]:
    """The request a format expects: keyword arguments for `httpx.post`."""
    if fmt == "discord":
        return {"json": {"content": f"**{title}**\n{message}"[:2000]}}
    if fmt == "ntfy":
        encoded = "=?UTF-8?B?" + base64.b64encode(title.encode()).decode() + "?="
        return {"content": message.encode(), "headers": {"Title": encoded, "Tags": category}}
    if fmt == "gotify":
        return {"json": {"title": title, "message": message or title, "priority": 5}}
    return {"json": {"title": title, "message": message, "category": category, "time": time.time()}}


class Webhooks:
    def __init__(
        self,
        directory: Path,
        secrets: Any,
        *,
        backoff: float = BACKOFF,
        post: Callable[..., httpx.Response] | None = None,
        replacement_store: Store | None = None,
    ) -> None:
        """`secrets` has `get(name)` and `update({name: value})` (the credentials store)."""
        self.secrets, self.backoff = secrets, backoff
        self._post = post or self._send
        self._replacement_store = replacement_store
        self._file = directory / "webhooks.json"
        self._lock = threading.RLock()
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._worker: threading.Thread | None = None
        self._db = sqlite3.connect(directory / "webhooks.sqlite", check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        with self._db:
            self._db.execute(
                "CREATE TABLE IF NOT EXISTS deliveries (id INTEGER PRIMARY KEY, hook TEXT, "
                "category TEXT, title TEXT, message TEXT, created REAL, attempts INTEGER "
                "DEFAULT 0, next_at REAL DEFAULT 0, state TEXT DEFAULT 'pending', error TEXT "
                "DEFAULT '')"
            )

            self._db.execute(
                "CREATE TABLE IF NOT EXISTS replacement_cursors "
                "(hook TEXT PRIMARY KEY, batch INTEGER NOT NULL)"
            )

    def _subscribe_replacements(self, identifier: str) -> None:
        if self._replacement_store is not None:
            with self._db:
                self._db.execute(
                    "INSERT OR REPLACE INTO replacement_cursors VALUES (?,?)",
                    (identifier, self._replacement_store.latest_c411_batch()),
                )

    # Configuration ------------------------------------------------------------------

    def _hooks(self) -> list[dict[str, Any]]:
        try:
            return list(json.loads(self._file.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            return []

    def _save(self, hooks: list[dict[str, Any]]) -> None:
        self._file.write_text(json.dumps(hooks), encoding="utf-8")

    @staticmethod
    def _checked(name: str, fmt: str, categories: list[str]) -> tuple[str, str, list[str]]:
        if fmt not in FORMATS:
            raise ValueError("Choose generic JSON, Discord, ntfy or Gotify.")
        if set(categories) - set(CATEGORIES):
            raise ValueError("Unknown notice category.")
        return name.strip()[:80] or fmt, fmt, [c for c in CATEGORIES if c in categories]

    def _public(self, hook: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            row = self._db.execute(
                "SELECT COUNT(*) FROM deliveries WHERE hook=? AND state='failed'", (hook["id"],)
            ).fetchone()
        return {**hook, "url": masked(self.secrets.get(f"webhook:{hook['id']}")), "failed": row[0]}

    def listing(self) -> list[dict[str, Any]]:
        return [self._public(h) for h in self._hooks()]

    def add(self, name: str, url: str, fmt: str, categories: list[str]) -> dict[str, Any]:
        name, fmt, categories = self._checked(name, fmt, categories)
        url = check_url(url)
        identifier = uuid.uuid4().hex[:10]
        hook = {"id": identifier, "name": name, "format": fmt, "categories": categories}
        with self._lock:
            self.secrets.update({f"webhook:{identifier}": url})
            if REPLACEMENT_CATEGORY in categories:
                self._subscribe_replacements(identifier)
            self._save([*self._hooks(), hook])
        return self._public(hook)

    def update(
        self, identifier: str, name: str, url: str, fmt: str, categories: list[str]
    ) -> dict[str, Any]:
        """An empty `url` keeps the stored one: the Owner never sees it to type it again."""
        name, fmt, categories = self._checked(name, fmt, categories)
        with self._lock:
            hooks = self._hooks()
            hook = next((h for h in hooks if h["id"] == identifier), None)
            if hook is None:
                raise KeyError(identifier)
            if url:
                self.secrets.update({f"webhook:{identifier}": check_url(url)})
            if (
                REPLACEMENT_CATEGORY in categories
                and REPLACEMENT_CATEGORY not in hook["categories"]
            ):
                self._subscribe_replacements(identifier)
            hook.update(name=name, format=fmt, categories=categories)
            self._save(hooks)
        return self._public(hook)

    def remove(self, identifier: str) -> None:
        with self._lock:
            hooks = self._hooks()
            if all(h["id"] != identifier for h in hooks):
                raise KeyError(identifier)
            self._save([h for h in hooks if h["id"] != identifier])
            self.secrets.update({f"webhook:{identifier}": ""})
            with self._db:
                self._db.execute("DELETE FROM deliveries WHERE hook=?", (identifier,))
                self._db.execute("DELETE FROM replacement_cursors WHERE hook=?", (identifier,))

    # Sending ------------------------------------------------------------------------

    @staticmethod
    def _send(url: str, **request: Any) -> httpx.Response:
        with net.client(service="notify", timeout=TIMEOUT, follow_redirects=False) as http:
            return http.post(url, **request)

    def _attempt(self, hook: dict[str, Any], category: str, title: str, message: str) -> None:
        """One try; raises with the reason (never the URL) when the receiver refuses."""
        url = self.secrets.get(f"webhook:{hook['id']}")
        if not url:
            raise RuntimeError("Aucune adresse enregistrée pour ce webhook.")
        try:
            reply = self._post(url, **render(hook["format"], category, title, message))
            reply.raise_for_status()
        except httpx.HTTPStatusError as error:
            raise RuntimeError(f"Le récepteur a répondu {error.response.status_code}.") from None
        except httpx.HTTPError as error:
            raise RuntimeError(f"Le récepteur ne répond pas ({type(error).__name__}).") from None

    def test(self, identifier: str) -> dict[str, Any]:
        """Send a test notice now, once: the answer says whether it reached the URL."""
        hook = next((h for h in self._hooks() if h["id"] == identifier), None)
        if hook is None:
            raise KeyError(identifier)
        try:
            self._attempt(hook, "failures", "TorrentLinker", "Notification de test.")
        except RuntimeError as error:
            return {"ok": False, "error": str(error)}
        return {"ok": True, "error": ""}

    def notify(self, category: str, title: str, message: str = "") -> int:
        """Queue a notice for every webhook that receives the category; returns how many."""
        if category not in CATEGORIES:
            return 0
        queued = 0
        with self._lock:
            for hook in self._hooks():
                if category in hook["categories"]:
                    with self._db:
                        self._db.execute(
                            "INSERT INTO deliveries (hook,category,title,message,created) "
                            "VALUES (?,?,?,?,?)",
                            (hook["id"], category, title[:200], message[:1000], time.time()),
                        )
                    queued += 1
        if queued:
            self._wake.set()
        return queued

    def notice(self, event: str, title: str, state: str, note: str = "") -> None:
        """An app notice for the Owner (`Notifications.emit`): sent to the webhooks that
        receive its category."""
        if category := category_of(event):
            self.notify(category, title, " — ".join(x for x in (state, note) if x))

    def _queue_replacement_batches(self, hooks: dict[str, dict]) -> None:
        store = self._replacement_store
        if store is None:
            return
        for identifier, hook in hooks.items():
            if REPLACEMENT_CATEGORY not in hook["categories"]:
                continue
            cursor = self._db.execute(
                "SELECT batch FROM replacement_cursors WHERE hook=?", (identifier,)
            ).fetchone()
            if cursor is None:
                self._subscribe_replacements(identifier)
                continue
            batches = store.c411_batches_after(cursor[0])
            if not batches:
                continue
            # Queuing the deliveries and advancing this subscription are one transaction.
            # A restart replays neither a sent batch nor the gap before opt-in.
            with self._db:
                for _, removed, superseded in batches:
                    parts = []
                    if removed:
                        parts.append(
                            f"{removed} torrent retiré"
                            if removed == 1
                            else f"{removed} torrents retirés"
                        )
                    if superseded:
                        parts.append(
                            f"{superseded} nouvelle version"
                            if superseded == 1
                            else f"{superseded} nouvelles versions"
                        )
                    self._db.execute(
                        "INSERT INTO deliveries(hook,category,title,message,created) "
                        "VALUES (?,?,?,?,?)",
                        (
                            identifier,
                            REPLACEMENT_CATEGORY,
                            "Remplacements c411",
                            " · ".join(parts),
                            time.time(),
                        ),
                    )
                self._db.execute(
                    "UPDATE replacement_cursors SET batch=? WHERE hook=?",
                    (batches[-1][0], identifier),
                )

    def deliver(self) -> int:
        """Try every due delivery once; a failure waits longer, the last one is kept as
        failed with its reason. Returns how many were tried."""
        with self._lock:
            hooks = {h["id"]: h for h in self._hooks()}
            self._queue_replacement_batches(hooks)
            due = self._db.execute(
                "SELECT * FROM deliveries WHERE state='pending' AND next_at<=? ORDER BY id",
                (time.time(),),
            ).fetchall()
        for row in due:
            hook = hooks.get(row["hook"])
            try:
                if hook is None:
                    raise RuntimeError("Ce webhook n'existe plus.")
                self._attempt(hook, row["category"], row["title"], row["message"])
            except RuntimeError as error:
                attempts = row["attempts"] + 1
                final = hook is None or attempts >= ATTEMPTS
                if final:
                    logger.warning("A webhook notice could not be delivered: %s", error)
                with self._lock, self._db:
                    self._db.execute(
                        "UPDATE deliveries SET attempts=?, error=?, state=?, next_at=? WHERE id=?",
                        (
                            attempts,
                            str(error),
                            "failed" if final else "pending",
                            time.time() + self.backoff * 2 ** (attempts - 1),
                            row["id"],
                        ),
                    )
            else:
                with self._lock, self._db:
                    self._db.execute("DELETE FROM deliveries WHERE id=?", (row["id"],))
        return len(due)

    def failures(self) -> list[dict[str, Any]]:
        """The notices that never reached their webhook, newest first."""
        names = {h["id"]: h["name"] for h in self._hooks()}
        with self._lock:
            rows = self._db.execute(
                "SELECT * FROM deliveries WHERE state='failed' ORDER BY id DESC LIMIT 100"
            ).fetchall()
        return [
            {"id": r["id"], "webhook": names.get(r["hook"], ""), "category": r["category"],
             "title": r["title"], "attempts": r["attempts"], "error": r["error"],
             "at": r["created"]}
            for r in rows
        ]  # fmt: skip

    def dismiss(self, identifier: int) -> None:
        with self._lock, self._db:
            self._db.execute("DELETE FROM deliveries WHERE id=? AND state='failed'", (identifier,))

    # Worker -------------------------------------------------------------------------

    def start(self) -> None:
        def work() -> None:
            while not self._stop.is_set():
                self._wake.wait(15)
                self._wake.clear()
                try:
                    self.deliver()
                except Exception:  # noqa: BLE001 - tried again on the next round
                    logger.warning("Webhook deliveries could not run.", exc_info=True)

        self._worker = threading.Thread(target=work, daemon=True, name="webhooks")
        self._worker.start()

    def close(self) -> None:
        self._stop.set()
        self._wake.set()
        if self._worker:
            self._worker.join(timeout=5)
        with self._lock:
            self._db.close()
