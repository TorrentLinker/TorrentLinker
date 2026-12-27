"""Owner Torrents panel service shared by desktop and Web."""

from __future__ import annotations

import re
import secrets
import threading
import time
from collections.abc import Callable, Iterable
from contextlib import nullcontext
from dataclasses import asdict, dataclass
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

from torrentlinker.seeding import indexer_torrents
from torrentlinker.torrent_management import manage, peer_count_order, safe_error, tracker_group
from torrentlinker.web.operations import JobRequest, Operations
from torrentlinker.zen import weight


class TorrentQuery(BaseModel):
    client_id: str = ""
    q: str = ""
    sort: Literal[
        "name",
        "client_name",
        "status",
        "size",
        "progress",
        "download",
        "upload",
        "ratio",
        "eta",
        "note",
        "zen",
        "weight",
        "seeds",
        "peers",
        "seedtime",
    ] = "name"
    descending: bool = False
    offset: int = Field(default=0, ge=0)
    limit: int = Field(default=100, ge=1)
    tracker: str = ""
    state: str = ""
    category: str = ""
    tag: str = ""
    scope: Literal["", "c411", "other"] = ""
    size_min: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    size_max: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    note_min: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    zen_min: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    weight_min: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    seed_max: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    days_min: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    # False answers from what was last read, at once: a filter, an order or a scroll does not
    # wait for a slow client.
    fresh: bool = True
    # The torrent whose details are open (« client:hash »), told even out of the rows asked for.
    focus: str = ""
    # Only these torrents (RSS opens Torrents on the ones a feed already has in a client).
    hashes: list[str] = Field(default_factory=list, max_length=1000)

    @field_validator("hashes")
    @classmethod
    def info_hashes(cls, hashes: list[str]) -> list[str]:
        if not all(re.fullmatch(r"[0-9a-fA-F]{40}", h) for h in hashes):
            raise ValueError("Invalid torrent hash.")
        return [h.lower() for h in hashes]


class TorrentInstance(BaseModel):
    client_id: str = Field(min_length=1)
    hash: str = Field(pattern=r"^[a-fA-F0-9]{40}$")

    @field_validator("hash")
    @classmethod
    def lower_hash(cls, value: str) -> str:
        # Client listings name torrents by lower-case hash.
        return value.lower()


class TorrentAction(BaseModel):
    action: Literal[
        "pause",
        "resume",
        "recheck",
        "remove",
        "delete",
        "skip_files",
        "want_files",
        "reannounce",
        "limits",
        "category",
        "location",
    ]
    items: list[TorrentInstance] = Field(min_length=1)
    file_indexes: list[int] = Field(default_factory=list, max_length=10000)
    download_limit: int = Field(default=0, ge=0)
    upload_limit: int = Field(default=0, ge=0)
    category: str = Field(default="", max_length=200)
    tags: list[str] = Field(default_factory=list, max_length=50)
    path: str = Field(default="", max_length=4096)
    token: str = ""


# How long the last reading may answer: the page reads its clients again every 5 s.
KEPT_SECONDS = 30.0


@dataclass(frozen=True)
class Listing:
    """What the clients were last read to hold, ready to filter and sort. Never changed once
    made, so a request can answer from it while another one reads the clients."""

    identifiers: tuple[str, ...]
    made: float
    # Each client's own rows, their number and its torrents, to spot a change.
    sources: tuple[tuple[Any, int, Any], ...]
    rows: list[dict[str, Any]]
    facts: dict[str, Any]  # what the filters offer, the totals and the clients' state
    ending: dict[str, dict[str, dict[str, Any]]]


class TorrentWorkspace:
    def __init__(self, setup, for_client, jobs=None):
        self.setup, self.for_client = setup, for_client
        self.jobs = jobs
        # The old torrents of replaced films that end their share, with their rule (#204).
        self.ending: Callable[[str], dict[str, dict[str, Any]]] = lambda client_id: {}
        # The c411 notifications (#322) are read through the companion paired with this session
        # (the desktop's own, else the Setup's), and the Library items come from the host's scan.
        self.session: Any = None
        self.library_entries: Callable[[str], Iterable[Any]] | None = None
        # Replacing a c411 torrent with its new version (#324) swaps the Library files through the
        # host's Replace runner (`library_replace.Replacements`); a host without one cannot.
        self.swaps: Any = None
        self.swap_items: Callable[[str, list[str]], list[str]] = lambda client_id, paths: []
        self.swap_access: Callable[[], Any] = lambda: nullcontext(True)
        self.lock = threading.RLock()
        self.updated: dict[str, float] = {}
        self.listing: Listing | None = None
        self.sorted: tuple[Listing, str, list[dict[str, Any]]] | None = None
        self.observed_at: dict[str, float] = {}
        self.pending: dict[str, tuple] = {}
        from torrentlinker.remote_access import RemoteAccess
        from torrentlinker.torrent_move import Moves
        from torrentlinker.transfers import Transfers

        root = getattr(setup, "_root", None) or setup
        with setup.lock:
            from torrentlinker.torrent_audit import TorrentAudit

            if not hasattr(root, "_torrent_audit"):
                from torrentlinker.c411_replacements import notified_deleted

                root._torrent_audit = TorrentAudit(
                    setup.path.parent / "torrent-audits",
                    self.audit_collect,
                    setup.indexer,
                    notified=lambda: notified_deleted(setup.store),
                )
            self.audit = root._torrent_audit
            existing = getattr(root, "_client_transfers", None)
            if existing is not None:
                self.transfers = existing
                self.remote = root._transfer_remote
                self.moves = root._client_moves
                return
            self.remote = RemoteAccess(setup.path.parent / "transfer-access", setup.secrets)
            root._transfer_remote = self.remote
            self.transfers = Transfers(
                setup.path.parent / "client-transfers",
                self.transfer_client,
                self.transfer_metadata,
                lambda: [p.id for p in self.setup.settings.client_profiles if p.enabled],
                self.transfer_fingerprint,
                self.transfer_accessible,
                self.remote.path_for,
            )
            root._client_transfers = self.transfers
            self.moves = root._client_moves = Moves(
                setup.path.parent / "client-moves.sqlite",
                self.move_from,
                self.move_to,
                self.moved,
                self.move_records,
            )

    def close(self):
        self.audit.close()
        self.moves.close()
        for identifier in list(self.transfers.running):
            self.transfers.stop(identifier)
        deadline = time.monotonic() + 5
        while self.transfers.running and time.monotonic() < deadline:
            time.sleep(0.05)
        self.remote.close()

    def target(self, identifier):
        identifier = identifier or self.setup.settings.active_client_id
        profile = self.setup.settings.profile(identifier)
        if not profile.enabled:
            raise ValueError("This Torrent Client is disabled.")
        return self.for_client(identifier)

    def request(self, action, body=None):
        body = body or {}
        from torrentlinker.agent.coordination import coordinator
        from torrentlinker.agent.desktop import DesktopSetup

        # Job polling only reads Jobs' synchronized state. It must stay available
        # while a desktop worker holds the application coordinator.
        if action == "tracker-job":
            return self.tracker_request(action, body)
        if action in {"move-state", "move-seen", "move-pause", "move-continue", "move-drop"}:
            return self.move_request(action, body)
        if action in {"gone-trackers", "gone-remove", "gone-untag", "gone-untracker"}:
            return self.gone_request(action, body)
        if action in {
            "replacements",
            "replacement-refresh",
            "replacement-remove",
            "replacement-replace",
        }:
            return self.replacement_request(action, body)

        if action in {"list", "select"}:
            query = TorrentQuery.model_validate(body)
            # Answered beside a reading of the clients, which can hold the lock for seconds.
            if not query.fresh and (kept := self.kept_listing(query)):
                return self.answer(action, query, kept)

        # Acquire application access before our own lock. Desktop refresh must not
        # nest DesktopOperations' agent context while this request holds it.
        access = (
            coordinator.agent(threading.Event())
            if isinstance(self.setup, DesktopSetup)
            else nullcontext()
        )
        with access, self.lock:
            if action.startswith("tracker-"):
                return self.tracker_request(action, body)
            if action.startswith("audit-"):
                return self.audit_request(action, body)
            if action.startswith("move-"):
                return self.move_request(action, body)
            if action.startswith("transfer-"):
                # Client removal and access persistence share the setup lock,
                # including validation that the owning client still exists.
                mutation = action in {"transfer-access-save", "transfer-access-remove"}
                with self.setup.lock if mutation else nullcontext():
                    return self.transfer_request(action, body)
            if action in {"list", "select"}:
                return self.answer(action, query, self.read_listing(query))
            if action in {"review", "apply"}:
                return self.action(action, TorrentAction.model_validate(body))
            if action == "files":
                item = TorrentInstance.model_validate(body)
                return {
                    "files": [
                        asdict(f)
                        for f in self.target(item.client_id).setup.client().file_listing(item.hash)
                    ]
                }
            raise ValueError("Unknown torrent operation.")

    def replacement_request(self, action, body):
        """The torrents c411 removed or superseded (#322). Read-only: reading the notifications
        waits for the browser, so it holds neither the application nor this workspace's lock."""
        if action == "replacement-refresh":
            found = self.replacements().read()["new"]
            return {**self.replacement_state(body.get("client_id") or "all"), "new": found}
        if action == "replacement-remove":
            return self.replacement_remove(body)
        if action == "replacement-replace":
            return self.replacement_replace(body)
        return self.replacement_state(body.get("client_id") or "all")

    def replacement_remove(self, body):
        """Remove from its client, data kept, a torrent c411 deleted with no replacement (#323).
        Only once the owner confirmed. The existing removal action does the work, so a Library
        file (hard-linked or not) is never touched. A failure is kept on the row and nothing is
        sent again by itself: an outcome that cannot be told is kept as uncertain."""
        from torrentlinker.agent.coordination import coordinator
        from torrentlinker.agent.desktop import DesktopSetup

        if body.get("confirmed") is not True:
            raise ValueError("Confirm the removal first.")
        key = str(body.get("id") or "")
        access = (
            coordinator.agent(threading.Event())
            if isinstance(self.setup, DesktopSetup)
            else nullcontext()
        )
        with access, self.lock:
            replacements = self.replacements()
            holdings = self.replacement_holdings()
            item = next(
                (i for i in replacements.state(holdings, "all")["items"] if i["key"] == key), None
            )
            if item is None or item["state"] != "open" or not item["removable"]:
                raise ValueError("This torrent can no longer be removed here. Refresh the list.")
            operation = TorrentAction(
                action="remove",
                items=[TorrentInstance(client_id=item["client_id"], hash=item["infohash"])],
            )
            outcome, detail = "failed", ""
            try:
                review = self.action("review", operation)
                result = self.action(
                    "apply", operation.model_copy(update={"token": review["token"]})
                )
                outcome, detail = (
                    ("removed", "")
                    if result["rows"][0]["outcome"] in {"sent", "missing"}
                    else ("failed", result["rows"][0]["detail"] or "The client did not remove it.")
                )
            except Exception as error:  # noqa: BLE001 - what happened is asked of the client below
                detail = safe_error(error)
            if outcome != "removed":
                outcome = self.replacement_outcome(item)
            replacements.record(key, outcome, "" if outcome == "removed" else detail, item)
            if outcome == "removed":
                target = self.target(item["client_id"])
                target.observed = [t for t in target.observed if t.hash.lower() != item["infohash"]]
            state = replacements.state(
                self.replacement_holdings(), body.get("client_id") or "all", self.swap_statuses
            )
            return {**state, "result": {"outcome": outcome, "detail": detail}}

    def replacement_replace(self, body):
        """Replace a torrent c411 superseded with its new version (#324), once the owner
        confirmed: the new torrent is fetched and sent to the same client and save location, and
        the Replace runner swaps the files and removes the old torrent only when it is complete.
        Any failure here leaves the old torrent and the Library files as they were; nothing is
        sent twice, and a send nobody can confirm is kept as uncertain."""
        from torrentlinker.agent.coordination import coordinator
        from torrentlinker.agent.desktop import DesktopSetup

        if body.get("confirmed") is not True:
            raise ValueError("Confirm the replacement first.")
        if self.swaps is None:
            raise ValueError("This host cannot replace a torrent.")
        key = str(body.get("id") or "")
        access = (
            coordinator.agent(threading.Event())
            if isinstance(self.setup, DesktopSetup)
            else nullcontext()
        )
        with self.swap_access() as allowed, access, self.lock:
            if not allowed:
                raise ValueError("Replacing files is switched off in Settings.")
            replacements = self.replacements()
            item = next(
                (
                    i
                    for i in replacements.state(self.replacement_holdings(), "all", None)["items"]
                    if i["key"] == key
                ),
                None,
            )
            if item is None or item["state"] != "open" or not item["replaceable"]:
                raise ValueError("This torrent can no longer be replaced here. Refresh the list.")
            outcome, detail = self.replacement_send(item)
            if outcome != "replacing":
                outcome = "replace-" + outcome
            replacements.record(key, outcome, detail, item)
            state = replacements.state(
                self.replacement_holdings(), body.get("client_id") or "all", self.swap_statuses
            )
            return {
                **state,
                "result": {
                    "outcome": {"replacing": "replacing", "replace-uncertain": "uncertain"}.get(
                        outcome, "failed"
                    ),
                    "detail": "" if outcome == "replacing" else detail,
                },
            }

    def replacement_send(self, item):
        """The steps up to the new torrent reaching the client, and the run that follows it.
        Returns ("replacing", run id), ("failed", why) or ("uncertain", why); before the send
        nothing has changed anywhere."""
        from torrentlinker import c411_replace
        from torrentlinker.library_replace import FinRule
        from torrentlinker.library_replace_links import notification_cleanup
        from torrentlinker.media_replace import _top_level
        from torrentlinker.paths import PathMapper

        replacement = item["replacement"]
        try:
            setup = self.target(item["client_id"]).setup
            client = setup.client()
            old = client.torrent(item["infohash"], with_files=True)
            if old is None:
                return (
                    "failed",
                    "The Torrent Client no longer holds this torrent. Refresh the list.",
                )
            if client.torrent(replacement["infohash"], with_files=False) is not None:
                return "failed", "The replacement is already in the Torrent Client."
            if (replacement["name"] or "").casefold() == old.name.casefold():
                return (
                    "failed",
                    "The replacement has the old torrent's name: their files would collide.",
                )
            mapper = PathMapper(setup.settings.path_mappings)
            old_paths = _top_level(old, mapper)
            folder = setup.path_under_root(mapper.to_local(str(old.save_path)))
            old_paths, library_file = notification_cleanup(
                self.swaps.storage, old, folder, set(old_paths)
            )
            self.swaps.storage.refuse_owned(*old_paths)
        except Exception as error:  # noqa: BLE001 - nothing was sent: the old torrent stays
            return "failed", safe_error(error)
        outcome, detail = c411_replace.send(
            setup, replacement["infohash"], replacement["name"] or old.name, folder
        )
        if outcome != c411_replace.SENT:
            return outcome, detail
        try:
            run = self.swaps.start(
                item["client_id"],
                "c411:" + item["key"],
                new_hash=replacement["infohash"],
                old_hash=item["infohash"],
                old_paths=old_paths,
                replace=True,
                wait=True,  # an old torrent still seeding follows the Fin du partage rule
                rule=FinRule(),
                actor="c411",
                film_run=False,
                library_file=str(library_file) if library_file else "",
                old_items=self.swap_items(item["client_id"], [str(p) for p in old_paths]),
            )
        except Exception as error:  # noqa: BLE001 - the new torrent is in the client, unfollowed
            return "uncertain", (
                "The replacement was sent but could not be followed, so nothing is swapped: "
                f"{safe_error(error)}"
            )
        return "replacing", run

    def swap_statuses(self, outcomes):
        """How far the replacement of each key has come, from the Replace runner and the client."""
        if self.swaps is None:
            return {}
        runs = {r["id"]: r for r in self.swaps.runs()}
        found = {}
        for key, outcome in outcomes.items():
            run = runs.get(outcome["detail"]) if outcome["outcome"] == "replacing" else None
            if run is None:
                continue
            progress = None
            if run["state"] == "downloading":
                try:
                    new = (
                        self.target(run["client"])
                        .setup.client()
                        .torrent(run["new_hash"], with_files=False)
                    )
                    progress = new.progress if new is not None else 0.0
                except Exception:  # noqa: BLE001 - the client does not answer: no progress shown
                    progress = None
            found[key] = {"state": run["state"], "progress": progress, "error": run["error"]}
        return found

    def replacement_outcome(self, item):
        """After a removal that did not report success: removed if the client no longer holds
        the torrent, failed if it still does, uncertain if the client cannot be asked."""
        try:
            held = {
                t.hash.lower()
                for t in self.target(item["client_id"]).setup.client().torrents(with_files=False)
            }
        except Exception:  # noqa: BLE001 - an unreachable client leaves the outcome unknown
            return "uncertain"
        return "failed" if item["infohash"] in held else "removed"

    def replacement_state(self, client_id="all"):
        """The last reading of the c411 notifications, matched with what the clients hold. No
        call to c411 is made."""
        from torrentlinker.agent.coordination import coordinator
        from torrentlinker.agent.desktop import DesktopSetup

        access = (
            coordinator.agent(threading.Event())
            if isinstance(self.setup, DesktopSetup)
            else nullcontext()
        )
        with access, self.lock:
            return self.replacements().state(
                self.replacement_holdings(), client_id, self.swap_statuses
            )

    def replacements(self):
        from torrentlinker.c411_replacements import Replacements

        return Replacements(self.setup.store, self.session or self.setup.profile_workspace())

    def replacement_holdings(self):
        """What every enabled Torrent Client holds, with the Library items its torrents cover
        (hard links included); a client that does not answer holds nothing."""
        from torrentlinker.c411_replacements import Holding, library_by_hash

        settings = self.setup.settings
        scanned = self.library_entries(settings.active_client_id) if self.library_entries else None
        notified: set[str] | None = None
        holdings = []
        for profile in settings.client_profiles:
            if not profile.enabled:
                continue
            try:
                target = self.target(profile.id)
                # The list the Torrents tab just refreshed, else the client's own.
                observed = target.observed or target.setup.client().torrents(with_files=False)
                torrents = {t.hash.lower(): t.name for t in observed}
                entries = (
                    self.library_entries(profile.id)
                    if self.library_entries
                    else target.library.entries
                )
                if entries is None:
                    # The host scanned its Library against another client: match those items
                    # again, reading only the files of this client's notified torrents.
                    if notified is None:
                        notified = {
                            r["infohash"].lower()
                            for r in self.replacements().store.c411_all_notifications()
                        }
                    entries = rematched(
                        scanned or (),
                        target.library.client(),
                        notified & torrents.keys(),
                        getattr(getattr(settings, "matching", None), "ignore", None),
                    )
            except Exception:  # noqa: BLE001 - one client down hides no other
                continue
            holdings.append(Holding(profile.id, profile.name, torrents, library_by_hash(entries)))
        return holdings

    def gone_request(self, action, body):
        """The torrents whose trackers are gone (#50), and the two ways to clear them up. Nothing
        is sent to a client before the owner confirmed, and no file is ever deleted."""
        from torrentlinker import gone_trackers
        from torrentlinker.agent.coordination import coordinator
        from torrentlinker.agent.desktop import DesktopSetup

        if action != "gone-trackers" and body.get("confirmed") is not True:
            raise ValueError("Confirm this first.")
        access = (
            coordinator.agent(threading.Event())
            if isinstance(self.setup, DesktopSetup)
            else nullcontext()
        )
        with access, self.lock:
            if action == "gone-trackers" and body.get("days") is not None:
                gone_trackers.save_days(self.setup.store, body["days"])
            client_id = body.get("client_id") or "all"
            if action == "gone-remove":
                return self.gone_remove(client_id, body.get("keys"))
            if action == "gone-untag":
                return self.gone_untag(client_id, body.get("keys"))
            if action == "gone-untracker":
                return self.gone_untracker(client_id, body.get("keys"))
            return self.gone_state(client_id)

    def gone_state(self, client_id="all"):
        """The torrents whose trackers are all gone, read from the clients as they are now."""
        from torrentlinker import gone_trackers
        from torrentlinker.c411_replacements import library_by_hash
        from torrentlinker.paths import MappedQbit, PathMapper

        settings = self.setup.settings
        profiles = [p for p in settings.client_profiles if p.enabled]
        if client_id != "all":
            self.target(client_id)  # an unknown or disabled client is refused
        scanned = self.library_entries(settings.active_client_id) if self.library_entries else None
        clients, mapped, errors = [], {}, []
        for profile in profiles:
            try:
                setup = self.target(profile.id).setup
                mapped[profile.id] = MappedQbit(
                    setup.client(), PathMapper(setup.settings.path_mappings)
                )
                torrents = mapped[profile.id].torrents(with_files=False)
            except Exception:  # noqa: BLE001 - one client down hides no other
                errors.append(profile.name)
                continue
            gone_trackers.record(self.setup.store, torrents)
            clients.append((profile.id, profile.name, torrents))

        def library(identifier, hashes):
            if not hashes:
                return {}
            try:
                target = self.target(identifier)
                entries = (
                    self.library_entries(identifier)
                    if self.library_entries
                    else target.library.entries
                )
                if entries is None:
                    entries = rematched(
                        scanned or (),
                        target.library.client(),
                        hashes,
                        getattr(getattr(settings, "matching", None), "ignore", None),
                    )
                return library_by_hash(entries)
            except Exception:  # noqa: BLE001 - without the Library a Cross-seed shows its torrent
                return {}

        def detail(identifier, infohash):
            try:
                return mapped[identifier].torrent(infohash, with_files=True)
            except Exception:  # noqa: BLE001 - without its files a torrent shows its content path
                return None

        def can_untrack(identifier):
            try:
                return bool(mapped[identifier].tracker_removal_supported())
            except Exception:  # noqa: BLE001 - a client that cannot say cannot do it
                return False

        shown = {p.id for p in profiles} if client_id == "all" else {client_id}
        return {
            **gone_trackers.view(
                clients, shown, self.setup.store, library, detail, can_untrack=can_untrack
            ),
            "client_errors": errors,
        }

    def gone_remove(self, client_id, keys):
        """Remove the listed torrents from their clients, files kept. Only the keys the list
        still holds are sent; the rest are counted as skipped."""
        keys = self.gone_keys(keys)
        state = self.gone_state(client_id)
        listed = {r["key"] for r in (*state["crossseed"], *state["sole"])}
        wanted = [k for k in keys if k in listed]
        items = [
            TorrentInstance(client_id=k.partition(":")[0], hash=k.partition(":")[2]) for k in wanted
        ]
        removed = failed = 0
        if items:
            operation = TorrentAction(action="remove", items=items)
            review = self.action("review", operation)
            result = self.action("apply", operation.model_copy(update={"token": review["token"]}))
            removed = sum(r["outcome"] in {"sent", "missing"} for r in result["rows"])
            failed = len(result["rows"]) - removed
            gone = {(i.client_id, i.hash) for i in items}
            for identifier in {i.client_id for i in items}:
                target = self.target(identifier)
                target.observed = [
                    t for t in target.observed if (identifier, t.hash.lower()) not in gone
                ]
        return {
            "removed": removed,
            "failed": failed,
            "skipped": len(keys) - len(wanted),
            "files_deleted": 0,
            **self.gone_state(client_id),
        }

    def gone_untag(self, client_id, keys):
        """Take the tags of a gone tracker, and "cross-seed", off the torrents that stay."""
        keys = self.gone_keys(keys)
        stale = {r["key"]: r["tags"] for r in self.gone_state(client_id)["tagged"]}
        untagged = failed = 0
        for key in keys:
            if key not in stale:
                continue
            identifier, _, infohash = key.partition(":")
            try:
                self.target(identifier).setup.client().remove_tags(infohash, stale[key])
                untagged += 1
            except Exception:  # noqa: BLE001 - one torrent that refuses does not stop the others
                failed += 1
            self.updated.pop(identifier, None)
        return {
            "untagged": untagged,
            "failed": failed,
            "skipped": len(keys) - untagged - failed,
            **self.gone_state(client_id),
        }

    def gone_untracker(self, client_id, keys):
        """Take only the dead tracker URLs off torrents that keep a working tracker. Each torrent
        is read again first: if its trackers are not the ones the list showed, or the removal would
        leave no working tracker, it is skipped. Nothing else about the torrent changes."""
        from torrentlinker import gone_trackers
        from torrentlinker.paths import MappedQbit, PathMapper

        keys = self.gone_keys(keys)
        rows = {r["key"]: r for r in self.gone_state(client_id)["dead"]}
        removed = torrents = failed = 0
        for key in keys:
            row = rows.get(key)
            if row is None or not row["can_untrack"]:
                continue
            identifier, _, infohash = key.partition(":")
            try:
                setup = self.target(identifier).setup
                client = MappedQbit(setup.client(), PathMapper(setup.settings.path_mappings))
                current = [e.url for e in client.announce_entries(infohash)]
                hosts = {h for u in current if (h := gone_trackers._safe_host(u))}
                if hosts != {x["host"] for x in row["trackers"]}:
                    continue  # its trackers changed since the list
                dead, staying = gone_trackers.dead_urls(current, {x["host"] for x in row["dead"]})
                alive = {x["host"] for x in row["alive"]}
                if not dead or not any(gone_trackers._safe_host(u) in alive for u in staying):
                    continue  # never the last working tracker
                client.remove_announces(infohash, dead)
                removed += len(dead)
                torrents += 1
            except Exception:  # noqa: BLE001 - one torrent that refuses does not stop the others
                failed += 1
            self.updated.pop(identifier, None)
        return {
            "removed": removed,
            "torrents": torrents,
            "failed": failed,
            "skipped": len(keys) - torrents - failed,
            "files_deleted": 0,
            **self.gone_state(client_id),
        }

    @staticmethod
    def gone_keys(keys):
        if (
            not isinstance(keys, list)
            or not keys
            or len(keys) > 10_000
            or not all(isinstance(k, str) and re.fullmatch(r"[^:]+:[0-9a-f]{40}", k) for k in keys)
        ):
            raise ValueError("Choose torrents from the list.")
        return list(dict.fromkeys(keys))

    def tracker_request(self, action, body):
        if self.jobs is None:
            raise ValueError("Tracker jobs are unavailable in this workspace.")
        if action == "tracker-job":
            job = self.jobs.get(body.get("id", ""))
            if job["kind"] not in {"tracker-preview", "tracker-update"}:
                raise ValueError("Unknown tracker job.")
            return job
        if action == "tracker-settings":
            from torrentlinker.tracker_updates import announce_hosts

            return {
                "hosts": announce_hosts(self.setup),
                "clients": [
                    {"id": p.id, "name": p.name}
                    for p in self.setup.settings.client_profiles
                    if p.enabled
                ],
            }
        if action not in {"tracker-preview", "tracker-update"}:
            raise ValueError("Unknown tracker action.")
        request = JobRequest.model_validate({**body, "kind": action})
        identifiers = request.client_ids or [request.client_id]
        for identifier in identifiers:
            self.target(identifier)
        target = self.target(identifiers[0])
        return {
            "id": self.jobs.submit(
                action,
                lambda stop, report: target.run(request, stop, report),
                client_id=identifiers[0],
                parameters=request.model_dump(),
            )
        }

    def audit_collect(self, identifier):
        from torrentlinker.agent.coordination import coordinator
        from torrentlinker.agent.desktop import DesktopSetup

        access = (
            coordinator.agent(threading.Event())
            if isinstance(self.setup, DesktopSetup)
            else nullcontext()
        )
        with access:
            target = self.target(identifier).setup
            return target.settings.profile().name, target.client().torrents(with_files=False)

    def audit_request(self, action, body):
        if action == "audit-start":
            selected = body.get("client_ids") or [
                body.get("client_id") or self.setup.settings.active_client_id
            ]
            if selected == ["all"]:
                selected = [p.id for p in self.setup.settings.client_profiles if p.enabled]
            if (
                not isinstance(selected, list)
                or not selected
                or len(selected) > 100
                or any(not isinstance(value, str) for value in selected)
            ):
                raise ValueError("Choose one or more Torrent Clients.")
            selected = list(dict.fromkeys(selected))
            for identifier in selected:
                self.target(identifier)
            tag = body.get("tag", "")
            if not isinstance(tag, str) or len(tag) > 200:
                raise ValueError("Invalid tag filter.")
            return self.audit.start(selected, tag)
        if action == "audit-list":
            return {"reports": self.audit.history()}
        identifier = body.get("id", "")
        if action == "audit-stop":
            return self.audit.stop(identifier)
        if action == "audit-report":
            return self.audit.read(
                identifier, int(body.get("offset", 0)), int(body.get("limit", 100))
            )
        if action == "audit-export":
            return self.audit.export(identifier, body.get("format", "json"))
        raise ValueError("Unknown audit operation.")

    def transfer_fingerprint(self, identifier):
        import hashlib

        return hashlib.sha256(
            (
                str(self.target(identifier).setup.snapshot()) + self.remote.fingerprint(identifier)
            ).encode()
        ).hexdigest()

    def transfer_accessible(self, identifier, path):
        from pathlib import Path
        from urllib.parse import urlsplit

        if identifier in self.remote.profiles:
            if not self.remote.snapshot(identifier)["checked"]:
                raise ValueError("Check SFTP access before preparing the transfer")
            self.remote.mapped(identifier, path)
            return
        self.setup.path_under_root(str(path))
        settings = self.target(identifier).setup.settings
        host = urlsplit(settings.profile().host).hostname
        if host in {"localhost", "127.0.0.1", "::1"}:
            return
        if not any(
            Path(path).is_relative_to(Path(mapping.local)) for mapping in settings.path_mappings
        ):
            raise ValueError("Remote storage needs a configured accessible path mapping")

    def transfer_client(self, identifier):
        from torrentlinker.paths import MappedQbit, PathMapper

        target = self.target(identifier).setup
        if identifier in self.remote.profiles:
            return target.client()
        return MappedQbit(target.client(), PathMapper(target.settings.path_mappings))

    def transfer_metadata(self, identifier, key):
        target = self.target(identifier)
        data = target.setup.store.cached_torrent(key)
        if data is not None:
            return data
        export = getattr(target.setup.client(), "export_torrent", None)
        if export is None:
            raise ValueError(
                "Original .torrent metadata is unavailable; "
                "use a torrent already cached in TorrentLinker"
            )
        data = export(key)
        target.setup.store.cache_torrent(key, data)
        return data

    # Moving to the built-in client ----------------------------------------------------------

    def own_client(self) -> str:
        """The built-in client's id, when it is one of the clients in use; else nothing."""
        from torrentlinker.builtin_host import holder

        profile = holder(self.setup.settings)
        return profile.id if profile is not None and profile.enabled else ""

    def move_from(self, identifier):
        from torrentlinker.paths import PathMapper
        from torrentlinker.torrent_move import Side

        setup = self.target(identifier).setup
        mapper = PathMapper(setup.settings.path_mappings)
        return Side(
            setup.client(),
            setup.settings.profile().name,
            mapper.to_local,
            mapper.to_qbit,
            lambda key: self.move_metadata(setup, key),
            lambda key: self.move_held(setup, identifier, key),
        )

    def move_to(self):
        if not (identifier := self.own_client()):
            raise ValueError("The built-in client is not one of your clients.")
        return self.move_from(identifier)

    @staticmethod
    def move_metadata(setup, key):
        export = getattr(setup.client(), "export_torrent", None)
        data = setup.store.cached_torrent(key) or (export(key) if export else None)
        if data is None:
            raise ValueError("This client cannot give the torrent's own .torrent file.")
        return data

    def move_held(self, setup, identifier, key):
        """Why a torrent must stay in its client: a replacement of a Library file still follows it
        there, or nobody has its .torrent file (only some clients give it)."""
        if self.swaps is not None and any(
            key.lower() in {str(run["old_hash"]).lower(), str(run["new_hash"]).lower()}
            for run in self.swaps.runs(identifier)
            if run["state"] in {"downloading", "seeding-out"}
        ):
            return "replacing"
        gives = hasattr(setup.client(), "export_torrent")
        return "" if gives or setup.store.cached_torrent(key) else "torrent"

    def moved(self, identifier):
        """Both lists changed: the next request reads them."""
        for changed in (identifier, self.own_client()):
            self.updated.pop(changed, None)

    def move_records(self, identifier, key):
        """What the app keeps of a torrent for its client follows it."""
        if layout := self.target(identifier).setup.store.reseed_link_layout(key):
            self.target(self.own_client()).setup.store.save_reseed_link_layout(key, layout)

    def move_request(self, action, body):
        if action == "move-review":
            found = self.moves.review(self.move_items(body))
            return {**found, **self.move_facts(), "reach": self.move_reach()}
        if action == "move-start":
            if self.transfers.running:
                raise ValueError("Wait for the transfer under way to end.")
            found = self.moves.start(self.move_items(body), quick=body.get("full") is not True)
        elif action == "move-pause":
            found = self.moves.pause()
        elif action == "move-continue":
            found = self.moves.go_on()
        elif action == "move-again":
            found = self.moves.again()
        elif action == "move-drop":
            found = self.moves.drop()
        elif action == "move-seen":
            found = self.moves.seen()
        elif action == "move-state":
            found = self.moves.state()
        else:
            raise ValueError("Unknown move operation.")
        names = {p.id: p.name for p in self.setup.settings.client_profiles}
        sources = [names[c] for c in found.pop("clients", []) if c in names]
        return {**found, "from": sources, **self.move_facts()}

    @staticmethod
    def move_items(body):
        items = [TorrentInstance.model_validate(item) for item in body.get("items", [])]
        return [(item.client_id, item.hash) for item in items]

    def move_facts(self):
        settings = self.setup.settings
        default = settings.profile(settings.active_client_id)
        return {"default": "" if default.id == self.own_client() else default.name}

    @staticmethod
    def move_reach():
        """Whether other members can connect to the built-in client, as far as is known."""
        from torrentlinker.builtin_host import current

        host = current()
        port = host.settings()["port"]
        return {"port": port, "state": host.test({"port": port})["port"]}

    def transfer_request(self, action, body):
        if action.startswith("transfer-access-") or action == "transfer-remote-browse":
            identifier = body["client_id"]
            profile = self.setup.settings.profile(identifier)
            if action not in {"transfer-access-snapshot", "transfer-access-remove"}:
                self.target(identifier)  # Reject unknown or disabled clients before connecting.
            try:
                if action == "transfer-access-snapshot":
                    return {
                        **self.remote.snapshot(identifier),
                        "client_id": identifier,
                        "enabled": profile.enabled,
                        "busy": bool(self.transfers.running),
                    }
                if action == "transfer-access-remove":
                    if body.get("confirmed") is not True:
                        raise ValueError("Confirm file-access removal first")
                    if self.transfers.running:
                        raise ValueError("Interrupt active transfers before changing file access")
                    return self.remote.remove(identifier)
                if action == "transfer-access-discover":
                    return self.remote.discover(body["config"])
                if action == "transfer-access-save":
                    if self.transfers.running:
                        raise ValueError("Interrupt active transfers before changing file access")
                    return self.remote.save(
                        identifier,
                        body["config"],
                        body.get("credential", ""),
                        body.get("host_key", ""),
                    )
                if action == "transfer-access-check":
                    return self.remote.check(identifier)
                if action == "transfer-remote-browse":
                    return self.remote.browse(identifier, body.get("path", ""))
                raise ValueError("Unknown file-access operation")
            except Exception as error:
                import asyncssh

                if isinstance(error, asyncssh.HostKeyNotVerifiable):
                    message = (
                        "Server identity changed. Review its fingerprint in file-access settings."
                    )
                elif isinstance(error, asyncssh.PermissionDenied):
                    message = "SFTP sign-in denied. Check the username and file-access credential."
                elif isinstance(error, asyncssh.SFTPPermissionDenied):
                    message = (
                        "SFTP permission denied. Check this account's access to the mapped folder."
                    )
                elif isinstance(error, (ConnectionError, TimeoutError, asyncssh.ConnectionLost)):
                    message = (
                        "SFTP server unavailable. Check its address, port and network connection."
                    )
                else:
                    message = str(error)
                raise ValueError(self.setup.secrets.redact(message)) from None
        if action == "transfer-options":
            items = [TorrentInstance.model_validate(i) for i in body.get("items", [])]
            sources, clients = [], []
            for item in items:
                torrent = self.transfer_client(item.client_id).torrent(item.hash)
                if torrent is None:
                    raise ValueError("Source torrent disappeared")
                from torrentlinker.category_tags import category_tag

                categories = self.setup.settings.indexer_categories
                catalogue = self.setup.store.catalogue([item.hash])
                category_id = catalogue[0].category if catalogue else None
                if category_id is None:
                    category_id = next(
                        (
                            cid
                            for cid, cat in categories.items()
                            if cat.name == torrent.category
                            or category_tag(cid, categories) in torrent.tags
                        ),
                        None,
                    )
                category = (
                    categories[category_id].name if category_id in categories else torrent.category
                )
                sources.append(
                    {
                        "client_id": item.client_id,
                        "hash": item.hash,
                        "name": torrent.name,
                        "category": category,
                        "category_id": category_id,
                        "source": str(torrent.save_path),
                        "total": torrent.total_size,
                    }
                )
            for profile in self.setup.settings.client_profiles:
                if not profile.enabled:
                    continue
                target = self.target(profile.id)
                settings = target.setup.settings
                from torrentlinker.downloads import DownloadFolders
                from torrentlinker.paths import PathMapper

                folders = {}
                try:
                    native = {
                        f.name: f.path
                        if profile.id in self.remote.profiles
                        else PathMapper(settings.path_mappings).to_local(f.path)
                        for f in target.setup.client().folder_settings()
                        if f.kind == "category"
                    }
                except Exception:
                    native = {}
                for row in sources:
                    category = row["category"]
                    category_id = row["category_id"] or next(
                        (
                            cid
                            for cid, cat in settings.indexer_categories.items()
                            if cat.name == category
                        ),
                        0,
                    )
                    explicit = DownloadFolders(settings.download_folders.by_category).resolve(
                        category_id, settings.indexer_categories
                    )
                    resolved = (
                        explicit
                        or native.get(category)
                        or settings.download_folders.resolve(
                            category_id, settings.indexer_categories
                        )
                    )
                    if (
                        resolved
                        and profile.id in self.remote.profiles
                        and (explicit or category not in native)
                    ):
                        resolved = PathMapper(settings.path_mappings).to_qbit(str(resolved))
                    folders[category] = str(resolved) if resolved else ""
                clients.append(
                    {
                        "id": profile.id,
                        "name": profile.name,
                        "folders": folders,
                        "access": self.remote.snapshot(profile.id),
                    }
                )
            return {"sources": sources, "clients": clients}
        if action == "transfer-prepare":
            for item in body["items"]:
                if item.get("folder") and body["destination"] not in self.remote.profiles:
                    self.setup.path_under_root(item["folder"])
            return self.transfers.prepare(
                body["items"],
                body["destination"],
                remove_torrent=body.get("remove_torrent", False),
                remove_files=body.get("remove_files", False),
            )
        if action == "transfer-list":
            return {"plans": self.transfers.list()}
        if action == "transfer-get":
            return self.transfers.get(body["id"])
        if action == "transfer-start":
            return self.transfers.start(body["id"])
        if action == "transfer-stop":
            return self.transfers.stop(body["id"])
        if action == "transfer-review-cleanup":
            return self.transfers.review_cleanup(body["id"], body["index"])
        if action == "transfer-cleanup":
            return self.transfers.cleanup(body["id"], body["index"], body["token"])
        if action == "transfer-browse":
            return self.setup.browse(body.get("path", ""))
        raise ValueError("Unknown transfer operation")

    def listed_clients(self, query: TorrentQuery) -> tuple[str, ...]:
        if query.client_id == "all":
            return tuple(p.id for p in self.setup.settings.client_profiles if p.enabled)
        return (query.client_id or self.setup.settings.active_client_id,)

    def kept_listing(self, query: TorrentQuery) -> Listing | None:
        """The last reading, when it still answers this request: same clients, still enabled,
        read a moment ago and not changed since."""
        kept = self.listing
        if (
            kept is None
            or kept.identifiers != self.listed_clients(query)
            or time.monotonic() - kept.made > KEPT_SECONDS
        ):
            return None
        for identifier, (rows, size, observed) in zip(kept.identifiers, kept.sources, strict=True):
            target = self.target(identifier)
            if (
                target.rows is not rows
                or len(target.rows) != size
                or target.observed is not observed
            ):
                return None
            if identifier not in self.updated:  # an action was sent: read its result
                return None
        return kept

    def read_listing(self, query: TorrentQuery) -> Listing:
        """Read the clients again when their last answer is 4 s old."""
        profiles = [p for p in self.setup.settings.client_profiles if p.enabled]
        identifiers = self.listed_clients(query)
        errors: list[dict[str, str]] = []
        failed: set[str] = set()
        targets = [self.target(identifier) for identifier in identifiers]
        for identifier, target in zip(identifiers, targets, strict=True):
            if time.monotonic() - self.updated.get(identifier, 0) < 4:
                continue
            try:
                Operations.run(
                    target,
                    JobRequest(kind="refresh", client_id=identifier),
                    threading.Event(),
                    lambda _: None,
                )
                self.updated[identifier] = time.monotonic()
                self.observed_at[identifier] = time.time()
            except Exception as error:
                failed.add(identifier)
                errors.append(
                    {"name": target.setup.settings.profile().name, "message": safe_error(error)}
                )
        if not errors and (kept := self.kept_listing(query)):
            return kept
        rows: list[dict[str, Any]] = []
        capabilities: dict[str, list[str]] = {}
        ending: dict[str, dict[str, dict[str, Any]]] = {}
        sources = []
        for identifier, target in zip(identifiers, targets, strict=True):
            listed, observed = target.rows, target.observed
            sources.append((listed, len(listed), observed))
            if identifier in failed:
                continue
            try:
                torrents = {t.hash: t for t in observed}
                eligible = {
                    t.hash
                    for t in indexer_torrents(
                        observed,
                        target.setup.settings.indexer.url,
                        {r.infohash for r in target.setup.store.catalogue(list(torrents))},
                    )
                }
                capabilities[identifier] = self.capabilities(target.setup.client())
                ending[identifier] = self.ending(identifier)
                for original in listed:
                    torrent = torrents.get(original["hash"])
                    if torrent is None:
                        continue  # removed since these rows were made
                    row = {**original, "client_id": identifier}
                    mine = row["hash"] in eligible
                    if not row.get("ranking_metrics_known"):
                        row["note"] = row["zen"] = None
                    # Weight uses the existing estimator, never a separate UI formula.
                    row["weight"] = weight(row["size"]) if mine else None
                    row["c411"] = mine
                    row["seedtime"] = torrent.seeding_time / 86400
                    row["key"] = identifier + ":" + row["hash"]
                    rows.append(row)
            except Exception as error:
                errors.append(
                    {"name": target.setup.settings.profile().name, "message": safe_error(error)}
                )
        facts = {
            "client_errors": errors,
            "clients": [{"id": p.id, "name": p.name} for p in profiles],
            "capabilities": capabilities,
            "trackers": sorted({tracker_group(h) for r in rows for h in r["trackers"] if h}),
            "categories": sorted({" / ".join(c) for r in rows for c in r["categories"] if c}),
            "tags": sorted({t for r in rows for t in r["tags"]}),
            "summary": {
                "count": len(rows),
                "download": sum(r["download"] for r in rows),
                "upload": sum(r["upload"] for r in rows),
            },
            "observed_at": min(
                (self.observed_at[i] for i in identifiers if i in self.observed_at), default=None
            ),
        }
        listing = Listing(identifiers, time.monotonic(), tuple(sources), rows, facts, ending)
        # A client that failed is asked again by the next request, not answered from memory.
        self.listing = None if errors else listing
        return listing

    def matches(self, query: TorrentQuery, listing: Listing) -> list[dict[str, Any]]:
        """The rows this query's filters keep, in its order. The last answer is kept: scrolling
        asks for the same rows again, a hundred at a time."""
        asked = query.model_dump_json(exclude={"offset", "limit", "fresh", "focus"})
        last = self.sorted
        if last is not None and last[0] is listing and last[1] == asked:
            return last[2]

        def value(row, key):
            v = (
                peer_count_order(row[key], row["total_" + key])
                if key in {"seeds", "peers"}
                else row.get(key)
            )
            return None if isinstance(v, (int, float)) and v < 0 else v

        ranges = [
            (threshold, key, minimum)
            for field, key, minimum in (
                ("size_min", "size", True),
                ("size_max", "size", False),
                ("note_min", "note", True),
                ("zen_min", "zen", True),
                ("weight_min", "weight", True),
                ("seed_max", "seeds", False),
                ("days_min", "seedtime", True),
            )
            if (threshold := getattr(query, field)) is not None
        ]
        words, exact, hashes = query.q.casefold(), query.q.lower(), set(query.hashes)

        def matches(row):
            if words and words not in row["name"].casefold() and exact != row["hash"]:
                return False
            if hashes and row["hash"] not in hashes:
                return False
            if query.state and row["status"] != query.state:
                return False
            if query.tracker and query.tracker not in [tracker_group(h) for h in row["trackers"]]:
                return False
            # A category takes in its sub-categories: "Ebook" matches "Ebook / Audio".
            if query.category and not any(
                path == query.category or path.startswith(query.category + " / ")
                for path in (" / ".join(c) for c in row["categories"])
            ):
                return False
            if query.tag and query.tag not in row["tags"]:
                return False
            if query.scope and row["c411"] != (query.scope == "c411"):
                return False
            for threshold, key, minimum in ranges:
                v = value(row, key)
                if v is None or (v < threshold if minimum else v > threshold):
                    return False
            return True

        known, unknown = [], []
        for row in listing.rows:
            if matches(row):
                v = value(row, query.sort)
                if v is None:
                    unknown.append(row)
                else:
                    known.append((v.casefold() if isinstance(v, str) else v, row))
        known.sort(key=lambda pair: pair[0], reverse=query.descending)
        rows = [row for _, row in known] + unknown
        self.sorted = (listing, asked, rows)
        return rows

    def answer(self, action: str, query: TorrentQuery, listing: Listing) -> dict[str, Any]:
        rows = self.matches(query, listing)
        if action == "select":
            # Every match by name only: whole rows would be tens of megabytes on a huge library.
            chosen: dict[str, list[str]] = {}
            for row in rows:
                chosen.setdefault(row["client_id"], []).append(row["hash"])
            return {"items": [{"client_id": c, "hashes": h} for c, h in chosen.items()]}

        def shown(row):
            client_id = row["client_id"]
            return {
                **row,
                "capabilities": listing.facts["capabilities"].get(client_id, []),
                "ending": listing.ending.get(client_id, {}).get(row["hash"].lower()),
                "observed_at": self.observed_at.get(client_id),
            }

        offset = min(query.offset, max(0, (len(rows) - 1) // query.limit) * query.limit)
        focused = (
            next((r for r in listing.rows if r["key"] == query.focus), None)
            if query.focus
            else None
        )
        return {
            **listing.facts,
            "rows": [shown(r) for r in rows[offset : offset + query.limit]],
            "focused": shown(focused) if focused else None,
            "total": len(rows),
            "offset": offset,
            "own_client": self.own_client(),
            "moving": self.moves.brief(),
        }

    @staticmethod
    def capabilities(client):
        actions = ["pause", "resume", "recheck", "remove", "delete", "skip_files", "want_files"]
        return actions + list(getattr(client, "management_controls", ()))

    def action(self, operation, body):
        payload = body.model_dump_json(exclude={"token"})
        # One listing per client answers for every selected torrent: a lookup per torrent
        # takes minutes on thousands of them.
        clients: dict[str, tuple] = {}
        identities, rows = [], []
        for item in body.items:
            if item.client_id not in clients:
                target = self.target(item.client_id)
                client = target.setup.client()
                if body.action not in self.capabilities(client):
                    raise ValueError("This operation is not supported by this Torrent Client.")
                listed = {t.hash: t for t in client.torrents(with_files=False)}
                clients[item.client_id] = (target, client, str(target.setup.snapshot()), listed)
            target, client, identity, listed = clients[item.client_id]
            identities.append(identity)
            torrent = listed.get(item.hash)
            if torrent is None:
                raise ValueError("A selected torrent no longer exists. Refresh the list.")
            rows.append(
                {
                    "client_id": item.client_id,
                    "hash": item.hash,
                    "name": torrent.name,
                    "client_name": target.setup.settings.profile().name,
                    "folder": str(torrent.save_path),
                }
            )
            if body.action.endswith("_files"):
                listing = client.file_listing(item.hash)
                indexes = {f.index for f in listing}
                if not body.file_indexes or not set(body.file_indexes) <= indexes:
                    raise ValueError("Choose existing file indexes.")
                rows[-1]["files"] = [asdict(f) for f in listing if f.index in body.file_indexes]
        identity = (payload, identities, rows)
        if operation == "review":
            now = time.monotonic()
            self.pending = {k: v for k, v in self.pending.items() if v[0] > now}
            if len(self.pending) >= 100:
                self.pending.clear()
            token = secrets.token_urlsafe(32)
            self.pending[token] = (now + 300, identity)
            return {"token": token, "rows": rows}
        record = self.pending.pop(body.token, None)
        if record is None or record[0] < time.monotonic() or record[1] != identity:
            raise ValueError("Review and confirm this exact action first.")
        groups: dict[str, list[str]] = {}
        for item in body.items:
            hashes = groups.setdefault(item.client_id, [])
            if item.hash not in hashes:
                hashes.append(item.hash)
        results = []
        for client_id, hashes in groups.items():
            client = self.target(client_id).setup.client()
            if body.action in {"reannounce", "limits", "category", "location"}:
                sent = self.control(client, hashes, body)
            else:
                if body.action.endswith("_files"):
                    for hash in hashes:
                        indexes = {f.index for f in client.file_listing(hash)}
                        if not body.file_indexes or not set(body.file_indexes) <= indexes:
                            raise ValueError("Choose existing file indexes.")
                sent = [
                    asdict(r)
                    for r in manage(client, hashes, body.action, file_indexes=body.file_indexes)
                ]
            results.extend({**r, "client_id": client_id} for r in sent)
            self.updated.pop(client_id, None)
        return {"rows": results}

    @staticmethod
    def control(client, hashes, body):
        """Send a management control to each torrent, never to a protected link."""
        # Share the existing Reseed setup lock; never relocate or relabel protected links.
        from torrentlinker import reseed

        rows = []
        with reseed._LOCK:
            listed = {t.hash: t for t in client.torrents(with_files=False)}
            for hash in hashes:
                try:
                    torrent = listed.get(hash)
                    if torrent is None or any(
                        t.startswith("torrentlinker:link") or t == reseed.VERIFYING
                        for t in torrent.tags
                    ):
                        raise ValueError("Protected or missing torrent. Use its Reseed workflow.")
                    client.manage_control(hash, body.action, body.model_dump())
                    rows.append({"hash": hash, "outcome": "sent", "detail": ""})
                except Exception as error:
                    rows.append({"hash": hash, "outcome": "failed", "detail": safe_error(error)})
        return rows


def rematched(
    entries: Iterable[Any], client: Any, hashes: Iterable[str], ignore: Any = None
) -> list[Any]:
    """Library entries matched with these torrents of one client (their own paths or a hard
    link), for a host whose scan was reconciled with another client."""
    from dataclasses import replace

    from torrentlinker.matching import IgnoreList
    from torrentlinker.reconcile import SeededFiles

    torrents = [t for h in sorted(hashes) if (t := client.torrent(h)) is not None]
    if not torrents:
        return []
    seeded, ignore = SeededFiles(torrents), ignore or IgnoreList()
    result = []
    for entry in entries:
        cover = seeded.coverage(entry.item, ignore)
        if cover.hashes:
            result.append(replace(entry, torrent_hashes=cover.hashes, hardlinked=cover.hardlinked))
    return result
