"""What a Request keeps of what was found for it (ADR-0037).

Demandes used to rebuild every card from the Trackers, the Indexers and the Torrent Client each
time it opened. A snapshot is taken when a Member asks, and `Requests.snapshot` keeps it with the
ask: the releases found, the catalogue card, and for a season its airing state. Demandes then
reads it back and only applies what is cheap and local. Accept checks the chosen release still
exists, and `refresh` takes the snapshot again on demand.
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Any

from torrentlinker import series_airing as airing
from torrentlinker import tracker_series_view as view
from torrentlinker.accounts import OWNER_ACTOR

log = logging.getLogger(__name__)

CARD = ("id", "title", "year", "genre", "description", "duration", "age_rating", "artwork_url")


def _card(card: dict[str, Any] | None) -> dict[str, Any] | None:
    return {key: card.get(key) for key in CARD} if card else None


class RequestSnapshots:
    # Taking one on a Member's ask never makes the Member wait (tests turn this off).
    background = True

    def __init__(self, requests: Any, media: Any, approval: Any) -> None:
        self.requests, self.media, self.approval = requests, media, approval

    # -- Taking ----------------------------------------------------------------------------

    def take(self, ids: list[str], *, wait: bool = False) -> None:
        """Take the snapshot of these pending Requests. Never raises: an ask whose snapshot
        failed is served by the review, which builds it once."""
        if self.background and not wait:
            threading.Thread(target=self._take, args=(list(ids),), daemon=True).start()
        else:
            self._take(list(ids))

    def _take(self, ids: list[str]) -> None:
        try:
            rows = []
            for identifier in ids:
                try:
                    rows.append(self.requests.get(identifier))
                except KeyError:
                    continue
            self.build(rows, self.approval.client_id)
        except Exception:  # noqa: BLE001 - the ask stands without a snapshot
            log.warning("Request snapshot not taken", exc_info=True)

    def build(self, rows: list[dict], client: str) -> dict[str, dict]:
        """Build and keep the snapshot of each pending row with a film key (one per key).
        Returns them by Request id; a row that cannot be built is left out."""
        pending = [r for r in rows if r["film"] and r["state"] == "pending"]
        if not pending:
            return {}
        index: dict[str, Any] | None = None
        states: dict[str, dict] = {}
        built: dict[str, dict] = {}
        by_film: dict[str, dict] = {}
        for row in pending:
            if row["film"] in by_film:
                built[row["id"]] = by_film[row["film"]]
                continue
            series = view.split_key(row["film"])
            seasons = self.requests.pending_seasons(series[0]) if series else []
            try:
                data = self._compute(row, client, seasons)
                if series:
                    if index is None:
                        index = {e["id"]: e for e in self.media.series_index()}
                    data.update(self._airing(row, series, client, index, seasons, states))
            except Exception:  # noqa: BLE001 - one title failing leaves the others
                log.warning("Request snapshot failed for %s", row["film"], exc_info=True)
                continue
            snapshot = {"taken": time.time(), "client": client, "film": row["film"], **data}
            self.requests.set_snapshot(row["film"], snapshot)
            by_film[row["film"]] = built[row["id"]] = snapshot
        return built

    def refresh(self, ids: list[str], client: str) -> int:
        """Take the snapshot again for the pending Requests among these, searching every
        Indexer afresh. Returns how many film keys were rebuilt."""
        rows = []
        for identifier in ids:
            try:
                row = self.requests.get(identifier)
            except KeyError:
                continue
            if row["state"] == "pending" and row["film"]:
                rows.append(row)
        return len({s["film"] for s in self.build(rows, client).values()})

    # -- Computing: what the review used to compute on every opening ----------------------------

    def _compute(self, row: dict, client: str, seasons: list[int]) -> dict[str, Any]:
        media, approval = self.media, self.approval
        data: dict[str, Any] = {"releases": []}
        approval.forget(row["film"], client)  # a snapshot is a fresh look at the Indexers
        if view.split_key(row["film"]):
            found = view.approver_choices(
                media, client, row["film"], seasons, media.series_score(client),
                media.series_order(client),
            )  # fmt: skip
            if found:
                found["catalogue"] = _card(found["catalogue"])
                data.update(
                    found, below_threshold=False, in_library=False, film_id=found["series_id"]
                )
            else:
                # A series no Catalogue holds: the releases come from every Indexer.
                live = approval.live_choices(row, client, seasons)
                if live:
                    data.update(live, below_threshold=False, in_library=False)
        else:
            try:
                film = media.tracker_film_detail(
                    client, media.setup(client), OWNER_ACTOR, row["film"]
                )
            except KeyError:
                film = None
            if film:
                data.update(
                    catalogue=_card(film), releases=film["releases"],
                    preselected=film["tracker"]["hash"], below_threshold=film["below_threshold"],
                    in_library=film["in_library"], film_id=film["id"],
                )  # fmt: skip
            have = {r["hash"] for r in data["releases"]}
            extra = [r for r in approval.live_releases(row, client) if r["hash"] not in have]
            if extra:
                data["releases"] = [*data["releases"], *extra]
                data["preselected"] = approval.preselect(data["releases"], client)
            if not film:
                data.setdefault("below_threshold", False)
                data.setdefault("in_library", False)
        if row["infohash"]:
            self._score_chosen(row, client, data)
        return data

    def _score_chosen(self, row: dict, client: str, data: dict[str, Any]) -> None:
        media = self.media
        try:
            entry = media.tracker_entry(client, row["infohash"])
            data["score"] = media._score(
                media.agent.setup.settings.release_score,
                row["release"],
                row["chosen_size"] or row["size"],
                entry.get("facts") or {},
            ).get("score")
            if not any(r["hash"] == row["infohash"] for r in data["releases"]):
                data["releases"].append({**entry["release"], "score": data["score"]})
        except ValueError:
            pass

    def _airing(
        self,
        row: dict,
        series: tuple[str, int],
        client: str,
        index: dict[str, Any],
        seasons: list[int],
        states: dict[str, dict],
    ) -> dict[str, Any]:
        """A season's airing state, its episodes out, and what `infer_scope` needs."""
        entry = index.get(series[0])
        if entry is None:
            return {}
        if series[0] not in states:
            states[series[0]] = airing.entry_states(self.media, client, entry, set(seasons))
        state = states[series[0]].get(series[1])
        found: dict[str, Any] = {
            "tmdb": str(entry["tmdb"] or ""),
            "known": sorted(airing.known_seasons(entry["releases"])),
        }
        if state:
            if state["kind"] != "pack":
                found["airing"] = state["kind"]
            if state["episodes"]:
                found["episodes"] = state["episodes"]
        return found

    # -- Reading ---------------------------------------------------------------------------

    def serve(self, row: dict, snapshot: dict | None, client: str, profile: Any) -> None:
        """Put a snapshot on a review entry as the page reads it. Only the cheap, local
        comparison with the Owner's Zen profile happens here."""
        from torrentlinker.request_catalogue import catalogue_card, compare_release

        row["score"] = None
        row["releases"] = []
        row["artwork_url"] = ""
        if snapshot is None:
            return
        pending = row["state"] == "pending"
        for key in ("below_threshold", "in_library", "film_id", "series_id", "season", "tmdb"):
            if key in snapshot:
                row[key] = snapshot[key]
        if snapshot.get("catalogue"):
            row["catalogue"] = catalogue_card(snapshot["catalogue"], client)
        row["artwork_url"] = (row.get("catalogue") or {}).get("artwork_url", "")
        kept = snapshot.get("releases") or []
        if row["infohash"]:
            match = next((r for r in kept if r["hash"] == row["infohash"]), None)
            row["score"] = snapshot.get("score") if pending else (match or {}).get("score")
        if not pending:
            return  # an answered row keeps its stored release (name, size, events), no more
        if "preselected" in snapshot:
            row["preselected"] = snapshot["preselected"]
        for key in ("airing", "episodes"):
            if key in snapshot:
                row[key] = snapshot[key]
        row["releases"] = [compare_release(r, profile) for r in kept]
