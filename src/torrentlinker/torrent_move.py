"""Move torrents from another client into the built-in one, their files staying where they are.

One at a time: the built-in client holds the torrent stopped, its files are checked, the old client
pauses it, the built-in one shares it, and only then does the old client forget it. The two never
share it together. Whatever fails, the torrent goes on in the old client.

Each step is written down before it is taken, so a move cut short (the app closed, a power cut)
goes on from there. `quick` reads the names, the sizes and a few pieces; libtorrent then checks
each piece when it is first sent (`Engine.do_take`). Otherwise every file is read first.
"""

from __future__ import annotations

import hashlib
import io
import json
import logging
import random
import sqlite3
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import torf

from torrentlinker.domain import Torrent, TorrentFile
from torrentlinker.reseed import PARTIAL, PIECE_VERIFIED
from torrentlinker.torrent_meta import pieces_inside, read_torrent

logger = logging.getLogger(__name__)

PIECES = 24  # read at most in a quick check of one torrent, and these bytes
READ_AT_MOST = 96 * 1024 * 1024
WAIT = 30.0  # for a client to do what it was asked
OUTAGE = 60.0  # a client that does not answer is asked again this long, then the move pauses
QUICK_SECONDS = 1.2  # per torrent (a client takes a second to say it paused), until this move shows
READ_RATE = 150_000_000  # bytes a second, the same for a full check
SHOWN = 200  # torrents named in an answer, per reason
STOPPED = ("paused", "stopped")
BUSY = ("checking", "moving", "allocating", "meta", "queuedforchecking")
BROKEN = ("missingfiles", "error")
WHOLE = "whole"  # why one still waits: it must be read whole, so the quick ones go first
SCHEMA = """
CREATE TABLE IF NOT EXISTS move (id INTEGER PRIMARY KEY CHECK (id = 1), payload TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS item (
    position INTEGER PRIMARY KEY, client_id TEXT NOT NULL, hash TEXT NOT NULL, name TEXT NOT NULL,
    size INTEGER NOT NULL, state TEXT NOT NULL DEFAULT 'waiting', why TEXT NOT NULL DEFAULT '',
    running INTEGER NOT NULL DEFAULT 0
);
"""


class Stays(Exception):
    """This torrent stays in its client; `why` is a word the page has a sentence for."""

    def __init__(self, why: str) -> None:
        super().__init__(why)
        self.why = why


class Outage(Exception):
    """A client does not answer: nothing is wrong with the torrent."""


class Interrupted(Exception):
    """The move was paused, or the app closes."""


@dataclass
class Item:
    position: int
    client_id: str
    hash: str
    name: str
    size: int
    state: str  # waiting, adding, handing, leaving, back; then done or stayed
    why: str
    running: bool  # it ran in the old client


@dataclass
class Side:
    """One client, with what the app knows of it."""

    client: Any
    name: str
    to_local: Callable[[str], str]
    to_client: Callable[[str], str]
    metadata: Callable[[str], bytes] = lambda hash: b""
    held: Callable[[str], str] = lambda hash: ""  # why the app cannot let it go now, or nothing


def moment(torrent: Torrent) -> str:
    """Why this torrent cannot be moved now, or nothing."""
    state = torrent.state.casefold()
    if state in BROKEN:
        return "missing"
    if "torrentlinker:verifying" in torrent.tags or "torrentlinker:link-checking" in torrent.tags:
        return "busy"
    if state.startswith(BUSY):
        return "busy"
    # A partial match (ADR-0018) shares what it has with no file wanted: its client counts nothing.
    return "" if torrent.progress >= 1 or PARTIAL in torrent.tags else "incomplete"


def verified(client: Any, hash: str) -> set[int]:
    return {i for i, state in enumerate(client.piece_states(hash)) if state == PIECE_VERIFIED}


def check_partial(folder: Path, files: list[TorrentFile], data: bytes, held: set[int]) -> None:
    """With no file wanted, the pieces its client shares say which files must be there."""
    if not held:
        raise Stays("incomplete")
    meta = read_torrent(data)
    if len(files) != len(meta.files):
        return  # this client does not list the padding: the pieces are compared after the check
    absent = set()
    for file, path in zip(files, meta.files, strict=True):
        try:
            there = (folder / file.name).stat().st_size == file.size
        except OSError:
            there = False
        if not there:
            absent.add(path)
    inside = {i for start, end in pieces_inside(meta, absent) for i in range(start, end)}
    if absent and not held <= inside:
        raise Stays("missing")


def check_files(folder: Path, files: list[TorrentFile], checkpoint: Callable[[], None]) -> None:
    """Every wanted file is there with its size."""
    for file in files:
        if not file.wanted:
            continue
        checkpoint()
        try:
            size = (folder / file.name).stat().st_size
        except OSError:
            raise Stays("missing") from None
        if size != file.size:
            raise Stays("size")


def check_pieces(folder: Path, files: list[TorrentFile], data: bytes) -> bool:
    """A few pieces are the torrent's: the first, the last, and one of each of its largest files.
    False when this torrent does not say what each piece holds (v2 only)."""
    info = torf.Torrent.read_stream(io.BytesIO(data), validate=False).metainfo["info"]
    pieces, length = info.get("pieces"), int(info["piece length"])
    if not isinstance(pieces, (bytes, bytearray)) or not pieces:
        return False
    inside: list[Any] = info.get("files") or [{"length": info.get("length", 0)}]
    padding = ["p" in str(entry.get("attr", "")) for entry in inside]
    if len(files) == padding.count(False):
        left = iter(files)
        placed = [None if pad else next(left) for pad in padding]
    elif len(files) == len(inside):  # this client lists the padding too
        placed = [None if pad else file for pad, file in zip(padding, files, strict=True)]
    else:
        raise Stays("size")
    spans, at = [], 0  # what lies where: (start, end, its file or None for padding)
    for entry, file in zip(inside, placed, strict=True):
        size = int(entry["length"])
        if file is not None and file.size != size:
            raise Stays("size")
        spans.append((at, at + size, file))
        at += size
    total = len(pieces) // 20
    most = min(max(READ_AT_MOST // length, 4), PIECES, total)
    chosen = {0, total - 1}
    for start, end, file in sorted(spans, key=lambda span: span[0] - span[1]):
        if len(chosen) >= most:
            break
        if file is not None and end > start:
            chosen.add(random.randrange(start // length, (end - 1) // length + 1))  # noqa: S311
    while len(chosen) < min(most, 6):
        chosen.add(random.randrange(total))  # noqa: S311
    for piece in sorted(chosen):
        first, last = piece * length, min((piece + 1) * length, at)
        digest = hashlib.sha1(usedforsecurity=False)
        for start, end, file in spans:
            low, high = max(first, start), min(last, end)
            if low >= high:
                continue
            if file is None:
                digest.update(bytes(high - low))
                continue
            with (folder / file.name).open("rb") as handle:
                handle.seek(low - start)
                digest.update(handle.read(high - low))
        if digest.digest() != pieces[piece * 20 : piece * 20 + 20]:
            raise Stays("piece")
    return True


class Moves:
    """The one move of this installation: under way, paused, or over."""

    def __init__(
        self,
        path: Path,
        old: Callable[[str], Side],
        own: Callable[[], Side],
        changed: Callable[[str], None] = lambda client_id: None,
        keep: Callable[[str, str], None] = lambda client_id, hash: None,
    ) -> None:
        self.old, self.own, self.changed, self.keep = old, own, changed, keep
        self._lock = threading.RLock()
        self._halt = threading.Event()
        self._thread: threading.Thread | None = None
        self._closed = False
        self._begun = 0.0
        self._since: tuple[int, int] = (0, 0)  # torrents and bytes behind it when it (re)started
        self._now = ""
        self._path = path
        self._db: sqlite3.Connection | None = None
        self.plan: dict[str, Any] | None = None
        if path.exists():
            self._open()

    def _open(self) -> sqlite3.Connection:
        if self._db is None:
            self._db = sqlite3.connect(self._path, check_same_thread=False, timeout=10)
            self._path.chmod(0o600)
            self._db.row_factory = sqlite3.Row
            self._db.executescript(SCHEMA)
            row = self._db.execute("SELECT payload FROM move").fetchone()
            self.plan = json.loads(row[0]) if row else None
        return self._db

    def _keep_plan(self) -> None:
        with self._lock, self._open() as db:
            db.execute("INSERT OR REPLACE INTO move VALUES (1, ?)", (json.dumps(self.plan),))

    # Before --------------------------------------------------------------------------------

    def review(self, items: Iterable[tuple[str, str]]) -> dict[str, Any]:
        """What would move, what would stay and why. Changes nothing."""
        ready, stay = self._sort(items)
        size = sum(item[3] for item in ready)
        return {
            "ready": len(ready),
            "bytes": size,
            "from": sorted({self.old(client_id).name for client_id, *_ in [*ready, *stay]}),
            "quick": len(ready) * QUICK_SECONDS,
            "full": size / READ_RATE,
            "stay": self._reasons([(name, why) for _, _, name, _, why in stay]),
        }

    @staticmethod
    def _reasons(found: list[tuple[str, str]]) -> list[dict[str, Any]]:
        by: dict[str, list[str]] = {}
        for name, why in found:
            by.setdefault(why, []).append(name)
        return [{"why": why, "count": len(n), "names": n[:SHOWN]} for why, n in by.items()]

    def _sort(self, items: Iterable[tuple[str, str]]) -> tuple[list[tuple], list[tuple]]:
        listed: dict[str, dict[str, Torrent]] = {}
        here = {t.hash.lower() for t in self.own().client.torrents(with_files=False)}
        ready, stay, seen = [], [], set()
        for client_id, hash in items:
            side = self.old(client_id)
            if client_id not in listed:
                found = side.client.torrents(with_files=False)
                listed[client_id] = {t.hash.lower(): t for t in found}
            torrent = listed[client_id].get(hash.lower())
            if torrent is None:
                raise ValueError("A selected torrent no longer exists. Refresh the list.")
            # The same torrent in two old clients moves once; the other keeps its own.
            why = "there" if hash.lower() in here or hash.lower() in seen else moment(torrent)
            why = why or side.held(torrent.hash)
            if not why:
                place = torrent.content_path or torrent.save_path
                why = "" if Path(side.to_local(str(place))).exists() else "missing"
            row = (client_id, torrent.hash, torrent.name, torrent.total_size)
            if why:
                stay.append((*row, why))
            else:
                seen.add(hash.lower())
                ready.append(row)
        return ready, stay

    def start(self, items: Iterable[tuple[str, str]], *, quick: bool) -> dict[str, Any]:
        ready, _ = self._sort(items)
        if not ready:
            raise ValueError("None of these torrents can be moved now.")
        with self._lock:
            if self.active():
                raise ValueError("Torrents are being moved already.")
            with self._open() as db:
                db.execute("DELETE FROM item")
                db.executemany(
                    "INSERT INTO item (client_id, hash, name, size) VALUES (?,?,?,?)", ready
                )
            self.plan = {"state": "running", "quick": quick, "total": len(ready), "error": ""}
            self._keep_plan()
            self._launch()
        return self.state()

    # While it goes ---------------------------------------------------------------------------

    def active(self) -> bool:
        """Under way, or paused in the middle of a torrent: another one cannot begin."""
        if self.plan is None:
            return False
        if self.plan["state"] == "running" or (self._thread and self._thread.is_alive()):
            return True
        cut = "SELECT 1 FROM item WHERE state NOT IN ('waiting','done','stayed') LIMIT 1"
        with self._lock:
            return self._open().execute(cut).fetchone() is not None

    def resume(self) -> None:
        """The app starts: a move it was closed on goes on."""
        with self._lock:
            if self.plan is not None and self.plan["state"] == "running":
                self._launch()

    def pause(self) -> dict[str, Any]:
        with self._lock:
            if self.plan is not None and self.plan["state"] == "running":
                self.plan["state"] = "paused"
                self._keep_plan()
                self._halt.set()
        return self.state()

    def go_on(self) -> dict[str, Any]:
        with self._lock:
            if self.plan is not None and self.plan["state"] == "paused":
                self.plan.update(state="running", error="")
                self._keep_plan()
                self._launch()
        return self.state()

    def again(self) -> dict[str, Any]:
        """Try those that stayed once more."""
        with self._lock:
            if self.plan is not None and self.plan["state"] == "done":
                with self._open() as db:
                    db.execute("UPDATE item SET state='waiting', why='' WHERE state='stayed'")
                self.plan.update(state="running", error="", seen=False)
                self._keep_plan()
                self._launch()
        return self.state()

    def drop(self) -> dict[str, Any]:
        """Leave a paused move where it is: what did not move yet stays in its client."""
        with self._lock:
            if self.plan is not None and self.plan["state"] == "paused" and not self.active():
                self.plan["state"] = "done"
                with self._open() as db:
                    db.execute("DELETE FROM item WHERE state='waiting'")
                    total = db.execute("SELECT COUNT(*) FROM item").fetchone()[0]
                self.plan["total"] = total
                self._keep_plan()
        return self.state()

    def seen(self) -> dict[str, Any]:
        with self._lock:
            if self.plan is not None and self.plan["state"] == "done":
                self.plan["seen"] = True
                self._keep_plan()
        return self.state()

    def close(self) -> None:
        self._closed = True
        self._halt.set()
        if self._thread is not None:
            self._thread.join(timeout=10)
        with self._lock:
            if self._db is not None and not (self._thread and self._thread.is_alive()):
                self._db.close()

    def brief(self) -> dict[str, Any] | None:
        """For the list's status line; nothing once the owner has seen how it ended."""
        if self.plan is None or (self.plan["state"] == "done" and self.plan.get("seen")):
            return None
        with self._lock:
            behind = self._behind()[0]
        return {"state": self.plan["state"], "done": behind, "total": self.plan["total"]}

    def _behind(self) -> tuple[int, int]:
        row = (
            self._open()
            .execute(
                "SELECT COUNT(*), COALESCE(SUM(size), 0) FROM item WHERE state IN ('done','stayed')"
            )
            .fetchone()
        )
        return int(row[0]), int(row[1])

    def state(self) -> dict[str, Any]:
        if self.plan is None:
            return {"state": "none"}
        with self._lock:
            db = self._open()
            behind, size = self._behind()
            stayed = db.execute("SELECT name, why FROM item WHERE state='stayed'").fetchall()
            left, left_size, slow, slow_size = db.execute(
                "SELECT COUNT(*), COALESCE(SUM(size), 0), COALESCE(SUM(why=?), 0),"
                " COALESCE(SUM(size * (why=?)), 0) FROM item WHERE state NOT IN ('done','stayed')",
                (WHOLE, WHOLE),
            ).fetchone()
            sources = [r[0] for r in db.execute("SELECT DISTINCT client_id FROM item")]
        spent, (count, sized) = time.monotonic() - self._begun, self._since
        if self.plan["quick"]:
            pace = spent / (behind - count) if behind - count >= 5 else QUICK_SECONDS
            seconds = (left - slow) * pace + slow_size / READ_RATE
        else:
            pace = spent / (size - sized) if size - sized > READ_RATE * 30 else 1 / READ_RATE
            seconds = left_size * pace
        return {
            **self.plan,
            "done": behind,
            "moved": behind - len(stayed),
            "stayed": self._reasons([(r["name"], r["why"]) for r in stayed]),
            "left": seconds,
            "now": self._now if self.plan["state"] == "running" else "",
            "clients": sources,
        }

    # The work --------------------------------------------------------------------------------

    def _launch(self) -> None:
        """Under the lock."""
        if self._closed:
            return
        before = self._thread
        self._halt = halt = threading.Event()

        def work() -> None:
            if before is not None:
                before.join()  # it finishes the step it was on
            self._work(halt)

        self._begun, self._since = time.monotonic(), self._behind()
        self._thread = threading.Thread(target=work, daemon=True, name="client move")
        self._thread.start()

    def _next(self) -> Item | None:
        with self._lock:
            row = (
                self._open()
                .execute(
                    "SELECT * FROM item WHERE state NOT IN ('done','stayed')"
                    " ORDER BY state='waiting', why=?, position LIMIT 1",
                    (WHOLE,),
                )
                .fetchone()
            )
        return Item(**{**dict(row), "running": bool(row["running"])}) if row else None

    def _others(self) -> bool:
        """Whether some are waiting that may only need a quick check."""
        waits = "SELECT 1 FROM item WHERE state='waiting' AND why<>? LIMIT 1"
        with self._lock:
            return self._open().execute(waits, (WHOLE,)).fetchone() is not None

    def _set(self, item: Item, state: str, why: str = "") -> None:
        item.state, item.why = state, why
        with self._lock, self._open() as db:
            db.execute(
                "UPDATE item SET state=?, why=?, running=? WHERE position=?",
                (state, why, int(item.running), item.position),
            )

    def _work(self, halt: threading.Event) -> None:
        failing = 0.0
        while not halt.is_set():
            item = self._next()
            if item is None:
                with self._lock:
                    if not halt.is_set() and self.plan is not None:
                        self.plan["state"] = "done"
                        self._keep_plan()
                return
            self._now = item.name
            try:
                self._advance(item, halt)
                failing = 0.0
            except Interrupted:
                return
            except Outage as outage:
                failing = failing or time.monotonic()
                if time.monotonic() - failing > OUTAGE:
                    with self._lock:
                        if self.plan is not None and self.plan["state"] == "running":
                            self.plan.update(state="paused", error=str(outage))
                            self._keep_plan()
                    return
                halt.wait(3)
            except Exception:  # noqa: BLE001 - one torrent must not stop the others
                logger.warning("A torrent could not be moved.", exc_info=True)
                # Its state says how far it went: the way back undoes that much.
                # Still waiting, nothing was done: what the built-in client holds is not ours.
                over = item.state in ("waiting", "back")
                self._set(item, "stayed" if over else "back", "client")

    def _advance(self, item: Item, halt: threading.Event) -> None:
        """Take this torrent through what is left of its steps."""
        try:
            old, own = self.old(item.client_id), self.own()
        except (ValueError, KeyError, ConnectionError):  # removed or switched off meanwhile
            raise Outage("") from None
        steps = {
            "waiting": self._add,
            "adding": self._add,
            "handing": self._hand,
            "leaving": self._leave,
            "back": self._back,
        }
        while item.state in steps:
            try:
                steps[item.state](item, old, own, halt)
            except (Interrupted, Outage):
                raise
            except Stays as stays:
                self._set(item, "back", stays.why)
            except Exception:
                for side in (old, own):
                    try:
                        side.client.check()
                    except Exception:  # noqa: BLE001 - whatever its library raises
                        raise Outage(side.name) from None
                raise
            if item.state == "waiting":  # put off
                return
            if halt.is_set() and item.state in steps:
                raise Interrupted

    @staticmethod
    def _until(condition: Callable[[], Any], halt: threading.Event | None, limit: float) -> Any:
        end = time.monotonic() + limit
        while True:
            if found := condition():
                return found
            if time.monotonic() > end:
                return None
            if halt is not None and halt.is_set():
                raise Interrupted
            time.sleep(0.05)

    def _add(self, item: Item, old: Side, own: Side, halt: threading.Event) -> None:
        def checkpoint() -> None:
            if halt.is_set():
                raise Interrupted

        late = item.why if item.why == WHOLE else ""
        torrent = old.client.torrent(item.hash)
        if item.state == "waiting":
            why = "gone" if torrent is None else moment(torrent)
            if not why and own.client.torrent(item.hash, with_files=False) is not None:
                why = "there"
            why = why or old.held(item.hash)
            if why:
                self._set(item, "stayed", why)
                return
            item.running = not torrent.state.casefold().startswith(STOPPED)
            self._set(item, "adding", late)
        elif torrent is None:
            raise Stays("gone")
        elif own.client.torrent(item.hash, with_files=False) is not None:
            own.client.remove(item.hash, delete_files=False)  # ours, from before it was cut short
        folder = Path(old.to_local(str(torrent.save_path)))
        files = old.client.file_listing(item.hash)
        files = sorted(files, key=lambda f: f.index)
        check_files(folder, files, checkpoint)
        data = old.metadata(item.hash)
        held: set[int] = set()
        if not any(f.wanted for f in files):
            held = verified(old.client, item.hash)
            check_partial(folder, files, data, held)
        elif torrent.progress < 1:
            raise Stays("incomplete")
        quick = bool(self.plan and self.plan["quick"]) and all(f.wanted for f in files)
        if quick:
            try:
                quick = check_pieces(folder, files, data)
            except OSError:
                raise Stays("missing") from None
        if not quick and not late and self.plan and self.plan["quick"]:
            if self._others():
                self._set(item, "waiting", WHOLE)
                return
            self._set(item, "adding", WHOLE)
        read = getattr(old.client, "announce_entries", None)
        trackers = [(entry.url, entry.tier) for entry in read(item.hash)] if read else []
        own.client.take(data, own.to_client(str(folder)), files, trackers, torrent, quick=quick)

        def checked() -> Torrent | None:
            found = own.client.torrent(item.hash, with_files=False)
            if found is None:
                raise Stays("client")
            return None if found.state.casefold().startswith("checking") else found

        found = self._until(checked, halt, WAIT if quick else float("inf"))
        if found is None:
            raise Stays("client")
        if found.state.casefold() in BROKEN:
            raise Stays("missing")
        if held - verified(own.client, item.hash) if held else found.progress < 1:
            raise Stays("piece")
        self.keep(item.client_id, item.hash)
        self._set(item, "handing")

    def _hand(self, item: Item, old: Side, own: Side, halt: threading.Event) -> None:
        """From one to the other. Not left halfway by a pause: it takes a moment."""
        if own.client.torrent(item.hash, with_files=False) is None:
            raise Stays("client")
        if item.running:
            if old.client.torrent(item.hash, with_files=False) is None:
                raise Stays("gone")
            old.client.pause(item.hash)

            def quiet() -> bool:
                found = old.client.torrent(item.hash, with_files=False)
                return found is None or found.state.casefold().startswith(STOPPED)

            if not self._until(quiet, None, WAIT):
                raise Stays("client")
            own.client.start(item.hash)

            def shared() -> Torrent | None:
                found = own.client.torrent(item.hash, with_files=False)
                if found is None or found.state.casefold() in BROKEN:
                    raise Stays("missing")
                return found if found.is_seeding else None

            if not self._until(shared, None, WAIT):
                raise Stays("client")
        self._set(item, "leaving")

    def _leave(self, item: Item, old: Side, own: Side, halt: threading.Event) -> None:
        def gone() -> bool:
            return old.client.torrent(item.hash, with_files=False) is None

        if not gone():
            old.client.remove(item.hash, delete_files=False)
            if not self._until(gone, None, WAIT):
                raise Stays("client")
        self._set(item, "done")
        self.changed(item.client_id)

    def _back(self, item: Item, old: Side, own: Side, halt: threading.Event) -> None:
        """It goes on in the old client, as before."""
        if own.client.torrent(item.hash, with_files=False) is not None:
            if item.why == "client" and old.client.torrent(item.hash, with_files=False) is None:
                # The old client let it go all the same: this one is all that shares it.
                if item.running:
                    own.client.start(item.hash)
                self._set(item, "done")
                self.changed(item.client_id)
                return
            own.client.remove(item.hash, delete_files=False)
        found = old.client.torrent(item.hash, with_files=False)
        if item.running and found is not None and found.state.casefold().startswith(STOPPED):
            old.client.start(item.hash)
        self._set(item, "stayed", item.why or "client")
        self.changed(item.client_id)
