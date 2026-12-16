"""The Activité page's figures (owner: everything; a Member: their own line)."""

from __future__ import annotations

import logging
import shutil
import time
from collections.abc import Callable
from datetime import date
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request

from torrentlinker import activity
from torrentlinker.accounts import OWNER
from torrentlinker.web.media_remote import live_players
from torrentlinker.web.permissions import Audience, needs

log = logging.getLogger(__name__)
NOW_HELD = 4.0  # seconds a reading of the torrent clients stands for the next one
BLOCKED = {"stalledDL", "error", "missingFiles", "stalledDownload"}
DOWNLOAD_JOBS = {"send-queue", "search-send-queue", "enqueue"}


def activity_routes(
    app: FastAPI,
    setup: Any,
    media: Any,
    accounts: Any,
    requests: Any,
    cleanup: Any,
    jobs: Any,
    torrent_clients: Callable[[], list[tuple[str, Callable[[], list[Any]]]]],
    directory: Path,
    clock: Callable[[], float] = time.time,
) -> Callable[[], None]:
    """Mount the routes; returns what records today's counters, for the hourly loop."""
    records = activity.DailyRecords(directory / "activity.sqlite")
    held: dict[str, Any] = {"at": 0.0, "clients": []}

    def disk() -> tuple[int, int] | None:
        """Free and total bytes where downloads go (else where the library lives)."""
        try:
            folder = setup.settings.download_folders.default or str(next(iter(setup.roots)))
            usage = shutil.disk_usage(folder)
        except (OSError, StopIteration):
            return None
        return usage.free, usage.total

    def watched_today() -> int:
        with media.reading() as db:
            return db.execute(
                "SELECT count(*) FROM media_progress WHERE watched=1 AND updated>=?",
                (activity.day_start(activity.day_of(clock())),),
            ).fetchone()[0]

    def sample() -> None:
        """Record what only exists as it stands now: the day's watched titles, the free space."""
        today = activity.day_of(clock())
        try:
            records.record(today, "watched", watched_today())
            if found := disk():
                records.record(today, "disk_free", found[0])
        except Exception:  # noqa: BLE001 - a counter missed this hour is caught the next
            log.warning("Activité's daily counters could not be recorded.", exc_info=True)

    def clients() -> list[dict[str, Any]]:
        if clock() - held["at"] < NOW_HELD:
            return held["clients"]
        rows = []
        for name, fetch in torrent_clients():
            try:
                torrents = fetch()
            except Exception:  # noqa: BLE001 - a client that does not answer is a line, not a failure
                rows.append({"name": name, "reachable": False})
                continue
            rows.append(
                {
                    "name": name,
                    "reachable": True,
                    "download": sum(t.download_rate for t in torrents),
                    "upload": sum(t.upload_rate for t in torrents),
                    "active": sum(1 for t in torrents if t.download_rate or t.upload_rate),
                    "blocked": sum(1 for t in torrents if t.progress < 1 and t.state in BLOCKED),
                }
            )
        held.update(at=clock(), clients=rows)
        return rows

    def window_ts(days: list[str]) -> tuple[float, float]:
        return activity.day_start(days[0]), activity.day_start(days[-1]) + 86400

    def per_day(days: list[str], stamps: list[float]) -> list[float]:
        counts = dict.fromkeys(days, 0.0)
        for stamp in stamps:
            if (day := activity.day_of(stamp)) in counts:
                counts[day] += 1
        return [counts[d] for d in days]

    def trend(values: list[float | None], since: str | None) -> dict[str, Any]:
        """A sparkline when two days are known, else when collecting began."""
        known = [v for v in values if v is not None]
        if len(known) >= 2:
            return {"spark": [v or 0.0 for v in forward_known(values)]}
        return {"since": since or activity.day_of(clock())}

    def forward_known(values: list[float | None]) -> list[float]:
        return [v if v is not None else 0.0 for v in activity.forward_fill(values)]

    def profile_cards(cur: list[str], prev: list[str], span: int) -> list[dict[str, Any]]:
        workspace = setup.profile_workspace()
        by_day = {d.day: d.values for d in workspace.history_days()}
        every = prev + cur
        before = [d for d in by_day if d < every[0]]
        first = min(by_day) if by_day else None

        def levels(name: str) -> list[float | None]:
            seed = by_day[max(before)].get(name) if before else None
            return activity.forward_fill([by_day.get(d, {}).get(name) for d in every], seed)

        up, down, seeds = (
            levels("uploaded_actual"),
            levels("downloaded_actual"),
            levels("active_seeds"),
        )
        ratio = [u / d if u is not None and d else None for u, d in zip(up, down, strict=True)]
        buffer = [
            u - d if u is not None and d is not None else None
            for u, d in zip(up, down, strict=True)
        ]
        gains = activity.increments(up)
        now, cards = every[-1], []
        shared, earlier = sum(gains[span:]), sum(gains[:span])
        cards.append(
            activity.indicator(
                "uploaded",
                shared if up[-1] is not None else None,
                "bytes",
                delta=activity.percent_change(shared, earlier) if earlier else None,
                delta_kind="percent",
                spark=gains[span:] if known_two(up[span:]) else None,
                since=None if known_two(up[span:]) else (first or now),
            )
        )
        for key, series, kind, good in (
            ("ratio", ratio, "ratio", 1),
            ("buffer", buffer, "bytes", 1),
            ("seeding", seeds, "number", 1),
        ):
            level = series[-1]
            cards.append(
                activity.indicator(
                    key,
                    level,
                    kind,
                    delta=activity.change(level, series[span - 1]),
                    compare="period",
                    good=good,
                    **(
                        {"spark": [v or 0.0 for v in series[span:]]}
                        if known_two(series[span:])
                        else {"since": first or now}
                    ),
                )
            )
        return cards

    def known_two(values: list[float | None]) -> bool:
        return activity.known_levels(values) >= 2

    def request_cards(cur: list[str], prev: list[str]) -> list[dict[str, Any]]:
        def moves(state: str, days: list[str]) -> list[tuple[float, float]]:
            start, end = window_ts(days)
            with requests.lock:
                return [
                    (r["at"], r["created"])
                    for r in requests.db.execute(
                        "SELECT e.at, r.created FROM request_events e JOIN requests r "
                        "ON r.id=e.request WHERE e.state=? AND e.at>=? AND e.at<?",
                        (state, start, end),
                    )
                ]

        fulfilled, earlier = moves("available", cur), moves("available", prev)
        waits = [at - created for at, created in fulfilled if at >= created]
        failed_moves, failed_earlier = moves("send_failed", cur), moves("send_failed", prev)
        start, end = window_ts(cur)
        pstart, pend = window_ts(prev)
        failed_jobs = [
            j["created"]
            for j in jobs.list()
            if j["kind"] in DOWNLOAD_JOBS and j["status"] in {"failed", "partial"}
        ]
        failed_now = [at for at, _ in failed_moves] + [t for t in failed_jobs if start <= t < end]
        failed_before = len(failed_earlier) + sum(1 for t in failed_jobs if pstart <= t < pend)
        return [
            activity.indicator(
                "fulfilled",
                len(fulfilled),
                "number",
                delta=len(fulfilled) - len(earlier),
                facts={"median_wait": activity.median(waits)},
                spark=per_day(cur, [at for at, _ in fulfilled]),
            ),
            activity.indicator(
                "failed",
                len(failed_now),
                "number",
                delta=len(failed_now) - failed_before,
                good=-1,
                spark=per_day(cur, failed_now),
            ),
        ]

    def after(values: list[float], days: list[str], first: str | None) -> list[float | None]:
        """The values from the first day anything was recorded; earlier days are unknown."""
        return [v if first and d >= first else None for v, d in zip(values, days, strict=True)]

    def media_cards(cur: list[str], prev: list[str], span: int) -> list[dict[str, Any]]:
        both = prev + cur
        added = media.added_series(both)
        total = [f + e for f, e in zip(added["films"], added["episodes"], strict=True)]
        watched = records.series("watched", both)
        peaks = media.peak_series(both)
        seconds, converted = (
            media.usage_series(cur, "seconds"),
            media.usage_series(cur, "converted"),
        )
        collected = media.first_usage_day()
        top = media.top_titles(cur)
        share = sum(converted) / sum(seconds) * 100 if sum(seconds) else None
        shares = [c / s * 100 if s else 0.0 for c, s in zip(converted, seconds, strict=True)]
        watched_now = [v for v in watched[span:] if v is not None]
        watched_before = [v for v in watched[:span] if v is not None]
        return [
            activity.indicator(
                "library",
                sum(total[span:]),
                "number",
                delta=sum(total[span:]) - sum(total[:span]),
                facts={
                    "films": sum(added["films"][span:]),
                    "episodes": sum(added["episodes"][span:]),
                },
                spark=total[span:],
            ),
            activity.indicator(
                "watched",
                sum(watched_now) if watched_now else None,
                "number",
                delta=sum(watched_now) - sum(watched_before) if watched_before else None,
                **trend(watched[span:], records.first_day("watched")),
            ),
            activity.indicator(
                "peak",
                max(peaks[span:]),
                "number",
                delta=max(peaks[span:]) - max(peaks[:span]),
                **trend(after([float(p) for p in peaks[span:]], cur, collected), collected),
            ),
            activity.indicator(
                "transcode",
                share,
                "percent",
                good=-1,
                **trend(after(shares, cur, collected), collected),
            ),
            activity.indicator(
                "top",
                None,
                "text",
                items=top,
                since=None if top else collected or activity.day_of(clock()),
            ),
        ]

    def space_cards(cur: list[str], span: int) -> list[dict[str, Any]]:
        today = activity.day_of(clock())
        free = records.series("disk_free", cur)
        found = disk()
        start, end = window_ts(cur)
        freed = [
            c for c in cleanup.candidates(("trashed",)) if c["acted"] and start <= c["acted"] < end
        ]
        sums = dict.fromkeys(cur, 0.0)
        for c in freed:
            sums[activity.day_of(c["acted"])] += c["size"]
        cards = [
            activity.indicator(
                "disk",
                found[0] if found else None,
                "bytes",
                facts={
                    "days_left": activity.days_until_full(free, cur, found[0] if found else None),
                    "total": found[1] if found else None,
                },
                **trend(free, records.first_day("disk_free") or today),
            ),
            activity.indicator(
                "freed", sum(c["size"] for c in freed), "bytes", spark=list(sums.values())
            ),
        ]
        return cards

    def site_cards(cur: list[str], prev: list[str]) -> list[dict[str, Any]]:
        from torrentlinker.catalogue_sync import REFRESH_FEED, REFRESH_INTERVAL

        cards = []
        workspace = setup.profile_workspace()
        try:
            quotas = workspace.state().get("community_contribution") or {}
            comments = quotas.get("comment") or {}
            used = comments.get("site_used")
            used = comments.get("local_used") if used is None else used
            posted = workspace.community.posted_since(
                workspace.community_account(), activity.day_start(prev[0])
            )
            both = prev + cur
            cards.append(
                activity.indicator(
                    "community",
                    used,
                    "number",
                    facts={
                        "limit": comments.get("limit"),
                        "votes": (quotas.get("vote") or {}).get("local_used"),
                    },
                    spark=per_day(both, [s for _, s in posted])[len(prev) :],
                )
            )
        except (ValueError, KeyError, OSError):
            cards.append(activity.indicator("community", None, "number"))
        updated = setup.store.feed_state(REFRESH_FEED).updated_at
        age = clock() - updated if updated else None
        cards.append(
            activity.indicator(
                "catalogue",
                age,
                "age",
                good=-1,
                facts={"stale": bool(age is None or age > REFRESH_INTERVAL * 1.5)},
            )
        )
        return cards

    def members_rows(cur: list[str], only: str | None) -> list[dict[str, Any]]:
        start, end = window_ts(cur)
        used = media.usage_by_account(cur)
        with requests.lock:
            asked = dict(
                requests.db.execute(
                    "SELECT account, count(*) FROM requests WHERE created>=? AND created<? "
                    "GROUP BY account",
                    (start, end),
                ).fetchall()
            )
        people = [{"id": OWNER, "name": "", "owner": True}]
        people += [
            {"id": m["id"], "name": m["name"], "owner": False}
            for m in accounts.members()
            if not m["disabled"] and not m["invited"]
        ]
        rows = [
            {
                **person,
                "seconds": used.get(person["id"], {}).get("seconds", 0.0),
                "requests": asked.get(person["id"], 0),
                "bytes": used.get(person["id"], {}).get("bytes", 0.0),
            }
            for person in people
            if only is None or person["id"] == only
        ]
        return rows

    def health() -> list[dict[str, Any]]:
        from torrentlinker.companion import bundled_version

        lines = []
        try:
            wait = setup.indexer().next_request_in()
            lines.append(
                {"key": "indexer", "level": "amber" if wait > 0 else "green", "seconds": wait}
            )
        except ValueError:
            pass  # no key: the setup pages say so
        workspace = setup.profile_workspace()
        state = workspace.state()
        downloads = state.get("downloads") or {}
        if downloads.get("blocked"):
            lines.append(
                {"key": "session", "level": "red", "seconds": downloads.get("retry_after") or 0}
            )
        elif state.get("error") or state.get("api_stale"):
            lines.append({"key": "session", "level": "amber", "error": bool(state.get("error"))})
        elif state.get("api"):
            lines.append(
                {"key": "session", "level": "green", "updated": state.get("api_updated_at")}
            )
        if state.get("paired"):
            seen = (state.get("companion_seen") or {}).get("version") or ""
            lines.append(
                {
                    "key": "companion",
                    "level": "amber" if state.get("stale") or not seen else "green",
                    "version": seen,
                    "current": bool(seen) and seen == bundled_version(),
                }
            )
        return lines

    @app.get("/api/activity")
    @needs(Audience.ACCOUNT_HOLDER)
    def figures(request: Request, days: int = 7) -> dict[str, Any]:
        if days not in activity.PERIODS:
            raise HTTPException(400, "Choose 7 or 30 days.")
        actor = request.state.actor
        cur, prev = activity.window(date.fromtimestamp(clock()), days)
        if not actor.owner:
            return {"days": days, "members": members_rows(cur, actor.account)}
        sample()

        def guarded(make: Callable[[], list[dict[str, Any]]]) -> list[dict[str, Any]]:
            try:
                return make()
            except Exception:  # noqa: BLE001 - one unreadable source must not blank the page
                log.warning("An Activité figure could not be read.", exc_info=True)
                return []

        cards = [
            *guarded(lambda: profile_cards(cur, prev, days)),
            *guarded(lambda: media_cards(cur, prev, days)),
            *guarded(lambda: request_cards(cur, prev)),
            *guarded(lambda: space_cards(cur, days)),
            *guarded(lambda: site_cards(cur, prev)),
        ]
        return {
            "days": days,
            "indicators": cards,
            "members": members_rows(cur, None),
            "health": guarded(health),
        }

    @app.get("/api/activity/now")
    def now() -> dict[str, Any]:
        return {"players": live_players(app, media), "clients": clients()}

    return sample
