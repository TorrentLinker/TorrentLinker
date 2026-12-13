"""Newznab observations for non-video follows, keyed by indexer and release address."""

from __future__ import annotations

import threading
from collections import OrderedDict
from dataclasses import asdict

import httpx

from torrentlinker.indexer import KeyRefused, RateLimited, SearchQuery
from torrentlinker.usenet_clients import UsenetClients, release_key


class NewznabObservations:
    def __init__(self, follows):
        self.follows = follows
        self.cache = OrderedDict()
        self.last_background = {}
        self.lock = threading.RLock()

    def releases(self, follow, category, *, force=False):
        from torrentlinker.follows import SEARCH_EVERY

        setup = self.follows.service.setup
        title = next(
            (follow.get(key) for key in ("title", "artist", "author") if follow.get(key)), ""
        )
        if not title or not UsenetClients(setup).enabled():
            return []
        rows = []
        for choice in setup.indexer_choices():
            if choice.get("protocol") != "usenet":
                continue
            identifier = choice["id"]
            source = setup.indexer_for(identifier)
            key = (identifier, source.url, title, category)
            now = self.follows.clock()
            with self.lock:
                prev = self.cache.get(key)
                if force or prev is None or now - prev[0] >= SEARCH_EVERY:
                    # Spread background lookups across monitor ticks even after a restart.
                    # Explicit Search and cached results remain available between ticks.
                    if not force and now - self.last_background.get(identifier, float("-inf")) < 30:
                        if prev:
                            rows.extend(prev[1])
                        continue
                    self.last_background[identifier] = now
                    try:
                        with source.background(self.follows.control.stop):
                            batch = source.search(
                                SearchQuery(q=title, categories=(category,), limit=100)
                            )
                    except (RateLimited, KeyRefused, httpx.HTTPError, ValueError):
                        batch = []
                    releases = []
                    for item in batch:
                        allowed_category = category in item.categories or (
                            category % 1000 == 0
                            and any(c // 1000 == category // 1000 for c in item.categories)
                        )
                        if not item.is_usenet or not item.download_url or not allowed_category:
                            continue
                        address = item.details_url or item.download_url
                        releases.append(
                            {
                                **asdict(item),
                                "infohash": release_key(identifier, address, source),
                                "download_url": source.redact(item.download_url),
                                "details_url": source.redact(item.details_url),
                                "metadata": {**item.metadata, "tracker": identifier},
                            }
                        )
                    self.cache[key] = now, releases
                    if len(self.cache) > 1024:
                        self.cache.popitem(last=False)
                self.cache.move_to_end(key)
                rows.extend(self.cache[key][1])
        return rows
