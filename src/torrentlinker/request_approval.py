"""Send an approved release through the same checked queue as an Owner's download."""

from __future__ import annotations

import threading
from pathlib import Path

from torrentlinker.download_queue import entries
from torrentlinker.member_requests import Release
from torrentlinker.profile import account_margin
from torrentlinker.request_catalogue import catalogue_card, compare_release
from torrentlinker.web.operations import JobRequest


class RequestApproval:
    def __init__(self, media):
        self.media = media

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
        self, storage, row, client: str, infohash: str, destination: str, *, retry: bool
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
            # A hash-bound request keeps its original size if the catalogue entry expires.
            if infohash != row["infohash"]:
                raise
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
        if destination:
            queued = self.media.tracker_enqueue(client_id, setup, infohash, Path(destination))
        else:
            queued = self.media.tracker_enqueue(client_id, setup, infohash)
        result = self.media.agent.for_client(client_id).run(
            JobRequest(kind="send-queue", hashes=[infohash], tracker_id=queued["tracker"]),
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
        clients: dict[str, tuple[dict, dict] | None] = {}
        for row in rows:
            client = row.get("client_id") or self.client_id
            if client not in clients:
                try:
                    torrents = {
                        t.hash.lower(): t
                        for t in self.media.setup(client).client().torrents(with_files=False)
                    }
                    clients[client] = torrents, self.media._library_films(client)
                except Exception:
                    clients[client] = None
            observed = clients[client]
            if observed is None:
                continue
            torrents, films = observed
            torrent = torrents.get(row["infohash"])
            if torrent is None:
                continue
            state = (
                "available"
                if torrent.progress >= 1 and film_key(row["title"], row["year"]) in films
                else "downloading"
            )
            if state != row["state"]:
                requests.move(row["id"], state, "")
