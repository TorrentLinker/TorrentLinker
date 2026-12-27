"""The owner's c411 session, held by TorrentLinker itself instead of a browser extension.

The person signs in on c411's own page; this module receives the two cookies that page left and
keeps them with the other secrets. It answers the same queue as the extension (CompanionDownloads
and CommunityActions), with the same rules: fixed routes only, the account checked before each
write, and a write never sent twice. c411 ends a session seven days after the sign-in, whatever
is done with it: nothing here tries to renew it.
"""

from __future__ import annotations

import base64
import contextlib
import html
import logging
import math
import re
import threading
import time
import unicodedata
import zlib
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

import httpx

from torrentlinker import net
from torrentlinker.companion_downloads import MAX_READ, MAX_TORRENT, READ_ROUTES

if TYPE_CHECKING:
    from torrentlinker.profile_workspace import ProfileWorkspace

logger = logging.getLogger(__name__)

ORIGIN = "https://c411.org"
SESSION_COOKIE, CSRF_COOKIE = "__Host-c411_session", "__csrf"
SESSION_SECRET, CSRF_SECRET = "c411-session", "c411-session-csrf"
NAME_SECRET, LOGIN_SECRET = "c411-login-name", "c411-login-file"
LOGIN_LIMIT = 256 * 1024
WARN_BEFORE = 86400  # seconds before the end when the reminder leaves
LIFETIME = 7 * 86400  # seconds: what c411 gives a session from its sign-in
SNAPSHOT_EVERY = 120
COMMUNITY_EVERY = 30
LEDGER_EVERY = 6 * 3600  # the Zen ledger changes about once a day
MAX_PAGE = 2 * 1024 * 1024

_HASH = "[a-f0-9]{40}"
_NUMBER = "[1-9][0-9]{0,9}"
# Everything the session may read, and the four things it may write. Never an address built
# from anything else.
GET_ROUTES = (
    *READ_ROUTES,
    re.compile(r"/"),  # the page that carries the token a write needs
    re.compile(r"/api/user/profile"),
    re.compile(r"/api/profile/detailed-stats"),
    re.compile(rf"/api/profile/active-seeds\?page={_NUMBER}&perPage=(?:2|25)"),
    re.compile(rf"/api/tokens/history\?page={_NUMBER}&perPage=25"),
    re.compile(r"/api/ic/actions-catalog"),
    re.compile(r"/api/ic/recent-actions\?limit=50(?:&cursor=[0-9]{1,15})?"),
    re.compile(r"/api/messages/channels\?space=public"),
    re.compile(rf"/api/messages/channels/{_NUMBER}/slow-mode-status"),
    re.compile(rf"/api/messages/channels/{_NUMBER}\?limit=30"),
    re.compile(rf"/api/torrents/{_HASH}(?:/download)?"),
    re.compile(rf"/api/torrents/{_HASH}/comments\?page={_NUMBER}&limit=20&sort=recent"),
)
POST_ROUTES = (
    re.compile(rf"/api/messages/channels/{_NUMBER}/messages"),
    re.compile(rf"/api/torrents/{_HASH}/trust-vote"),
    re.compile(rf"/api/torrents/{_HASH}/comments"),
    re.compile(r"/api/requests/[1-9][0-9]{0,8}/fill"),
)


class SiteError(Exception):
    """A read c411 did not answer as expected: `status` is 0 when it is not an HTTP refusal."""

    def __init__(self, reason: str, status: int = 0, retry_after: int = 60) -> None:
        super().__init__(reason)
        self.reason, self.status, self.retry_after = reason, status, retry_after


def retry_after(value: str | None) -> int:
    """Seconds from a Retry-After header, a number or a date; never less than a minute."""
    seconds = 60.0
    value = (value or "").strip()
    if re.fullmatch(r"\d+(?:,\s*\d+)*", value):
        seconds = max(int(v) for v in value.split(","))
    elif value:
        with contextlib.suppress(ValueError, TypeError):
            seconds = parsedate_to_datetime(value).timestamp() - time.time()
    return max(60, min(86400, math.ceil(seconds)))


def number(value: Any) -> int | float | None:
    if type(value) not in (int, float) or not math.isfinite(value):
        return None
    return value


def integer(value: Any) -> int:
    if type(value) is not int:
        raise SiteError("schema")
    return value


def words(text: Any) -> str:
    """A message without markup, accents, case or punctuation, to recognise a repeated one."""
    text = unicodedata.normalize("NFKD", re.sub(r"<[^>]*>", " ", str(text)))
    text = "".join(c for c in text if not unicodedata.combining(c)).lower()
    return " ".join(re.sub(r"[\W_]+", " ", text).split())


def text(value: Any) -> str | None:
    return value[:160] if isinstance(value, str) else None


class NotConfirmed(ValueError):
    """c411 does not know this session, or not yet."""


class NotSignedIn(NotConfirmed):
    """c411 has opened a session but refuses it: the sign-in window must stay open and ask again."""


class Site:
    """c411 as the signed-in owner sees it. One object serves one batch, then closes."""

    def __init__(self, cookies: dict[str, str], transport: httpx.BaseTransport | None = None):
        options: dict[str, Any] = {"transport": transport} if transport else {"service": "trackers"}
        # The cookies are sent by hand: no jar, so nothing can be sent anywhere else.
        self.cookies = dict(cookies)
        self.changed = False
        self.expires: float | None = None
        self.lock = threading.Lock()
        self.http = (httpx.Client if transport else net.client)(
            base_url=ORIGIN,
            timeout=30,
            follow_redirects=False,
            headers={"User-Agent": "TorrentLinker", "Accept": "application/json"},
            **options,
        )

    def close(self) -> None:
        self.http.close()

    def __enter__(self) -> Site:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def _headers(self) -> dict[str, str]:
        with self.lock:
            return {"Cookie": "; ".join(f"{k}={v}" for k, v in self.cookies.items() if v)}

    def _learn(self, response: httpx.Response) -> None:
        """Keep a cookie c411 replaces, as a browser would. One it deletes is left to the next
        answer, which says whether the session is really over."""
        for cookie in response.cookies.jar:
            if cookie.name in (SESSION_COOKIE, CSRF_COOKIE) and cookie.value:
                with self.lock:
                    self.changed |= self.cookies.get(cookie.name) != cookie.value
                    self.cookies[cookie.name] = cookie.value
                    if cookie.name == SESSION_COOKIE and cookie.expires:
                        self.expires = float(cookie.expires)
        self.http.cookies.clear()

    def _check(self, response: httpx.Response) -> None:
        self._learn(response)
        if response.headers.get("cf-mitigated"):
            # Cloudflare wants a person: this says nothing about the session itself.
            raise SiteError("challenge")
        if response.status_code != 200:
            raise SiteError(
                "read", response.status_code, retry_after(response.headers.get("retry-after"))
            )

    def get(self, path: str, limit: int = MAX_READ) -> httpx.Response:
        if not any(route.fullmatch(path) for route in GET_ROUTES):
            raise SiteError("origin")
        try:
            with self.http.stream("GET", path, headers=self._headers()) as answer:
                self._check(answer)
                body = b""
                for chunk in answer.iter_bytes():
                    body += chunk
                    if len(body) > limit:
                        raise SiteError("size")
        except httpx.TimeoutException as error:
            raise SiteError("timeout") from error
        except (httpx.HTTPError, OSError) as error:
            raise SiteError("network") from error
        kind = answer.headers.get("content-type", "").split(";")[0].strip()
        headers = {
            k: v
            for k, v in answer.headers.items()
            if k.startswith("x-ratelimit-") or k == "content-type"
        }
        return httpx.Response(200, content=body, headers=headers, extensions={"kind": kind})

    def json(self, path: str) -> dict[str, Any]:
        try:
            body = self.get(path).json()
        except ValueError as error:
            raise SiteError("schema") from error
        if not isinstance(body, dict) or body.get("error") or body.get("success") is False:
            raise SiteError("schema")
        return body

    def profile(self) -> dict[str, Any]:
        profile = self.json("/api/user/profile")
        if type(profile.get("id")) not in (int, str) or not str(profile["id"]):
            raise SiteError("schema")
        return profile

    def account(self) -> str:
        return str(self.profile()["id"])

    def token(self) -> str:
        """The token c411 puts in its pages: a write without it is refused."""
        page = self.get("/", MAX_PAGE).text
        for tag in re.findall(r"<meta\b[^>]*>", page):
            if re.search(r"""name=["']?csrf-token["'\s>]""", tag):
                found = re.search(r"""content=(?:"([^"]+)"|'([^']+)')""", tag)
                if found:
                    return html.unescape(found[1] or found[2])
        raise SiteError("token")

    def post(self, path: str, payload: dict[str, Any], token: str) -> httpx.Response:
        """One write, sent once. Any doubt is the caller's to report, never to send again."""
        if not any(route.fullmatch(path) for route in POST_ROUTES):
            raise SiteError("origin")
        response = self.http.post(
            path,
            json=payload,
            headers={**self._headers(), "csrf-token": token, "Origin": ORIGIN},
        )
        self._learn(response)
        return response


# --- the tasks, one per script of the extension ---


def read_ledger(site: Site) -> list[dict[str, Any]]:
    """About three months of Zen entries, newest first: their date and amount only."""
    oldest = time.time() - 92 * 86400
    entries: list[dict[str, Any]] = []
    last = math.inf
    for page in range(1, 21):
        body = site.json(f"/api/tokens/history?page={page}&perPage=25")
        rows = body.get("history")
        if not isinstance(rows, list):
            raise SiteError("schema")
        for row in rows:
            delta = number(row.get("delta")) if isinstance(row, dict) else None
            if delta is None:
                raise SiteError("schema")
            at = moment(row.get("createdAt"))
            if at > last:
                raise SiteError("schema")
            last = at
            entries.append({"createdAt": stamp(at), "delta": delta})
        total = body.get("total")
        if len(rows) < 25 or (type(total) is int and page * 25 >= total) or last < oldest:
            break
    return entries


def moment(value: Any) -> float:
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except ValueError as error:
        raise SiteError("schema") from error


def stamp(at: float) -> str:
    return datetime.fromtimestamp(at, UTC).isoformat().replace("+00:00", "Z")


DETAILS = (
    "actualDownloaded",
    "actualUploaded",
    "creditedDownloaded",
    "creditedUploaded",
    "totalSeedingTimeSec",
    "validatedUploadsCount",
)


def collect_profile(site: Site, account: str, ledger: bool, now: float) -> dict[str, Any]:
    """The account's figures the API key does not give, in the extension's own format."""
    first = site.profile()
    if str(first["id"]) != account:
        raise SiteError("account", 403)
    zen, cls, level = (first.get(k) or {} for k in ("zen", "class", "level"))
    stats = site.json("/api/profile/detailed-stats").get("stats")
    if not isinstance(stats, dict):
        raise SiteError("schema")
    seeds = (site.json("/api/profile/active-seeds?page=1&perPage=2").get("meta") or {}).get("total")
    if integer(seeds) < 0:
        raise SiteError("schema")
    snapshot: dict[str, Any] = {
        "schema": 1,
        "source": ORIGIN,
        "account": {"id": account, "username": text(first.get("username")) or account},
        "profile": {
            "balance": number(zen.get("balance")),
            "classSlug": text(cls.get("effectiveSlug") or cls.get("slug")),
            "level": number(level.get("level")),
        },
        "details": {key: number(stats.get(key)) for key in DETAILS},
        "activeSeeds": {"total": seeds},
    }
    if ledger:
        # Optional: without it earlier days stay empty, the rest is still worth keeping.
        with contextlib.suppress(SiteError):
            snapshot["zenLedger"] = read_ledger(site)
    if site.account() != account:
        raise SiteError("account", 403)
    return {**snapshot, "capturedAt": stamp(now)}


def _failed(command: dict[str, Any], account: str, error: SiteError) -> dict[str, Any]:
    result = {
        "id": command["id"],
        "accountId": account,
        "status": error.status,
        "reason": error.reason,
    }
    if error.status == 429:
        result["retryAfter"] = error.retry_after
    return result


def read_pages(site: Site, account: str, commands: list[dict[str, Any]]) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    try:
        if site.account() != account:
            raise SiteError("account", 403)
    except SiteError as error:
        return [_failed(c, account, error) for c in commands]
    for command in commands:
        try:
            page = site.get(command["path"])
        except SiteError as error:
            results.append(_failed(command, account, error))
            if error.status != 404:
                break
            continue
        done = {"id": command["id"], "accountId": account, "status": 200, "data": page.text}
        results.append(done)
        slow = rate_wait(command["path"], page.headers)
        if slow:
            done["slow"] = slow
            break
    stopped = SiteError("stopped")
    return results + [_failed(c, account, stopped) for c in commands[len(results) :]]


def rate_wait(path: str, headers: httpx.Headers) -> int:
    """Seconds to leave c411 alone when its headers say the window is nearly used."""
    if not path.startswith(("/api/requests", "/api/notifications")):
        return 0
    try:
        if float(headers["x-ratelimit-remaining"]) > 25:
            return 0
    except (KeyError, ValueError):
        return 0
    try:
        reset = float(headers["x-ratelimit-reset"])
    except (KeyError, ValueError):
        return 60
    return min(3600, max(5, math.ceil(reset - time.time()))) if reset > 0 else 60


def descriptors(
    site: Site, account: str, commands: list[dict[str, Any]], concurrency: int
) -> list[dict[str, Any]]:
    """The .torrent files of a batch. The account is checked at each end, not at every file."""

    def rejected(error: SiteError) -> list[dict[str, Any]]:
        reason = "account" if error.reason == "account" else "profile"
        failure = SiteError(reason, error.status, error.retry_after)
        return [_failed(c, account, failure) for c in commands]

    def same() -> None:
        if site.account() != account:
            raise SiteError("account", 403)

    try:
        same()
    except SiteError as error:
        return rejected(error)
    halted = threading.Event()
    stalled = 0
    lock = threading.Lock()

    def one(command: dict[str, Any]) -> dict[str, Any]:
        nonlocal stalled
        if halted.is_set():
            return _failed(command, account, SiteError("stopped"))
        started = time.monotonic()
        try:
            file = site.get(f"/api/torrents/{command['infohash']}/download", MAX_TORRENT)
            kinds = {"application/x-bittorrent", "application/octet-stream"}
            if file.extensions["kind"] not in kinds:
                raise SiteError("type")
            if not file.content:
                raise SiteError("empty")
            with lock:
                stalled = 0
            result = {
                "id": command["id"],
                "accountId": account,
                "status": 200,
                "data": base64.b64encode(file.content).decode(),
            }
        except SiteError as error:
            result = _failed(command, account, error)
            if error.reason == "timeout":
                # One slow torrent is skipped; repeated stalls look like throttling.
                with lock:
                    stalled += 1
                    if stalled >= 3:
                        halted.set()
            elif error.status != 404:
                halted.set()
        return {**result, "ms": int((time.monotonic() - started) * 1000)}

    with ThreadPoolExecutor(max(1, min(concurrency, 16))) as pool:
        results = list(pool.map(one, commands))
    try:
        same()
    except SiteError as error:
        return rejected(error)
    return results


def fill_request(site: Site, account: str, command: dict[str, Any]) -> dict[str, Any]:
    """Propose a published torrent to one c411 request. The Owner confirmed it; sent once."""

    def result(outcome: str, reason: str = "", **extra: Any) -> dict[str, Any]:
        return {
            "id": command["id"],
            "accountId": account,
            "status": 0,
            "outcome": outcome,
            "reason": reason,
            **extra,
        }

    identifier, infohash = command["fill"]["requestId"], command["fill"]["infohash"]
    page = f"/api/requests/{identifier}"
    try:
        if site.account() != account:
            return result("refused", "account")
        read = site.json(page)
        request, proposal = read.get("request"), read.get("proposal") or {}
        if not isinstance(request, dict) or str(request.get("id")) != str(identifier):
            return result("refused", "schema")
        # Only an open request without a proposal can be filled.
        if request.get("status") != "open" or proposal.get("status") in ("pending", "accepted"):
            return result("refused", "closed")
        if request.get("isAuthor") is True:
            return result("refused", "own")
        try:
            torrent = site.json(f"/api/torrents/{infohash}")
        except SiteError as error:
            if error.status == 404:
                return result("refused", "unpublished")
            raise
        if str(torrent.get("infoHash") or torrent.get("infohash") or "").lower() != infohash:
            return result("refused", "unpublished")
        token = site.token()
        # Last account check, just before the write.
        if site.account() != account:
            return result("refused", "account")
    except SiteError as error:
        if error.status == 429:
            return result("deferred", "rate", status=429, retryAfter=error.retry_after)
        reason = "auth" if error.status in (401, 403) else error.reason
        reason = reason if reason in ("auth", "schema", "token", "origin") else "network"
        return result("refused", reason, status=error.status)
    try:
        response = site.post(page + "/fill", {"torrentHash": infohash}, token)
    except (httpx.HTTPError, OSError):
        return result("uncertain", "network")
    status = response.status_code
    if status == 429:
        wait = retry_after(response.headers.get("retry-after"))
        return result("deferred", "rate", status=429, retryAfter=wait)
    if status in (400, 401, 403, 404, 409, 422):
        message = ""
        with contextlib.suppress(ValueError, AttributeError):
            body = response.json()
            error_ = body.get("error")
            nested = error_.get("message") if isinstance(error_, dict) else error_
            message = str(body.get("message") or nested or "")[:200]
        reason = "permission" if status in (401, 403) else "closed"
        return result("refused", reason, status=status, message=message)
    if not response.is_success:
        return result("uncertain", "network", status=status)
    # The receipt is c411's own record: read the request again for the proposal it kept.
    try:
        kept = site.json(page).get("proposal") or {}
        if str(kept.get("torrentHash") or "").lower() != infohash:
            return result("uncertain", "receipt", status=200)
    except (SiteError, AttributeError):
        return result("uncertain", "receipt", status=200)
    try:
        return result("proposed", status=200, deadline=int(moment(kept.get("validationDeadline"))))
    except SiteError:
        return result("proposed", status=200)


KINDS = {"comment": "comment_post", "vote": "trust_vote", "chat": "shout_message"}


def action_rules(site: Site) -> dict[str, dict[str, Any]]:
    """What c411 lets this account do today, for each kind of action."""
    entries = site.json("/api/ic/actions-catalog").get("entries")
    rules: dict[str, dict[str, Any]] = {}
    for kind, name in KINDS.items():
        rule: dict[str, Any] = next(
            (
                e
                for e in entries or []
                if e.get("actionType") == name and e.get("audience") == "all"
            ),
            {},
        )
        if (
            kind == "chat"
            and rule.get("random") is True
            and rule.get("today") is None
            and rule.get("dailyLimit") is None
        ):
            # Random rewards have no daily counter: this action stays off, the others go on.
            rules[kind] = {"today": 0, "limit": 0, "cooldown": 0, "locked": True}
            continue
        rules[kind] = {
            "today": integer(rule.get("today")),
            "limit": min(5, integer(rule.get("dailyLimit"))),
            "cooldown": integer(rule.get("cooldownSec")),
            "locked": bool(rule.get("lock")),
        }
    return rules


def channels_for(site: Site, profile: dict[str, Any]) -> list[dict[str, Any]]:
    data = site.json("/api/messages/channels?space=public").get("data")
    rows = data if isinstance(data, list) else (data or {}).get("public")
    if not isinstance(rows, list):
        raise SiteError("schema")
    cls = profile.get("class") or {}
    slug = str(cls.get("effectiveSlug") or cls.get("slug") or "").replace("-", "_")
    return [
        {
            "id": c.get("id"),
            "name": str(c.get("name"))[:160],
            "kind": "class" if c.get("classSlug") else "general",
        }
        for c in rows
        if c.get("canWrite") is True
        and not c.get("isArchived")
        and (
            str(c["classSlug"]).replace("-", "_") == slug
            if c.get("classSlug")
            else c.get("isDefault") is True
        )
    ]


def chat_awards(site: Site) -> dict[str, Any] | None:
    """Today's experience from messages, by c411's own journal; None when it cannot be told."""
    day = datetime.now(ZoneInfo("Europe/Paris")).strftime("%Y-%m-%d")
    seen: set[int] = set()
    xp, cursor = 0, None
    for _ in range(8):
        path = "/api/ic/recent-actions?limit=50"
        ledger = site.json(path if cursor is None else f"{path}&cursor={cursor}")
        actions = ledger.get("actions")
        if not isinstance(actions, list):
            return None
        earlier = False
        for event in actions:
            when = str(event.get("bucketDay"))
            if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", when):
                return None
            earlier |= when < day
            if when != day or event.get("actionType") != "shout_message":
                continue
            identifier, gained = event.get("id"), event.get("xpGained")
            if type(identifier) is not int or type(gained) is not int or gained < 0:
                return None
            if identifier not in seen:
                seen.add(identifier)
                xp += gained
        following = ledger.get("nextCursor")
        if earlier or following is None:
            return {"day": day, "xp": xp, "count": len(seen)}
        if type(following) is not int or following == cursor:
            return None
        cursor = following
    return None


def observe_community(site: Site, account: str, demand: dict[str, Any]) -> dict[str, Any]:
    """What CommunityActions needs to plan: the rules, the channels and a page of seeds."""
    profile = site.profile()
    if str(profile["id"]) != account:
        raise SiteError("account", 403)
    rules = action_rules(site)
    page, wanted = demand["page"], demand.get("seeds") is not False
    seeds: dict[str, Any] = {"data": []}
    if wanted:
        seeds = site.json(f"/api/profile/active-seeds?page={page}&perPage=25")
    rows = seeds.get("data")
    if not isinstance(rows, list):
        raise SiteError("schema")
    channels = channels_for(site, profile)
    # Optional: the journal must not prevent planning from the rules.
    with contextlib.suppress(SiteError, AttributeError):
        awards = chat_awards(site)
        if awards:
            rules["chat"]["awards"] = awards
    if site.account() != account:
        raise SiteError("account", 403)
    meta = seeds.get("meta") or {}
    if type(meta.get("totalPages")) is int:
        more = page < meta["totalPages"]
    elif type(meta.get("total")) is int:
        more = page * 25 < meta["total"]
    else:
        more = len(rows) >= 25
    return {
        "rules": rules,
        "channels": channels,
        "page": page,
        "has_more": wanted and more,
        "seeds": wanted,
        "scan": demand.get("scan") or "",
        "candidates": [
            {"hash": s.get("infoHash"), "title": str(s.get("name"))[:300]} for s in rows[:50]
        ],
    }


class Refusal(Exception):
    """An action that must not be sent: the receipt says why."""

    def __init__(self, reason: str, outcome: str = "refused", wait: int = 0) -> None:
        super().__init__(reason)
        self.receipt: dict[str, Any] = {"outcome": outcome, "reason": reason}
        if wait:
            self.receipt["retryAfter"] = wait


def _prepare(site: Site, account: str, command: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """The route and body of one action, after every check that could forbid it."""
    profile = site.profile()
    if str(profile["id"]) != account or command["accountId"] != account:
        raise Refusal("account")
    kind, subject, content = command["kind"], str(command["subject"]), command.get("content")
    limit = command.get("limit")
    rule = action_rules(site).get(kind)
    if not rule or type(limit) is not int or not 1 <= limit <= 5:
        raise Refusal("schema")
    if rule["locked"]:
        raise Refusal("permission")
    if rule["today"] >= min(rule["limit"], limit):
        raise Refusal("quota", "deferred", 300)
    if not isinstance(content, str) or len(content) > 500:
        raise Refusal("schema")
    if kind == "chat":
        if len(content.split()) < 5 or not re.fullmatch(_NUMBER, subject):
            raise Refusal("schema")
        channels = channels_for(site, profile)
        if subject not in {str(c["id"]) for c in channels}:
            raise Refusal("channel")
        slow = site.json(f"/api/messages/channels/{subject}/slow-mode-status")
        if slow.get("canSend") is not True:
            left = number(slow.get("remainingMs")) or 60000
            raise Refusal("cooldown", "deferred", max(30, math.ceil(left / 1000)))
        # The owner's recent messages, in every channel they may write to.
        for channel in channels:
            history = site.json(f"/api/messages/channels/{channel['id']}?limit=30")
            rows = history.get("messages") or history.get("data") or []
            if not isinstance(rows, list):
                raise Refusal("schema")
            for message in rows:
                if str((message.get("sender") or {}).get("id")) == account and words(
                    message.get("content")
                ) == words(content):
                    raise Refusal("duplicate")
        return f"/api/messages/channels/{subject}/messages", {"content": content}
    if not re.fullmatch(_HASH, subject):
        raise Refusal("schema")
    torrent = site.json(f"/api/torrents/{subject}")
    trust = torrent.get("trust") or {}
    if kind == "vote":
        vote = command.get("vote")
        if trust.get("userVote"):
            raise Refusal("duplicate")
        if trust.get("canVote") is not True:
            raise Refusal("permission")
        if vote not in ("approve", "disapprove") or (
            vote == "disapprove" and len(content.strip()) < 5
        ):
            raise Refusal("schema")
        payload = {"vote": vote, **({"reason": content} if content else {})}
        return f"/api/torrents/{subject}/trust-vote", payload
    access = torrent.get("commentAccess") or {}
    if (
        len(content.strip()) < 3
        or access.get("canComment") is not True
        or torrent.get("commentsLocked")
        # canVote tells a finished download; a vote already given is as good a proof.
        or (trust.get("canVote") is not True and not trust.get("userVote"))
    ):
        raise Refusal("permission")

    def own(rows: list[dict[str, Any]]) -> bool:
        return any(
            str((c.get("author") or {}).get("id")) == account or own(c.get("replies") or [])
            for c in rows
        )

    for page in range(1, 21):
        comments = site.json(f"/api/torrents/{subject}/comments?page={page}&limit=20&sort=recent")
        pages = (comments.get("meta") or {}).get("totalPages")
        if not isinstance(comments.get("data"), list) or type(pages) is not int:
            raise Refusal("schema")
        if own(comments["data"]):
            raise Refusal("duplicate")
        if page >= pages:
            return f"/api/torrents/{subject}/comments", {"content": content}
    raise Refusal("unavailable")


def act(site: Site, account: str, command: dict[str, Any], clock: Callable[[], float]) -> dict:
    """Send one comment, vote or message the owner queued; the receipt of what happened."""
    try:
        path, payload = _prepare(site, account, command)
        token = site.token()
        # Last account check, just before the write.
        if site.account() != account:
            raise Refusal("account")
        if command["expires"] < clock():
            raise Refusal("expired")
    except Refusal as refusal:
        return refusal.receipt
    except SiteError as error:
        if error.status == 429:
            return {"outcome": "deferred", "reason": "rate", "retryAfter": error.retry_after}
        reason = "auth" if error.status in (401, 403) else error.reason
        reason = reason if reason in ("auth", "schema", "token") else "network"
        return {"outcome": "refused", "reason": reason}
    except (AttributeError, KeyError, TypeError):
        return {"outcome": "refused", "reason": "schema"}
    try:
        response = site.post(path, payload, token)
    except (httpx.HTTPError, OSError):
        return {"outcome": "uncertain", "reason": "network"}
    status = response.status_code
    if status == 429:
        wait = retry_after(response.headers.get("retry-after"))
        return {"outcome": "deferred", "reason": "rate", "retryAfter": wait}
    if status in (400, 401, 403, 404, 409, 422):
        return {"outcome": "refused", "reason": "auth" if status in (401, 403) else "permission"}
    if not response.is_success:
        return {"outcome": "uncertain", "reason": "network"}
    remote: Any = None
    with contextlib.suppress(ValueError, AttributeError):
        body = response.json()
        if body.get("success") is not False and not body.get("error"):
            if command["kind"] == "comment":
                remote = (body.get("comment") or {}).get("id")
            elif command["kind"] == "chat":
                remote = body.get("messageId")
            else:
                trust = body.get("trust") or {}
                if number(trust.get("score")) is not None and isinstance(trust.get("status"), str):
                    remote = command["subject"]
    if type(remote) not in (int, str) or remote == "":
        return {"outcome": "uncertain", "reason": "receipt"}
    return {"outcome": "posted", "remoteId": str(remote)}


# --- the session itself ---


class C411Session:
    """The stored session and the worker that uses it in place of the extension.

    `secrets` has get(name) and update({name: value}). What is not secret (whose session it is,
    when it ends) is kept with the profile, so changing the c411 account forgets it."""

    def __init__(
        self,
        workspace: ProfileWorkspace,
        secrets: Any,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.workspace, self.secrets, self.transport = workspace, secrets, transport
        self.lock = threading.RLock()
        self.wake = threading.Event()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._cookies: dict[str, str] | None = None
        self._due = {"snapshot": 0.0, "community": 0.0, "ledger": 0.0}
        self.on_ending: Callable[[float], None] | None = None  # the reminder, a day before
        self._login_name: str | None = None

    @property
    def _kept(self) -> dict[str, Any]:
        kept = self.workspace.data.get("session")
        return kept if isinstance(kept, dict) else {}

    def _load(self) -> dict[str, str]:
        with self.lock:
            if self._cookies is None:
                self._cookies = {
                    SESSION_COOKIE: self.secrets.get(SESSION_SECRET),
                    CSRF_COOKIE: self.secrets.get(CSRF_SECRET),
                }
            return dict(self._cookies)

    @property
    def active(self) -> bool:
        """Signed in, with the account the API key belongs to, and not over."""
        with self.workspace.lock:
            kept = self._kept
            account = (self.workspace.data.get("api") or {}).get("account_id")
            if (
                not kept
                or kept.get("ended")
                or kept.get("account") != account
                or self.workspace.clock() >= kept.get("ends", 0)
            ):
                return False
        return bool(self._load()[SESSION_COOKIE])

    def state(self) -> dict[str, Any]:
        """What Settings shows: never a cookie."""
        with self.workspace.lock:
            kept = dict(self._kept)
            warn = self.workspace.data.get("session_warn") is not False
        state = "on" if self.active else "ended" if kept else "off"
        waiting = 0
        if state == "ended":
            with contextlib.suppress(ValueError):
                waiting = self.workspace.community.waiting(self.workspace.community_account())
        with self.lock:
            if self._login_name is None:
                self._login_name = self.secrets.get(NAME_SECRET)
        return {
            "state": state,
            "username": kept.get("username"),
            "ends": kept.get("ends"),
            "warn": warn,
            "saved": self._login_name,
            "waiting": waiting,
        }

    def set_warn(self, enabled: bool) -> None:
        with self.workspace.lock:
            self.workspace.data["session_warn"] = enabled
            self.workspace._save()

    def saved_login(self) -> bytes:
        """The login the owner let the sign-in window's browser save, in that browser's own file."""
        kept = self.secrets.get(LOGIN_SECRET)
        try:
            return zlib.decompress(base64.b64decode(kept)) if kept else b""
        except (ValueError, zlib.error):
            return b""

    def keep_login(self, name: str, file: bytes) -> None:
        packed = base64.b64encode(zlib.compress(file)).decode()
        if len(packed) > LOGIN_LIMIT:
            raise ValueError("The saved login is too large.")
        with self.lock:
            self.secrets.update({NAME_SECRET: name[:320], LOGIN_SECRET: packed})
            self._login_name = name[:320]

    def forget_login(self) -> None:
        with self.lock:
            if self.secrets.get(NAME_SECRET) or self.secrets.get(LOGIN_SECRET):
                self.secrets.update({NAME_SECRET: "", LOGIN_SECRET: ""})
            self._login_name = ""

    def _remind(self) -> None:
        """Once per session, the day before c411 ends it."""
        with self.workspace.lock:
            kept = self._kept
            if (
                kept.get("warned")
                or self.workspace.data.get("session_warn") is False
                or kept.get("ends", 0) - self.workspace.clock() > WARN_BEFORE
            ):
                return
            self.workspace.data["session"] = {**kept, "warned": True}
            self.workspace._save()
        if self.on_ending is not None:
            self.on_ending(kept["ends"])

    def sign_in(self, session: str, csrf: str = "", expires: float | None = None) -> dict[str, Any]:
        """Keep the cookies c411's page left, once c411 has said whose they are."""
        if not re.fullmatch(r"[\x21\x23-\x2b\x2d-\x3a\x3c-\x5b\x5d-\x7e]{8,4096}", session) or (
            csrf and not re.fullmatch(r"[\x21\x23-\x2b\x2d-\x3a\x3c-\x5b\x5d-\x7e]{1,4096}", csrf)
        ):
            raise ValueError("c411 did not open a session.")
        with Site({SESSION_COOKIE: session, CSRF_COOKIE: csrf}, self.transport) as site:
            try:
                profile = site.profile()
            except SiteError as error:
                if error.status in (401, 403):  # the 2FA code is not entered yet, for one
                    raise NotSignedIn("The sign-in on c411 is not complete yet.") from error
                raise NotConfirmed("c411 did not confirm the session. Sign in again.") from error
            cookies = dict(site.cookies)
        now = self.workspace.clock()
        with self.workspace.lock:
            account = self.workspace.community_account()
            if str(profile["id"]) != account:
                raise ValueError("Different c411 account. Use the account of the API key.")
            with self.lock:
                self.secrets.update(
                    {
                        SESSION_SECRET: cookies[SESSION_COOKIE],
                        CSRF_SECRET: cookies.get(CSRF_COOKIE, ""),
                    }
                )
                self._cookies = cookies
                self._due = dict.fromkeys(self._due, 0.0)
            limit = now + LIFETIME
            self.workspace.data["session"] = {
                "account": account,
                "username": text(profile.get("username")) or account,
                "since": now,
                "ends": min(expires, limit) if expires and expires > now else limit,
            }
            self.workspace.downloads.blocked = False
            self.workspace._save()
        self.wake.set()
        return self.state()

    def sign_out(self) -> None:
        """Forget the session here. Queued actions stay and wait for the next one."""
        with self.workspace.lock:
            self.workspace.data.pop("session", None)
            self.workspace._save()
        self._forget()

    def _forget(self) -> None:
        with self.lock:
            self.secrets.update({SESSION_SECRET: "", CSRF_SECRET: ""})
            self._cookies = {SESSION_COOKIE: "", CSRF_COOKIE: ""}

    def _ended(self, used: str) -> None:
        """c411 refused the session: it is over, and never reopened by itself."""
        with self.workspace.lock:
            if self._load()[SESSION_COOKIE] != used:
                return  # an answer to a session replaced since
            if self._kept:
                self.workspace.data["session"] = {**self._kept, "ended": True}
                self.workspace._save()
        self._forget()

    @contextlib.contextmanager
    def _site(self) -> Any:
        """One batch as the owner; a cookie c411 replaced meanwhile is kept."""
        cookies = self._load()
        with Site(cookies, self.transport) as site:
            yield site
        if not site.changed:
            return
        with self.workspace.lock, self.lock:
            if self._load() != cookies or not self._kept:
                return  # signed out or in again meanwhile
            self.secrets.update(
                {
                    SESSION_SECRET: site.cookies[SESSION_COOKIE],
                    CSRF_SECRET: site.cookies[CSRF_COOKIE],
                }
            )
            self._cookies = dict(site.cookies)
            if site.expires and site.cookies[SESSION_COOKIE] != cookies[SESSION_COOKIE]:
                self.workspace.data["session"] = {**self._kept, "ends": site.expires}
                self.workspace._save()

    # --- the worker ---

    def start(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, daemon=True, name="c411-session")
            self._thread.start()

    def close(self) -> None:
        self._stop.set()
        self.wake.set()
        if self._thread is not None:
            self._thread.join(timeout=5)
            self._thread = None

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                worked = self.step()
            except Exception:  # noqa: BLE001 - the next turn tries again
                # The type alone: an exception's text could carry an address or an answer.
                logger.warning("c411 session step failed.", exc_info=False)
                worked = None
            pause = 0.05 if worked else 5.0 if worked is None else 0.5
            self.wake.wait(pause)
            self.wake.clear()

    def step(self) -> bool | None:
        """One turn: queued work first, then what is due. None when there is no session."""
        if not self.active:
            return None
        self._remind()
        account = self._kept.get("account", "")
        used = self._load()[SESSION_COOKIE]
        deliver = self.workspace.deliver
        reply = deliver("/api/companion/commands", {"limit": 25})
        commands = reply["commands"]
        try:
            if commands:
                with self._site() as site:
                    self._commands(site, account, commands, reply["concurrency"])
                return True
            now = self.workspace.clock()
            if now >= self._due["community"]:
                self._due["community"] = now + COMMUNITY_EVERY
                with self._site() as site:
                    self._community(site, account)
            if now >= self._due["snapshot"]:
                self._due["snapshot"] = now + SNAPSHOT_EVERY
                with self._site() as site:
                    ledger = now >= self._due["ledger"]
                    snapshot = collect_profile(site, account, ledger, self.workspace.clock())
                deliver("/api/companion/snapshot", snapshot)
                if "zenLedger" in snapshot:
                    self._due["ledger"] = now + LEDGER_EVERY
        except SiteError as error:
            self._due["community"] = max(self._due["community"], self.workspace.clock() + 60)
            if error.status == 401:
                self._ended(used)
            elif error.status == 429:
                until = self.workspace.clock() + error.retry_after
                for name in ("snapshot", "community"):
                    self._due[name] = max(self._due[name], until)
        return False

    def _commands(
        self, site: Site, account: str, commands: list[dict[str, Any]], concurrency: int
    ) -> None:
        fills = [c for c in commands if "fill" in c]
        reads = [c for c in commands if "path" in c]
        files = [c for c in commands if "infohash" in c]
        results = [fill_request(site, account, c) for c in fills]
        if reads:
            results += read_pages(site, account, reads)
        if files:
            results += descriptors(site, account, files, concurrency)
        for result in results:
            try:
                self.workspace.deliver("/api/companion/result", result)
            except ValueError:
                pass  # the job expired meanwhile; the others still count
        if any(r["status"] == 401 for r in results):
            raise SiteError("auth", 401)

    def _community(self, site: Site, account: str) -> None:
        deliver = self.workspace.deliver
        who = {"accountId": account}
        demand = deliver("/api/companion/actions-demand", who)
        if not demand["collect"] or self.workspace.clock() < demand["retry_at"]:
            return
        try:
            seen = observe_community(site, account, demand)
        except (AttributeError, KeyError, TypeError) as error:
            raise SiteError("schema") from error
        deliver("/api/companion/actions-observe", {**who, "snapshot": seen})
        command = deliver("/api/companion/actions-claim", who)["command"]
        if not command:
            return
        # Claiming marked it as sending: if the app stops here, CommunityActions reports it as
        # uncertain by itself and never sends it again.
        receipt = act(site, account, command, self.workspace.clock)
        deliver(
            "/api/companion/actions-receipt",
            {**who, "id": command["id"], "attempt": command["attempt"], **receipt},
        )
        if receipt.get("reason") == "auth":
            site.account()  # tells an ended session (401) from one refused action
