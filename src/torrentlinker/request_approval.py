"""Send an approved release through the same checked queue as an Owner's download."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from torrentlinker.download_queue import entries
from torrentlinker.member_requests import Release
from torrentlinker.profile import account_margin
from torrentlinker.request_catalogue import catalogue_card, compare_release
from torrentlinker.web.operations import JobRequest

LIVE_KEPT = 300  # a live search of every Indexer is kept this long per title, in seconds


def _plain(text: str) -> str:
    import re
    import unicodedata

    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().casefold()
    return re.sub(r"[^a-z0-9]+", " ", text).strip()


class RequestApproval:
    def __init__(self, media):
        self.media = media
        # The Follows object, which knows how to search every Indexer (set by the app).
        self.follows: Callable[[], Any] = lambda: None
        self._live: dict[tuple, tuple[float, list[dict]]] = {}

    @property
    def client_id(self):
        return self.media.agent.setup.settings.default_client_id

    def release(self, infohash: str, client_id: str = "") -> Release:
        entry = self.media.tracker_entry(client_id or self.client_id, infohash)
        best, facts = entry["release"], entry.get("facts") or {}
        return Release(
            best["hash"],
            best["name"],
            int(best["size"]),
            facts.get("title") or entry.get("title") or best["name"],
            str(facts.get("year") or entry.get("year") or ""),
        )

    # -- Releases of a TMDb title from every Indexer (ADR-0033) -------------------------------

    def _order(self, client: str) -> list[str]:
        return [c["id"] for c in self.media.setup(client).indexer_choices()]

    def _ranked(self, release: dict, order: list[str]) -> tuple:
        """ReleaseScore first, then the Owner's Indexer order, then seeders (ADR-0025)."""
        site = release.get("tracker") or "c411"
        place = order.index(site) if site in order else len(order)
        score = release.get("score")
        return (score if score is not None else -1, -place, release.get("seeders") or 0)

    def preselect(self, releases: list[dict], client: str) -> str:
        """The release the Approver starts on: the best ReleaseScore."""
        order = self._order(client)
        return max(releases, key=lambda r: self._ranked(r, order))["hash"] if releases else ""

    def _scored(self, release: dict, title: str, year: str, kind: str) -> dict:
        try:
            found = self.media._score(
                self.media.agent.setup.settings.release_score,
                release["name"],
                release["size"],
                {"title": title, "year": year, "kind": kind},
            )
        except Exception:  # noqa: BLE001 - an unreadable name has no score
            found = {}
        return {**release, "score": found.get("score"), "color": found.get("color", "")}

    def forget(self, film: str, client: str) -> None:
        """Drop the kept live search of a title, so the next one asks the Indexers again."""
        self._live.pop((client, film), None)

    def live_releases(self, row: dict, client: str, *, fresh: bool = False) -> list[dict]:
        """A title's releases on every Indexer, by live search, scored; kept for a few minutes
        so reading the review does not search again. An Indexer that cannot answer is left out."""
        key = (client, row["film"])
        kept = self._live.get(key)
        if kept and not fresh and time.monotonic() - kept[0] < LIVE_KEPT:
            return kept[1]
        follows = self.follows()
        if follows is None:
            return []
        try:
            from torrentlinker import tracker_series_view as view

            series = view.split_key(row["film"])
            found = (
                self._live_series(follows, row, series[1])
                if series
                else self._live_film(follows, row)
            )
        except Exception:  # noqa: BLE001 - the picker still shows the Catalogue's releases
            found = []
        self._live[key] = (time.monotonic(), found)
        return found

    def _live_film(self, follows, row: dict) -> list[dict]:
        tmdb = row["film"][5:] if row["film"].startswith("tmdb-") else ""
        asked = {
            "tmdb": tmdb, "title": row["title"], "original_title": "", "year": row["year"],
            "imdb": "",
        }  # fmt: skip
        rows, _errors = follows._live(asked, background=False)
        return [
            self._scored(
                {
                    "hash": r["hash"],
                    "name": r["name"],
                    "size": r["size"],
                    "seeders": r["seeders"],
                    "category": (r["categories"] or [2000])[0],
                    "tracker": r["indexer"],
                    "download_url": r["download_url"],
                    "published_at": r["published_at"],
                    "source": "search",
                },
                row["title"],
                row["year"],
                "movie",
            )  # fmt: skip
            for r in rows
        ]

    def _live_series(self, follows, row: dict, season: int) -> list[dict]:
        import re

        from torrentlinker.indexer import KeyRefused, RateLimited, SearchQuery
        from torrentlinker.tracker_series import parse_series_release

        setup = self.media.agent.setup
        title = row["title"].split(" · saison")[0]
        tmdb = row["film"].split(":")[0][3:]
        found: dict[str, dict] = {}
        for choice in setup.indexer_choices():
            try:
                source = setup.indexer_for(choice["id"])
                results = source.search(SearchQuery(q=title, categories=(5000,), limit=100))
            except (RateLimited, KeyRefused, ValueError, KeyError, OSError):
                continue
            except Exception:  # noqa: BLE001 - an Indexer down never hides the others
                continue
            for c in results:
                infohash = (c.infohash or "").lower()
                if not re.fullmatch(r"[a-f0-9]{40}", infohash) or not c.download_url:
                    continue
                if c.download_url.startswith("magnet:") or infohash in found:
                    continue
                parsed = parse_series_release(c.title)
                covers = parsed.seasons or ([parsed.season] if parsed.season else [])
                whole = parsed.pack == "season" and season in covers
                whole = whole or (parsed.pack == "complete" and (not covers or season in covers))
                by_id = str(c.metadata.get("tmdbid") or "") == tmdb
                if not whole or not (by_id or _plain(c.title).startswith(_plain(title))):
                    continue
                found[infohash] = self._scored(
                    {
                        "hash": infohash, "name": c.title, "size": c.size,
                        "seeders": c.seeders, "category": (c.categories or (5000,))[0],
                        "tracker": choice["id"], "download_url": source.redact(c.download_url),
                        "published_at": c.published_at, "source": "search",
                        "kind": "complete" if parsed.pack == "complete" else "season",
                        "covers": list(covers) or [season],
                    },
                    title, row["year"], "tv",
                )  # fmt: skip
        return list(found.values())

    def live_choices(self, row: dict, client: str, siblings: list[int]) -> dict | None:
        """What `approver_choices` gives for a season Request: the live releases covering at
        least one pending season, and the pre-selected one."""
        releases = [r for r in self.live_releases(row, client) if set(r["covers"]) & set(siblings)]
        if not releases:
            return None
        return {"releases": releases, "preselected": self.preselect(releases, client)}

    def live_release(self, row: dict, infohash: str, client: str) -> dict | None:
        return next((r for r in self.live_releases(row, client) if r["hash"] == infohash), None)

    def send_live(self, found: dict, client_id: str, destination: str = "") -> None:
        """Queue and send a release a live search found on any Indexer, through the same
        checked queue as a Catalogue release."""
        client_id = client_id or self.client_id
        infohash = found["hash"]
        if self.receipt(client_id, infohash, destination):
            return
        setup = self.media.setup(client_id)
        for entry in entries(setup.store):
            if entry.candidate.infohash != infohash:
                continue
            if entry.status == "uncertain" or entry.status == "failed" and not entry.retry_safe:
                raise ValueError("Check the Torrent Client before retrying this uncertain send.")
            if entry.status in {"refused", "failed"}:
                setup.store.download_outcome(entry.key, "queued")
        self.follows()._enqueue(
            {"client": client_id, "id": "request"},
            {
                "hash": infohash, "name": found["name"], "size": found["size"],
                "seeders": found["seeders"], "indexer": found["tracker"],
                "download_url": found["download_url"], "categories": [found["category"]],
                "published_at": found.get("published_at"),
            },
            Path(destination) if destination else None,
        )  # fmt: skip
        result = self.media.agent.for_client(client_id).run(
            JobRequest(kind="send-queue", hashes=[infohash], tracker_id="c411"),
            threading.Event(),
            lambda _p: None,
        )
        if not any(r["hash"] == infohash and r["outcome"] == "sent" for r in result["rows"]):
            raise ValueError(
                "The Torrent Client did not confirm this download. Check the queue before retrying."
            )

    def choices(self, query: str, client_id: str = "") -> list[dict]:
        """Search tracker films and cache their authoritative release details for approval."""
        import time
        from dataclasses import asdict

        from torrentlinker.media_tracker import film_key
        from torrentlinker.torrent_search import native_search

        client = client_id or self.client_id
        setup = self.media.setup(client)
        profile = setup.settings.zen
        query = query.strip()
        found = {}
        if query:
            films = self.media.tracker_films(client, setup, q=query, choose=True, limit=100)
            for film in films["rows"]:
                card = catalogue_card(self.media._film_card(film, True), client)
                for release in film["releases"]:
                    found[release["hash"]] = {
                        **compare_release(release, profile),
                        "catalogue": card,
                    }
                    if len(found) == 100:
                        return list(found.values())
        searched = set()
        if query and not found:
            import httpx

            from torrentlinker.indexer import KeyRefused, RateLimited

            try:
                page = native_search(setup.indexer(), {"name": query, "category": "1"})
            except (httpx.HTTPError, KeyRefused, RateLimited, ValueError):
                # Saved releases remain usable when C411 cannot answer the optional live search.
                page = None
            grouped = self.media._tracker_cache(client, "tracker-new")
            changed = set()
            for candidate in page.rows if page else []:
                facts = page.details.get(candidate.infohash or "") if page else None
                if not facts or facts.kind != "movie" or not facts.title:
                    continue
                key = film_key(facts.title, str(facts.year or ""))
                entry = grouped.setdefault(
                    key,
                    {
                        "title": facts.title,
                        "year": str(facts.year or ""),
                        "facts": asdict(facts),
                        "releases": [],
                    },
                )
                entry["at"] = time.time()
                entry["releases"] = [
                    r for r in entry["releases"] if r["hash"] != candidate.infohash
                ]
                entry["releases"].append(
                    {
                        "hash": candidate.infohash,
                        "name": candidate.title,
                        "size": candidate.size,
                        "seeders": candidate.seeders,
                        "category": candidate.categories[0] if candidate.categories else None,
                        "published_at": candidate.published_at,
                    }
                )
                changed.add(key)
                searched.add(candidate.infohash)
            for key in changed:
                self.media._tracker_save(client, "tracker-new", key, grouped[key])
        for kind in ("tracker-new", "tracker-upgrade"):
            for entry in self.media._tracker_cache(client, kind).values():
                for release in entry.get("releases") or []:
                    if (
                        release["hash"] not in searched
                        and query.casefold()
                        not in (entry.get("title", "") + " " + release["name"]).casefold()
                    ):
                        continue
                    score = self.media._score(
                        self.media.agent.setup.settings.release_score,
                        release["name"],
                        release["size"],
                        entry.get("facts") or {},
                    )
                    card = catalogue_card(
                        {
                            "id": release["hash"],
                            "title": entry.get("title"),
                            "year": entry.get("year"),
                            "description": (entry.get("facts") or {}).get("overview"),
                            "artwork_url": (entry.get("facts") or {}).get("poster_url"),
                        },
                        client,
                    )
                    found.setdefault(
                        release["hash"],
                        {
                            **compare_release({**release, "score": score.get("score")}, profile),
                            "catalogue": card,
                        },
                    )
        return list(found.values())[:100]

    def received_folder(self, client_id: str, infohash: str) -> str | None:
        """Map the confirmed client receipt back to the local folder namespace."""
        from torrentlinker.paths import PathMapper

        setup = self.media.setup(client_id)
        for torrent in setup.client().torrents(with_files=False):
            if torrent.hash.lower() != infohash:
                continue
            return PathMapper(setup.settings.path_mappings).to_local(str(torrent.save_path))
        return None

    def receipt(self, client_id: str, infohash: str, destination: str) -> bool:
        folder = self.received_folder(client_id, infohash)
        if folder is None:
            return False
        if destination and Path(folder) != Path(destination):
            raise ValueError("This torrent already exists in a different Download Folder.")
        return True

    def placement(
        self,
        storage,
        row,
        client: str,
        infohash: str,
        destination: str,
        *,
        retry: bool,
        live: dict | None = None,
    ) -> tuple[str, bool]:
        """Resolve an approver's target before claiming the quota or starting a new send."""
        if not infohash:
            raise ValueError("Choose a release first.")
        if retry:
            if not destination:
                # Older requests stored neither the folder nor a receipt. Look for the
                # original download before falling back to the current verified default.
                destination = self.received_folder(client, infohash) or ""
                if not destination:
                    queued = {
                        str(e.folder)
                        for e in entries(self.media.setup(client).store)
                        if e.candidate.infohash == infohash
                    }
                    if len(queued) > 1:
                        raise ValueError("Choose the original queued Download Folder.")
                    destination = next(iter(queued), "")
            if destination and self.receipt(client, infohash, destination):
                return destination, True

        try:
            release = self.media.tracker_entry(client, infohash)["release"]
        except ValueError:
            if live is not None:  # a release found live on an Indexer, not in a Catalogue
                release = {"size": live["size"], "category": live.get("category")}
            # A hash-bound request keeps its original size if the catalogue entry expires.
            elif infohash != row["infohash"]:
                raise
            else:
                release = {"size": row["chosen_size"] or row["size"], "category": None}
        snapshot = storage.snapshot(client, release.get("category"))
        if destination:
            option = next(
                (d for d in snapshot["destinations"] if d["local_path"] == destination), None
            )
        else:
            option = next(
                (d for d in snapshot["destinations"] if d["id"] == snapshot["selected_id"]), None
            )
        if option and option.get("verify_on_accept"):
            destination_id = option["id"]
            storage.verify_destination(client, destination_id)
            snapshot = storage.snapshot(client, release.get("category"), destination_id)
            option = next((d for d in snapshot["destinations"] if d["id"] == destination_id), None)
        if not option or not option["verified"]:
            raise ValueError("The selected destination has no current verified measurement.")
        disk = next((d for d in snapshot["disks"] if d["id"] == option["disk_id"]), None)
        if not disk or disk["stale"] or disk["available_bytes"] is None:
            raise ValueError("The selected destination has no current verified measurement.")
        if disk["available_bytes"] < release["size"]:
            raise ValueError("The release exceeds the available space on this destination.")
        return option["local_path"], False

    def send(self, infohash: str, client_id: str = "", destination: str = "") -> None:
        client_id = client_id or self.client_id
        setup = self.media.setup(client_id)
        if self.receipt(client_id, infohash, destination):
            return  # A lost receipt or retried Request must not add the torrent twice.
        matching = [e for e in entries(setup.store) if e.candidate.infohash == infohash]
        for entry in matching:
            if destination and Path(destination) != entry.folder:
                raise ValueError("This torrent is already queued for another destination.")
            if entry.status == "uncertain" or entry.status == "failed" and not entry.retry_safe:
                raise ValueError("Check the Torrent Client before retrying this uncertain send.")
            if entry.status in {"refused", "failed"}:
                setup.store.download_outcome(entry.key, "queued")
        try:
            if destination:
                queued = self.media.tracker_enqueue(client_id, setup, infohash, Path(destination))
            else:
                queued = self.media.tracker_enqueue(client_id, setup, infohash)
            tracker = queued["tracker"]
        except ValueError as error:
            gone = "no longer suggested" in str(error)
            if not matching or not gone:  # a live release is already queued when retried
                raise
            tracker = "c411"
        result = self.media.agent.for_client(client_id).run(
            JobRequest(kind="send-queue", hashes=[infohash], tracker_id=tracker),
            threading.Event(),
            lambda _p: None,
        )
        if not any(r["hash"] == infohash and r["outcome"] == "sent" for r in result["rows"]):
            raise ValueError(
                "The Torrent Client did not confirm this download. Check the queue before retrying."
            )

    def margin(self, pending: int, client_id: str = "") -> dict:
        setup = self.media.agent.setup
        state = setup.profile_workspace().state()
        from torrentlinker.trackers import tracker_of_url

        client_id = client_id or self.client_id
        transfers = []
        unavailable = []
        unknown = 0
        for profile_client in setup.settings.client_profiles:
            if not profile_client.enabled:
                continue
            try:
                torrents = self.media.setup(profile_client.id).client().torrents(with_files=False)
                for t in torrents:
                    if t.progress >= 1:
                        continue
                    sites = (tracker_of_url(url) for url in (*t.trackers, t.tracker))
                    remaining = max(0, int(t.size * (1 - t.progress)))
                    if any(site and site.id == "c411" for site in sites):
                        transfers.append(
                            {
                                "hash": t.hash.lower(),
                                "size": remaining,
                                "name": t.name,
                                "client_id": profile_client.id,
                            }
                        )
                    elif not (t.tracker or any(t.trackers)):
                        unknown += remaining
            except Exception:
                unavailable.append(profile_client.id)
        ongoing = None if unavailable or unknown else sum(t["size"] for t in transfers)
        return {
            **account_margin(state),
            "downloading": ongoing,
            "pending": pending,
            "transfers": transfers,
            "unattributed_bytes": unknown,
            "unavailable_clients": unavailable,
            "client_id": client_id or self.client_id,
        }

    def refresh(self, requests) -> None:
        from torrentlinker.media_tracker import film_key

        requests.link_films(self.media.film_of_release)
        rows = [r for r in requests.review(group=False) if r["state"] in {"sent", "downloading"}]
        if not rows:
            return
        from torrentlinker.tracker_series_view import split_key

        torrents_of: dict[str, dict | None] = {}
        films_of: dict[str, dict] = {}
        for row in rows:
            client = row.get("client_id") or self.client_id
            if client not in torrents_of:
                try:
                    torrents_of[client] = {
                        t.hash.lower(): t
                        for t in self.media.setup(client).client().torrents(with_files=False)
                    }
                except Exception:
                    torrents_of[client] = None
            torrents = torrents_of[client]
            if torrents is None:
                continue
            torrent = torrents.get(row["infohash"])
            if torrent is None:
                continue
            if torrent.progress < 1:
                state = "downloading"
            elif row["origin"] == "follow" or split_key(row.get("film")) is not None:
                state = "available"  # a followed release or a season: its complete torrent
            else:
                # A film is available once the Library holds it. Read the library only now:
                # a full read every 15 s held the media lock for every page.
                if client not in films_of:
                    try:
                        films_of[client] = self.media._library_films(client)
                    except Exception:
                        films_of[client] = {}
                known = film_key(row["title"], row["year"]) in films_of[client]
                state = "available" if known else "downloading"
            if state != row["state"]:
                requests.move(row["id"], state, "")
