"""A Torznab Indexer other than c411: its own key, caps and pacer (ADR-0024).

c411 keeps `indexer.Indexer`, with its hourly budget and key slots. These Indexers have
no budget of ours; each obeys its own rate limit and `Retry-After`.
"""

from __future__ import annotations

import hashlib
import threading
import time
import xml.etree.ElementTree as ET
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import urlencode

import httpx

from torrentlinker import net
from torrentlinker.indexer import (
    FOREGROUND_PATIENCE,
    MAX_RETRIES,
    NEWZNAB_NS,
    TORZNAB_NS,
    Candidate,
    Caps,
    KeyRefused,
    RateLimited,
    SearchMode,
    SearchQuery,
    _parse_items,
    parse_caps,
)
from torrentlinker.ratelimit import Pacer, cancellable_sleep
from torrentlinker.torrent_meta import verify_descriptor

DEFAULT_RETRY_AFTER = 30.0


class IndexerKeyRefused(KeyRefused):
    """An Indexer other than c411 refused its API key."""

    def __init__(self, name: str, status: int) -> None:
        Exception.__init__(
            self,
            f"{name or 'The Indexer'} refused the API key (HTTP {status}): check it in Settings",
        )
        self.status = status
        self.key_number = 1
        self.scope = ""


class IndexerBanned(KeyRefused):
    """A Tracker's Indexer answered 403: the account or key is refused, not merely expired."""

    def __init__(self, name: str, status: int = 403) -> None:
        Exception.__init__(
            self,
            f"{name or 'The Indexer'} refused the request (HTTP {status}): "
            "the account may be banned, check the site",
        )
        self.status = status
        self.key_number = 1
        self.scope = ""


class IndexerMaintenance(RateLimited):
    """A Tracker's Indexer is in maintenance (a 503 that says so): wait, don't count a failure."""

    def __init__(self, name: str, retry_after: float) -> None:
        Exception.__init__(self, f"{name or 'The Indexer'} is in maintenance")
        self.retry_after = retry_after


def is_maintenance(response: httpx.Response) -> bool:
    """A 503 coded as maintenance, by its body or header; any other 503 is transient."""
    if response.status_code != 503:
        return False
    if "X-Maintenance" in response.headers:
        return True
    try:
        return "maintenance" in response.text[:2000].lower()
    except (httpx.ResponseNotRead, UnicodeDecodeError):
        return False


@dataclass(frozen=True)
class Page:
    """One page of a listing: its items and where the Indexer says it stands."""

    items: list[Candidate]
    offset: int | None
    total: int | None


def parse_page(xml: str) -> Page:
    """Items and paging of a Torznab listing. Newznab's and Torznab's namespaces may each
    carry a `response` element with the same numbers: the first found is used, never both."""
    root = ET.fromstring(xml)
    offset = total = None
    for tag in (f"{NEWZNAB_NS}response", f"{TORZNAB_NS}response", "response"):
        element = root.find(f".//{tag}")
        if element is not None:
            offset = _number(element.get("offset"))
            total = _number(element.get("total"))
            break
    return Page(_parse_items(xml), offset, total)


def _number(value: str | None) -> int | None:
    return int(value) if value and value.isdigit() else None


def retry_after(response: httpx.Response, fallback: float = DEFAULT_RETRY_AFTER) -> float:
    """Seconds a 429 asks to wait: `Retry-After` as a number or an HTTP date."""
    value = response.headers.get("Retry-After", "").strip()
    try:
        return max(float(value), 0.0)
    except ValueError:
        pass
    try:
        when = parsedate_to_datetime(value)
        return max((when if when.tzinfo else when.replace(tzinfo=UTC)).timestamp() - time.time(), 0)
    except (TypeError, ValueError, IndexError):
        return fallback


class TorznabIndexer:
    def __init__(
        self,
        url: str,
        api_key: str,
        name: str = "",
        http: httpx.Client | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
        tracker: str = "",
        cache: Any = None,
    ) -> None:
        self.url, self.api_key, self.name = url, api_key, name
        # A Store keeping fetched .torrent files (private, mode 0600): a Tracker's torrent
        # embeds the account's passkey, so it is a secret and is fetched at most once.
        self._cache = cache
        # Marks its Candidates with the Indexer they came from, and tells expired keys, bans
        # and maintenance apart (ADR-0025, ADR-0032).
        self.tracker = tracker
        self._fallback = DEFAULT_RETRY_AFTER
        self._http = http or net.client(service="trackers", timeout=30, follow_redirects=True)
        self._sleep = sleep
        self.pacer = Pacer(clock, sleep)
        self._timeouts = net.TrackerTimeouts(clock)
        self._caps_lock = threading.Lock()
        self._modes: dict[SearchMode, set[str]] | None = None
        self._thread = threading.local()

    def background(self, stop: threading.Event | None = None):
        """Searches of a job may wait out a rate limit; cancellation interrupts the wait."""
        return _Context(self._thread, True, stop)

    def caps(self) -> Caps:
        return parse_caps(self._get({"t": "caps"}))

    def supported_modes(self) -> dict[SearchMode, set[str]] | None:
        with self._caps_lock:
            if self._modes is None:
                try:
                    self._modes = self.caps().modes
                except (httpx.HTTPError, KeyRefused, ET.ParseError, RateLimited):
                    return None
            return self._modes

    def search(self, query: SearchQuery) -> list[Candidate]:
        found = _parse_items(self._get(query.params()))
        # A Tracker's Candidates say so; a search-only Indexer's stay unmarked.
        return [replace(c, tracker=self.tracker) for c in found] if self.tracker else found

    def fetch_torrent(self, candidate: Candidate, *, retry: bool = True) -> bytes:
        """The Candidate's .torrent, through the same pacer as its searches. A cached copy is
        used first: a download may count against the account."""
        if (cached := self.cached_torrent(candidate)) is not None:
            return cached
        url = candidate.download_url
        if "apikey=" not in url:
            url += ("&" if "?" in url else "?") + urlencode({"apikey": self.api_key})
        try:
            response = self._send(url, None)
        except httpx.UnsupportedProtocol as exc:
            if "magnet://" not in str(exc):
                raise
            raise ValueError(
                f"{self.tracker or self.name or 'The Indexer'} provided only a magnet link. "
                "A .torrent file is required to verify local files."
            ) from None
        if response.url.scheme == "magnet":
            raise ValueError(
                f"{self.tracker or self.name or 'The Indexer'} provided only a magnet link. "
                "A .torrent file is required to verify local files."
            )
        data = response.content
        if not data.startswith(b"d"):
            raise ValueError(f"{self.name or 'The Indexer'} did not return a .torrent file")
        if self._cache and candidate.infohash:
            verify_descriptor(data, candidate.infohash)
        self.keep_torrent(candidate, data)
        return data

    def fetch_nzb(self, candidate: Candidate) -> bytes:
        """The Candidate's NZB, through the same pacer as its searches. Nothing is kept: an NZB
        is read once and handed to the Usenet client."""
        url = candidate.download_url
        if "apikey=" not in url:
            url += ("&" if "?" in url else "?") + urlencode({"apikey": self.api_key})
        data = self._send(url, None).content
        if b"<nzb" not in data[:4096]:
            raise ValueError(f"{self.name or 'The Indexer'} did not return an NZB file")
        return data

    def _torrent_key(self, candidate: Candidate) -> str:
        """The cache name of a torrent: its Tracker (or Indexer) and its address, no key."""
        scope = self.tracker or self.url
        return hashlib.sha1(f"{scope}|{self.redact(candidate.download_url)}".encode()).hexdigest()

    @property
    def caches_descriptors(self) -> bool:
        return self._cache is not None

    def cached_torrent(self, candidate: Candidate) -> bytes | None:
        return self._cache.cached_torrent(self._torrent_key(candidate)) if self._cache else None

    def keep_torrent(self, candidate: Candidate, data: bytes) -> None:
        if self._cache and self.cached_torrent(candidate) is None:
            self._cache.cache_torrent(self._torrent_key(candidate), data)

    def next_request_in(self) -> float:
        return self.pacer.next_in()

    def redact(self, text: str) -> str:
        return text.replace(self.api_key, "[secret]") if self.api_key else text

    def unredact(self, text: str) -> str:
        return text.replace("[secret]", self.api_key) if self.api_key else text

    @property
    def is_c411(self) -> bool:
        return False

    def _get(self, params: dict[str, str]) -> str:
        return self._send(self.url, params).text

    def _send(self, url: str, params: dict[str, str] | None) -> httpx.Response:
        background = getattr(self._thread, "background", False)
        stop = getattr(self._thread, "stop", None)
        waits = 0
        while True:
            self._timeouts.check(url)
            wait = self.pacer.next_in()
            if not background and wait > FOREGROUND_PATIENCE:
                raise RateLimited(wait)
            with self.pacer.turn(background, stop, lambda: self._timeouts.check(url)):
                response = self._http.get(
                    url, params={**params, "apikey": self.api_key} if params is not None else None
                )
                self.pacer.observe(response.headers)
                self._timeouts.observe(url, response)
            if response.status_code == 429:
                wait = retry_after(response, self._fallback)
                self.pacer.rest(wait)
                self.pacer.adopt_refusal(response.headers)
                if not background and wait > FOREGROUND_PATIENCE or waits >= MAX_RETRIES:
                    raise RateLimited(wait)
                waits += 1
                cancellable_sleep(wait, stop, self._sleep)
                continue
            if self.tracker and is_maintenance(response):
                wait = retry_after(response, 600.0)
                self.pacer.rest(wait)
                raise IndexerMaintenance(self.name, wait)
            if self.tracker and response.status_code == 403:
                raise IndexerBanned(self.name)
            if response.status_code in (401, 403):
                raise IndexerKeyRefused(self.name, response.status_code)
            try:
                return response.raise_for_status()
            except httpx.HTTPStatusError as e:
                raise httpx.HTTPStatusError(
                    self.redact(str(e)), request=e.request, response=e.response
                ) from None


class _Context:
    def __init__(self, local: threading.local, background: bool, stop: threading.Event | None):
        self.local, self.background, self.stop = local, background, stop

    def __enter__(self) -> None:
        self.before = (getattr(self.local, "background", False), getattr(self.local, "stop", None))
        self.local.background, self.local.stop = self.background, self.stop

    def __exit__(self, *exc: object) -> None:
        self.local.background, self.local.stop = self.before
