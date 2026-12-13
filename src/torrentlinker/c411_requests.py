"""c411 release requests: read the open ones, match them with the Library, answer one (#187).

Reading and matching change nothing on c411. The only write is one fill, which the Owner
confirms and the browser companion sends (see `companion_extension/requests.js`)."""

from __future__ import annotations

import re
import threading
import time
import unicodedata
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import PurePosixPath
from typing import Any

from torrentlinker.companion_downloads import SessionFetchError
from torrentlinker.poster_cache import valid_poster_url

ORIGIN = "https://c411.org"
MAX_PAGES = 60  # 6,000 requests per status; c411 had 3,176 open on 13 December 2026
PROPOSAL_DAYS = 3
STATUSES = ("open", "pending", "filled", "closed", "rejected", "contested")
LIST_CRITERIA = ("resolution", "language", "source", "season", "format", "platform")
FORMATS = ("EPUB", "PDF", "MOBI", "AZW3", "CBZ", "CBR", "FLAC", "MP3", "M4B", "M4A", "OGG", "WAV")
LANGUAGES = ("MULTI", "VFF", "VFQ", "VF2", "VFI", "VOSTFR", "VF", "VO")
UNKNOWN_CATEGORY = "Autres"
NO_COMPANION = "Connect the updated companion and keep a signed-in c411 tab open."


def norm(text: str) -> str:
    """A title as people read it: no case, accent, punctuation or leading article."""
    plain = "".join(
        c for c in unicodedata.normalize("NFKD", str(text)) if not unicodedata.combining(c)
    )
    words = re.findall(r"[^\W_]+", plain.casefold().replace("&", " and "))
    while words and words[0] in {"the", "le", "la", "les", "l", "un", "une"} and len(words) > 1:
        words.pop(0)
    return " ".join(words)


# Release facts ------------------------------------------------------------------------------


@dataclass(frozen=True)
class Facts:
    """What a release name says about itself, in c411's request vocabulary. None: not said."""

    resolution: str | None = None
    languages: frozenset[str] = frozenset()
    source: str | None = None
    seasons: frozenset[int] = frozenset()
    format: str | None = None


def _resolution(info: dict) -> str | None:
    size = str(info.get("screen_size") or "")
    if size in {"2160p", "4K"}:
        return "2160p"
    if size in {"1080p", "1080i"}:
        return "1080p"
    if size == "720p":
        return "720p"
    if size in {"480p", "576p", "480i", "576i"}:
        return "SD"
    return None


def _source(name: str, info: dict) -> str | None:
    others = info.get("other") or []
    others = others if isinstance(others, list) else [others]
    if re.search(r"\bhd[ ._-]?light\b", name, re.I):
        return "HDLight"
    if re.search(r"\b4k[ ._-]?light\b", name, re.I):
        return "4KLight"
    if re.search(r"\bbdmv\b", name, re.I):
        return "BDMV"
    if "Remux" in others:
        return "Remux"
    source = str(info.get("source") or "")
    if source in {"Blu-ray", "Ultra HD Blu-ray"}:
        return "BluRay"
    if source == "HDTV":
        return "HDTV"
    if source == "Web":
        if "Rip" in others:
            return "WEBRip"
        if re.search(r"\bweb[ ._-]?dl\b", name, re.I):
            return "WEB-DL"
    return None  # "WEB" alone does not say WEB-DL or WEBRip


def release_facts(name: str, files: Iterable[str] = ()) -> Facts:
    """The resolution, language, source and season a release name carries (the release
    parser the Library already uses), plus the format its main file's extension gives."""
    from torrentlinker.queries import _guess

    info = dict(_guess(name))
    seasons = info.get("season")
    seasons = seasons if isinstance(seasons, list) else [seasons] if seasons is not None else []
    tokens = {
        t.upper() for t in re.findall(r"(?<![A-Za-z0-9])[A-Za-z0-9]{2,12}(?![A-Za-z0-9])", name)
    }
    if "TRUEFRENCH" in tokens:
        tokens.add("VFF")
    suffixes = {PurePosixPath(f).suffix[1:].upper() for f in files}
    suffix = next((f for f in FORMATS if f in suffixes), "")
    return Facts(
        resolution=_resolution(info),
        languages=frozenset(t for t in LANGUAGES if t in tokens),
        source=_source(name, info),
        seasons=frozenset(s for s in seasons if isinstance(s, int)),
        format=suffix or None,
    )


def check(criteria: dict[str, list[str]], facts: Facts) -> list[dict]:
    """One chip per requested value: ok True (the release has it), False (it does not) or None
    (the name does not say, or TorrentLinker cannot tell)."""
    chips = []
    for key, values in criteria.items():
        for value in values:
            ok: bool | None = None
            if key == "resolution" and facts.resolution:
                ok = facts.resolution.casefold() == value.casefold()
            elif key == "language" and facts.languages:
                ok = value.upper() in facts.languages
            elif key == "source" and facts.source:
                ok = facts.source.casefold() == value.casefold()
            elif key == "season" and facts.seasons:
                ok = value.isdigit() and int(value) in facts.seasons
            elif key == "format" and facts.format:
                ok = facts.format.casefold() == value.casefold()
            label = f"S{int(value):02d}" if key == "season" and value.isdigit() else value
            chips.append({"k": key, "label": label, "ok": ok})
    return chips


def fitness(chips: list[dict]) -> int:
    return (
        sum(c["ok"] is True for c in chips) * 2
        - sum(c["ok"] is False for c in chips) * 4
        - sum(c["ok"] is None for c in chips)
    )


# Reading ------------------------------------------------------------------------------------


def _integer(value: Any, default: int = 0) -> int:
    return value if type(value) is int and value >= 0 else default


def _instant(value: Any) -> float:
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0


def trim(row: dict) -> dict | None:
    """What a request list row keeps; None when it is not a request (c411 changed its format)."""
    identifier, title, status = row.get("id"), row.get("title"), row.get("status")
    if type(identifier) is not int or identifier < 1 or not isinstance(title, str):
        return None
    if status not in STATUSES:
        return None
    criteria: dict[str, list[str]] = {}
    raw = row.get("criteria")
    for key in LIST_CRITERIA:
        values = raw.get(key) if isinstance(raw, dict) else None
        if isinstance(values, list):
            kept = [str(v)[:40] for v in values if isinstance(v, (str, int)) and v != ""]
            if kept:
                criteria[key] = kept
    provider = row.get("workProvider")
    url = str(row.get("workUrl") or "")
    tmdb = row.get("tmdbId") if provider == "tmdb" else None
    poster = str(row.get("posterUrl") or "")
    year = row.get("releaseYear")
    return {
        "id": identifier,
        "title": title[:200],
        "status": status,
        "year": year if type(year) is int and 1800 < year < 2200 else None,
        "cat": str(row.get("categoryName") or row.get("categorySlug") or UNKNOWN_CATEGORY)[:60],
        "bounty": _integer(row.get("totalStaked")),
        "votes": _integer(row.get("upvotes")),
        "created": _instant(row.get("createdAt")),
        "poster": poster if valid_poster_url(poster) else "",
        "tmdb": str(tmdb) if type(tmdb) is int and tmdb > 0 else "",
        "tmdb_type": "tv" if "/tv/" in url else "movie" if "/movie/" in url else "",
        "criteria": criteria,
    }


def read_all(
    session: Any, stop: Callable[[], bool] = lambda: False, clock: Callable[[], float] = time.time
) -> dict:
    """Every open and pending request, read through the browser session (fixed routes, one
    page at a time). Any failure stops the read: nothing partial is kept."""
    rows: list[dict] = []
    open_total = 0
    for status in ("open", "pending"):
        page = 1
        while True:
            if stop():
                raise InterruptedError("Reading the c411 requests was cancelled.")
            data = session.read_json(
                f"/api/requests?status={status}&sort=newest&limit=100&page={page}"
            )
            listed, paging = data.get("requests"), data.get("pagination")
            if not isinstance(listed, list) or not isinstance(paging, dict):
                raise SessionFetchError("c411 changed the format of its requests. Nothing kept.")
            kept = [r for r in (trim(x) for x in listed if isinstance(x, dict)) if r]
            if len(kept) != len(listed):
                raise SessionFetchError("c411 changed the format of its requests. Nothing kept.")
            rows.extend(r for r in kept if r["status"] == status)
            if status == "open":
                open_total = _integer(paging.get("total"), open_total)
            pages = _integer(paging.get("totalPages"), 1)
            if page >= min(pages, MAX_PAGES):
                break
            page += 1
    return {
        "read_at": clock(),
        "open_total": open_total or sum(r["status"] == "open" for r in rows),
        "rows": rows,
    }


# Matching -----------------------------------------------------------------------------------


@dataclass
class Source:
    """A Local Item the Library holds that c411 has no release of."""

    path: str
    name: str
    size: int
    category: int | None
    title: str
    year: int | None
    tmdb: str
    tmdb_type: str
    facts: Facts
    files: list[str] = field(default_factory=list)


def quality(facts: Facts) -> str:
    parts = [facts.resolution, *sorted(facts.languages), facts.source, facts.format]
    return " · ".join(p for p in parts if p)


def source_of(entry: Any, category: int | None) -> Source:
    """What the Library says of a Local Item: its TMDb id (name or .nfo), title, year and
    release facts."""
    from torrentlinker.queries import find_ids, parse_name

    item = entry.item
    info = dict(parse_name(item))
    year = info.get("year")
    ids = find_ids(item)
    return Source(
        path=str(item.path),
        name=item.path.name,
        size=item.size,
        category=category,
        title=str(info.get("title") or item.path.stem),
        year=year if isinstance(year, int) else None,
        tmdb=ids.tmdb or "",
        tmdb_type="tv" if info.get("type") == "episode" else "movie",
        facts=release_facts(item.path.name, item.files),
        files=list(item.files),
    )


class Matcher:
    """Finds, for each request, the Local Item that may fill it."""

    def __init__(self, sources: list[Source]):
        self.by_tmdb: dict[str, list[Source]] = {}
        self.by_title: dict[tuple[str, int], list[Source]] = {}
        for source in sources:
            if source.tmdb:
                self.by_tmdb.setdefault(source.tmdb, []).append(source)
            if source.year and (key := norm(source.title)):
                self.by_title.setdefault((key, source.year), []).append(source)

    def find(self, request: dict) -> tuple[str, Source, list[dict]] | None:
        """(strength, item, chips). `strong`: the same TMDb id and every requested criterion
        met; `partial`: the same TMDb id, a criterion unmet or unknown; `weak`: the same title
        and year only, never a title without a year."""
        criteria = request["criteria"]
        same: list[tuple[Source, list[dict]]] = []
        strength = "strong"
        if request["tmdb"]:
            for source in self.by_tmdb.get(request["tmdb"], []):
                if request["tmdb_type"] and request["tmdb_type"] != source.tmdb_type:
                    continue
                same.append((source, check(criteria, source.facts)))
        if not same and request["year"] and (key := norm(request["title"])):
            for source in self.by_title.get((key, request["year"]), []):
                if request["tmdb"] and source.tmdb and request["tmdb"] != source.tmdb:
                    continue  # two different works with the same title and year
                same.append((source, check(criteria, source.facts)))
            strength = "weak"
        if not same:
            return None
        source, chips = max(same, key=lambda pair: fitness(pair[1]))
        if strength == "strong" and any(c["ok"] is not True for c in chips):
            strength = "partial"
        return strength, source, chips


def covered(request: dict, titles: list[tuple[str, str]]) -> bool:
    """Whether the Catalogue already holds a release of the same work that meets every
    requested resolution, language, source and season (what it can tell from the names)."""
    wanted = {
        k: v
        for k, v in request["criteria"].items()
        if k in {"resolution", "language", "source", "season"}
    }
    for kind, title in titles:
        if request["tmdb_type"] and kind and kind != request["tmdb_type"]:
            continue
        if all(c["ok"] is True for c in check(wanted, release_facts(title))):
            return True
    return False


# The view -----------------------------------------------------------------------------------


def days_left(deadline: float, now: float) -> int:
    """Whole days before the author's deadline, counting a started day (never below 0)."""
    return max(0, -int((now - deadline) // 86400))


def view(
    snapshot: dict,
    matcher: Matcher,
    ignored: set[int],
    tagged: set[int],
    on_c411: set[int],
    extra: int = 300,
) -> dict:
    """The requests as the Upload tab shows them: every one with a Library match or already
    covered, and the most staked of the others."""
    rows = []
    plain = []
    for request in snapshot["rows"]:
        if request["id"] in tagged:
            continue  # already answered by a Local Draft; Suivi follows it
        found = matcher.find(request)
        row = {
            "id": request["id"],
            "title": request["title"],
            "year": request["year"],
            "cat": request["cat"],
            "bounty": request["bounty"],
            "votes": request["votes"],
            "created": request["created"],
            "poster": request["poster"],
            "status": request["status"],
            "onC411": request["id"] in on_c411,
            "tmdb": request["tmdb"],
            "ignored": request["id"] in ignored,
            "criteria": found[2] if found else check(request["criteria"], Facts()),
            "match": None,
        }
        if found:
            strength, source, _ = found
            row["match"] = {
                "strength": strength,
                "item": {
                    "title": source.title,
                    "year": source.year,
                    "quality": quality(source.facts),
                    "size": source.size,
                    "path": source.path,
                    "name": source.name,
                    "category": source.category,
                    "season": min(source.facts.seasons) if source.facts.seasons else None,
                },
            }
            rows.append(row)
        elif row["ignored"] or row["onC411"] or request["status"] != "open":
            rows.append(row)
        else:
            plain.append(row)
    plain.sort(key=lambda r: (-r["bounty"], -r["votes"]))
    return {
        "companion": True,
        "read_at": snapshot["read_at"],
        "open_total": snapshot["open_total"],
        "requests": rows + plain[:extra],
    }


def request_link(request: dict) -> dict:
    """What a Local Draft stores of the request it answers."""
    return {
        "id": request["id"],
        "title": request["title"],
        "bounty": request["bounty"],
        "url": f"{ORIGIN}/requests/{request['id']}",
    }


# Following a proposal -----------------------------------------------------------------------


def follow(read: dict, infohash: str, bounty: int, now: float) -> dict | None:
    """The proposal state of one request read as `{request, proposal}`, for our torrent.
    None when the read says nothing usable."""
    request, proposal = read.get("request"), read.get("proposal")
    if not isinstance(request, dict):
        return None
    status = request.get("status")
    mine = isinstance(proposal, dict) and str(proposal.get("torrentHash") or "").lower() == infohash
    if status == "filled":
        filled = str(request.get("filledByTorrentHash") or "").lower()
        if filled == infohash:
            return {"state": "accepted", "reward": _integer(request.get("totalStaked"), bounty)}
        return {"state": "other"}
    if mine:
        assert isinstance(proposal, dict)
        state = proposal.get("status")
        if state == "pending":
            deadline = _instant(proposal.get("validationDeadline")) or now + PROPOSAL_DAYS * 86400
            return {"state": "waiting", "deadline": deadline}
        if state == "accepted":
            return {"state": "accepted", "reward": _integer(request.get("totalStaked"), bounty)}
        if state in {"rejected", "refused"}:
            reason = str(proposal.get("rejectReason") or "")[:1000]
            return {"state": "refused", "reason": reason}
        return None
    if status in {"closed", "rejected"}:
        return {"state": "other"}
    return None


# The service --------------------------------------------------------------------------------

REFUSALS = {
    "origin": "Open c411.org in the browser the companion runs in.",
    "account": "The browser is signed in to another c411 account than the one connected here.",
    "schema": "c411 answered in a format TorrentLinker does not know.",
    "closed": "c411 refused the proposal: the request is no longer open, or it already has one.",
    "own": "c411 does not accept a proposal on your own request.",
    "unpublished": "This torrent is not published on c411 yet.",
    "token": "The c411 page gave no token. Reload the c411 tab.",
    "auth": "Sign in to c411 in the browser the companion runs in.",
    "permission": "c411 refused the proposal for this account.",
    "rate": "c411 asked to wait before the next call. Try again later.",
    "network": "c411 did not answer. Check the request on c411 before trying again.",
    "receipt": "c411 did not confirm the proposal. Check the request on c411 before trying again.",
    "expired": "The proposal expired before it was sent.",
}


class Requests:
    """The Upload workspace's c411 requests: read, match, ignore, follow and propose."""

    _lock = threading.Lock()
    _reading: set[str] = set()

    def __init__(
        self,
        store: Any,
        session: Any,
        indexer: Callable[[], Any],
        clock: Callable[[], float] = time.time,
    ):
        self.store, self.session, self.indexer, self.clock = store, session, indexer, clock

    def account(self) -> str:
        return str(self.session.community_account())

    def read(self, account: str, stop: Callable[[], bool] = lambda: False) -> dict:
        """Read every open request again (through the companion) and keep it with its time."""
        with self._lock:
            if account in self._reading:
                raise ValueError("The requests are already being read.")
            self._reading.add(account)
        try:
            try:
                snapshot = read_all(self.session, stop, self.clock)
            except SessionFetchError as error:
                raise ValueError(str(error)) from error
            held = self.store.catalogue_by_tmdb(
                [r["tmdb"] for r in snapshot["rows"] if r["status"] == "open" and r["tmdb"]]
            )
            snapshot["covered"] = [
                r["id"]
                for r in snapshot["rows"]
                if r["tmdb"] in held and covered(r, held[r["tmdb"]])
            ]
            self.store.save_c411_requests(account, snapshot["read_at"], snapshot)
            return snapshot
        finally:
            with self._lock:
                self._reading.discard(account)

    def state(
        self, sources: list[Source], drafts: list[dict], refresh: bool, stop: Callable[[], bool]
    ) -> dict:
        if not self.session.paired:
            return {"companion": False}
        account = self.account()
        snapshot = self.read(account, stop) if refresh else self.store.c411_requests(account)
        if snapshot is None:
            return {"companion": True, "read_at": 0, "open_total": 0, "requests": []}
        tagged = {d["form"]["c411_request"]["id"] for d in drafts if d["form"].get("c411_request")}
        return view(
            snapshot,
            Matcher(sources),
            self.store.c411_ignored(account),
            tagged,
            set(snapshot.get("covered", [])),
        )

    def ignore(self, request_id: int | None) -> None:
        if request_id is not None and (type(request_id) is not int or request_id < 1):
            raise ValueError("Use a c411 request number.")
        self.store.c411_ignore(self.account(), request_id)

    def link(self, request_id: int, current: dict | None = None) -> dict:
        """The request a draft may carry, as the last read of c411 describes it."""
        if current and current.get("id") == request_id:
            return current
        snapshot = self.store.c411_requests(self.account())
        found = (
            next((r for r in snapshot["rows"] if r["id"] == request_id), None) if snapshot else None
        )
        if found is None or found["status"] != "open":
            raise ValueError("This c411 request is not in the last reading. Refresh the requests.")
        return request_link(found)

    def published(self, infohash: str) -> bool:
        """Whether c411 lists this torrent (found by its info hash with the configured key)."""
        import httpx

        from torrentlinker.indexer import KeyRefused, RateLimited

        try:
            detail = self.indexer().torrent_json(infohash)
        except httpx.HTTPStatusError as error:
            if error.response.status_code == 404:
                return False
            raise ValueError("c411 could not confirm the publication. Try again later.") from None
        except (httpx.HTTPError, KeyRefused, RateLimited, ValueError):
            raise ValueError("c411 could not confirm the publication. Try again later.") from None
        return isinstance(detail, dict) and str(detail.get("infoHash") or "").lower() == infohash

    @staticmethod
    def _proposal(record: dict) -> dict:
        return dict((record.get("result") or {}).get("proposal") or {})

    def _save(self, record: dict, proposal: dict) -> None:
        self.store.update_local_draft_result(
            record["id"], {**record["result"], "proposal": proposal}
        )

    def track(self, drafts: list[dict]) -> dict:
        """Look again at the drafts that answer a request: published yet? what did the author
        say? Reads only. Stops at the first c411 problem and says which."""
        changed, problem = 0, ""
        for record in drafts:
            link = record["form"].get("c411_request")
            infohash = str((record.get("result") or {}).get("hash") or "")
            if (
                record["status"] != "sent"
                or not link
                or not re.fullmatch(r"[a-f0-9]{40}", infohash)
            ):
                continue
            proposal = self._proposal(record) or {"state": "draft"}
            try:
                if proposal["state"] == "draft":
                    if self.published(infohash):
                        self._save(record, {**proposal, "state": "published"})
                        changed += 1
                elif proposal["state"] in {"published", "waiting", "uncertain"}:
                    after = follow(
                        self.session.read_json(f"/api/requests/{link['id']}"),
                        infohash,
                        link.get("bounty", 0),
                        self.clock(),
                    )
                    if after is None and proposal["state"] == "uncertain":
                        after = {"state": "published"}  # c411 kept nothing: it did not go through
                    if after and after != {k: proposal.get(k) for k in after}:
                        self._save(record, after)
                        changed += 1
            except (SessionFetchError, ValueError) as error:
                problem = str(error)
                break
        return {"changed": changed, "problem": problem}

    def propose(self, record: dict, revision: int) -> dict:
        """Send one fill to c411, through the companion. The Owner confirmed it in a dialog; this
        runs once and never retries. Needs the torrent published on c411."""
        link = record["form"].get("c411_request")
        infohash = str((record.get("result") or {}).get("hash") or "")
        if record["revision"] != revision or record["status"] != "sent" or not link:
            raise ValueError("Local Draft changed. Reload it before proposing.")
        if not re.fullmatch(r"[a-f0-9]{40}", infohash):
            raise ValueError("This draft has no torrent to propose.")
        with self._lock:
            current = self.store.local_draft(record["id"])
            if self._proposal(current).get("state") != "published":
                raise ValueError("Publish the draft on c411, then refresh the tracking first.")
            if not self.published(infohash):
                raise ValueError("This torrent is not published on c411 yet.")
            self._save(current, {"state": "sending", "at": self.clock()})
        try:
            outcome = self.session.fill_request(link["id"], infohash)
        except SessionFetchError as error:
            self._save(current, {"state": "published", "error": str(error)})
            raise ValueError(str(error)) from error
        now = self.clock()
        if outcome["outcome"] == "proposed":
            deadline = float(outcome.get("deadline") or now + PROPOSAL_DAYS * 86400)
            self._save(current, {"state": "waiting", "deadline": deadline, "at": now})
            return {"ok": True, "days": days_left(deadline, now)}
        if outcome["outcome"] == "uncertain":
            self._save(current, {"state": "uncertain", "at": now})
            raise ValueError(
                REFUSALS.get(outcome.get("reason", ""), REFUSALS["network"])
                + " Nothing was sent again."
            )
        text = REFUSALS.get(outcome.get("reason", ""), "c411 refused the proposal.")
        if outcome.get("message"):
            text += f" ({outcome['message']})"
        self._save(current, {"state": "published", "error": text})
        raise ValueError(text)
