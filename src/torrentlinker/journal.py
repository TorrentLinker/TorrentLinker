"""The Journal: what the app logged, its slow pages and jobs, reports, and the report builder.

One service for the web server and the desktop app (ADR-0038). It reads the daily log files
(journal_logs), keeps the "Journal détaillé · 1 h" switch, and builds the cleaned report that
the owner reviews before anything leaves the app.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import threading
import time
from collections import Counter
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from urllib.parse import parse_qs, quote, urlsplit

from torrentlinker import journal_clean, journal_logs
from torrentlinker.slow_watch import PREFIX

VERBOSE_SECONDS = 3600
WINDOW = 30 * 60  # seconds of log either side of the time the owner names
MAX_REPORT_LINES = 300
MAX_ENTRIES = 300
ISSUES = "https://github.com/TorrentLinker/TorrentLinker/issues/new"
SLOW = re.compile(r"^([A-Z]+) (\S+) answered in ([\d.]+) s(?: \[(\w+)\])?$")
KINDS = ("error", "slow", "job", "report")
HEADER_KEYS = ("runtime", "preferences", "clients", "library_folders", "state", "recent_jobs")


def _pretty_snapshot(message: str, french: bool = False) -> list[str]:
    """A snapshot line as readable text: one line per thread."""
    try:
        body = json.loads(message[len(PREFIX) :])
    except ValueError:
        return [message]
    asked = ", ".join(f"{r['method']} {r['route']} ({r['after']} s)" for r in body["requests"])
    lines = [("Instantané de page lente : " if french else "Slow page snapshot: ") + asked]
    for thread in body["threads"]:
        wait = (
            (" [attend un verrou]" if french else " [waiting for a lock]")
            if thread.get("waiting")
            else ""
        )
        lines.append(f"  {thread['thread']}: {' > '.join(thread['frames'])}{wait}")
    return lines


class Journal:
    def __init__(
        self,
        directory: Path,
        *,
        logs: Path | None = None,
        diagnostics: Callable[[], dict] | None = None,
        jobs: Callable[[], list[dict]] | None = None,
        titles: Callable[[], list[str]] | None = None,
        secrets: Callable[[], list[str]] | None = None,
        reports=None,
        clock: Callable[[], float] = time.time,
    ):
        self.directory = Path(directory)
        self.logs = logs or self.directory / "logs"
        self.state_path = self.directory / "journal.json"
        self.diagnostics = diagnostics or (lambda: {})
        self.jobs = jobs or (lambda: [])
        self.titles = titles or (lambda: [])
        self.secrets = secrets or (lambda: [])
        self.reports = reports
        self.clock = clock
        self.lock = threading.RLock()
        self.timer: threading.Timer | None = None
        self.resume()

    # -- state, kept server side: the switch and the moment of the last clearing ------------
    def _state(self) -> dict:
        try:
            value = json.loads(self.state_path.read_text(encoding="utf-8"))
            return value if isinstance(value, dict) else {}
        except (OSError, ValueError):
            return {}

    def _save(self, **changes) -> None:
        with self.lock:
            state = {**self._state(), **changes}
            self.directory.mkdir(parents=True, exist_ok=True)
            temporary = self.state_path.with_suffix(".tmp")
            temporary.write_text(json.dumps(state), encoding="utf-8")
            os.replace(temporary, self.state_path)

    def verbose_until(self) -> float:
        until = float(self._state().get("verbose_until") or 0)
        if until and until <= self.clock():
            self._expire()
            return 0.0
        return until

    def _level(self, detailed: bool) -> None:
        logging.getLogger("torrentlinker").setLevel(logging.DEBUG if detailed else logging.NOTSET)

    def set_verbose(self, on: bool) -> float:
        with self.lock:
            if self.timer is not None:
                self.timer.cancel()
                self.timer = None
            if not on:
                self._save(verbose_until=0)
                self._level(False)
                return 0.0
            until = self.clock() + VERBOSE_SECONDS
            self._save(verbose_until=until)
            self._arm(until)
            return until

    def _arm(self, until: float) -> None:
        self._level(True)
        self.timer = threading.Timer(max(0.0, until - self.clock()), self._expire)
        self.timer.daemon = True
        self.timer.start()

    def _expire(self) -> None:
        with self.lock:
            if float(self._state().get("verbose_until") or 0) > self.clock():
                return
            self._save(verbose_until=0)
            self._level(False)

    def resume(self) -> None:
        """After a restart the switch keeps what is left of its hour."""
        until = float(self._state().get("verbose_until") or 0)
        if until > self.clock():
            self._arm(until)
        else:
            self._level(False)

    def close(self) -> None:
        with self.lock:
            if self.timer is not None:
                self.timer.cancel()
                self.timer = None

    # -- the list ---------------------------------------------------------------------------
    def _entries(self, language: str = "fr") -> list[dict]:
        records = journal_logs.read_records(self.logs)
        cleared = float(self._state().get("cleared_at") or 0)
        snapshots: dict[str, list[dict]] = {}
        for record in records:
            if record.message.startswith(PREFIX):
                try:
                    body = json.loads(record.message[len(PREFIX) :])
                except ValueError:
                    continue
                for request in body.get("requests", []):
                    snapshots[request["id"]] = body.get("threads", [])
        entries: list[dict] = []
        errors: dict[tuple[str, str], dict] = {}
        for record in records:
            if record.at < cleared or record.message.startswith(PREFIX):
                continue
            first = record.message.split("\n", 1)[0]
            slow = SLOW.match(first)
            if slow and record.level == "WARNING":
                method, route, seconds, identifier = slow.groups()
                entries.append(
                    {
                        "id": f"slow:{record.at:.0f}:{identifier or route}",
                        "kind": "slow",
                        "at": record.at,
                        "method": method,
                        "route": route,
                        "seconds": float(seconds),
                        "threads": snapshots.get(identifier or "", []),
                        "snapshot": bool(identifier and identifier in snapshots),
                    }
                )
            elif record.level in ("WARNING", "ERROR", "CRITICAL"):
                key = (record.logger, first[:300])
                found = errors.get(key)
                if found is None:
                    found = errors[key] = {
                        "id": "error:" + hashlib.md5("\0".join(key).encode()).hexdigest()[:10],
                        "kind": "error",
                        "at": record.at,
                        "level": record.level,
                        "text": journal_clean.flat(
                            journal_clean.clean(first[:300], language=language)
                        ),
                        "count": 0,
                        "where": [],
                    }
                    entries.append(found)
                found["count"] += 1
                found["at"] = record.at
                short = record.logger.removeprefix("torrentlinker.")
                if short not in found["where"]:
                    found["where"].append(short)
        for row in self.jobs():
            if float(row["created"]) < cleared:
                continue
            error = journal_clean.flat(
                journal_clean.clean(str(row.get("error") or "")[:300], language=language)
            )
            entries.append(
                {
                    "id": f"job:{row['id']}",
                    "kind": "job",
                    "at": float(row["created"]),
                    "job": str(row["kind"]).replace("-", " "),
                    "raw": row["kind"],
                    "status": row["status"],
                    "detail": error,
                }
            )
        if self.reports is not None:
            for report in self.reports.listing():
                entries.append(
                    {
                        **report,
                        "id": f"report:{report['id']}",
                        "kind": "report",
                        "report": report["id"],
                    }
                )
        entries.sort(key=lambda e: e["at"], reverse=True)
        return entries

    @staticmethod
    def _text(entry: dict) -> str:
        parts = [
            entry.get("text"),
            entry.get("route"),
            entry.get("job"),
            entry.get("raw"),
            entry.get("what"),
            entry.get("expected"),
            entry.get("from"),
            entry.get("status"),
        ]
        return " ".join(str(p) for p in parts if p).lower()

    def listing(self, kind: str = "", q: str = "", language: str = "fr") -> dict:
        entries = self._entries("en" if language == "en" else "fr")
        needle = q.strip().lower()
        if needle:
            entries = [e for e in entries if needle in self._text(e)]
        counts = Counter(e["kind"] for e in entries)
        shown = [e for e in entries if not kind or e["kind"] == kind][:MAX_ENTRIES]
        return {
            "now": self.clock(),
            "entries": shown,
            "counts": {"all": len(entries), **{k: counts.get(k, 0) for k in KINDS}},
            "retention": {
                "days": journal_logs.DAYS,
                "max_mb": journal_logs.MAX_BYTES // (1024 * 1024),
            },
            "size_mb": round(journal_logs.folder_size(self.logs) / (1024 * 1024), 1),
            "verbose_until": self.verbose_until(),
        }

    def clear(self) -> None:
        journal_logs.erase(self.logs)
        self._save(cleared_at=self.clock())

    def download(self) -> dict:
        return {
            "name": "torrentlinker-journaux.txt",
            "text": journal_logs.read_text(self.logs),
        }

    def request(self, path: str, body: dict | None = None, method: str = "GET"):
        """The routes of web/journal.py for the desktop's bridge, which has no HTTP."""
        url = urlsplit(path)
        query = parse_qs(url.query)
        route, body = url.path.strip("/"), body or {}
        if route == "journal" and method == "GET":
            return self.listing(
                query.get("kind", [""])[0],
                query.get("q", [""])[0][:200],
                query.get("lang", ["fr"])[0],
            )
        if route == "journal/verbose":
            return {"verbose_until": self.set_verbose(bool(body.get("on")))}
        if route == "journal/clear":
            self.clear()
            return {"ok": True}
        if route == "journal/download":
            return self.download()
        if route == "journal/report":
            if not str(body.get("what", "")).strip():
                raise ValueError("Say what happened.")
            return self.report(
                str(body["what"])[:2000],
                str(body.get("expected", ""))[:2000],
                float(body.get("when") or 0),
                str(body.get("language", "fr")),
            )
        raise ValueError("Unknown Journal operation.")

    # -- the report builder -----------------------------------------------------------------
    def _log_lines(self, when: float, french: bool = False) -> list[str]:
        lines: list[str] = []
        for record in journal_logs.read_records(self.logs):
            if abs(record.at - when) > WINDOW:
                continue
            stamp = datetime.fromtimestamp(record.at).strftime("%Y-%m-%d %H:%M:%S")
            if record.message.startswith(PREFIX):
                head, *rest = _pretty_snapshot(record.message.split("\n", 1)[0], french)
                lines.append(f"{stamp} {record.level} {head}")
                lines.extend(rest)
                continue
            first, *continuation = record.message.split("\n")
            lines.append(
                f"{stamp} {record.level} {record.logger.removeprefix('torrentlinker.')}: {first}"
            )
            lines.extend(continuation)
        return lines[-MAX_REPORT_LINES:]

    @staticmethod
    def _header(report: dict) -> list[str]:
        lines = []
        for key in HEADER_KEYS:
            if key in report and report[key] is not None:
                lines.append(
                    f"{key}: " + json.dumps(report[key], ensure_ascii=False, separators=(",", ":"))
                )
        return lines

    def github_url(
        self,
        segments_what: list,
        segments_expected: list,
        version: str,
        *,
        no_titles,
        language,
        file_name,
    ) -> str:
        title = journal_clean.flat(segments_what, no_titles=no_titles, language=language)
        title = re.split(r"[.\n]", title.strip(), maxsplit=1)[0][:70].strip() or "Problem"
        what = journal_clean.flat(segments_what, no_titles=no_titles, language=language)
        expected = journal_clean.flat(segments_expected, no_titles=no_titles, language=language)
        attach = (
            f"_Attached file: {file_name} (cleaned report exported from the app)_"
            if language == "en"
            else f"_Fichier joint : {file_name} (rapport nettoyé exporté depuis l’application)_"
        )
        body = what + "\n\n"
        if expected.strip():
            body += ("Expected: " if language == "en" else "Attendu : ") + expected + "\n\n"
        body += ("Version: " if language == "en" else "Version : ") + f"{version}\n\n{attach}"
        return f"{ISSUES}?title={quote(title, safe='')}&body={quote(body, safe='')}"

    def report(self, what: str, expected: str, when: float, language: str = "fr") -> dict:
        """The exact text that would leave the app, as cleaned segments, line by line."""
        language = "en" if language == "en" else "fr"
        titles, secrets = self.titles(), self.secrets()

        def clean(text: str) -> list[dict]:
            return journal_clean.clean(text, language=language, titles=titles, secrets=secrets)

        when = min(float(when or self.clock()), self.clock())
        french = language == "fr"
        stamp = datetime.fromtimestamp(when).strftime("%Y-%m-%d %H:%M")
        what_lines = what.strip().splitlines() or [""]
        expected_lines = expected.strip().splitlines()
        diagnostics = self.diagnostics()
        head: list[list[dict]] = [clean(f"{'Quand' if french else 'When'} : {stamp}")]
        what_segs = [clean(line) for line in what_lines]
        head.append(
            [{"t": "text", "v": "Ce qui s’est passé : " if french else "What happened: "}]
            + what_segs[0]
        )
        head.extend(what_segs[1:])
        expected_segs = [clean(line) for line in expected_lines]
        if expected_segs:
            head.append(
                [{"t": "text", "v": "Ce qui était attendu : " if french else "What was expected: "}]
                + expected_segs[0]
            )
            head.extend(expected_segs[1:])
        # The owner's words first, then the allowlisted metadata of "Exporter le diagnostic".
        head.extend(clean(line) for line in self._header(diagnostics))
        recent = [clean(line) for line in self._log_lines(when, french)]
        close = abs(when - self.clock()) < 300

        def numbered(start: int, lines: list[list[dict]]) -> list[dict]:
            return [{"id": start + i, "segs": segs} for i, segs in enumerate(lines)]

        blocks = [
            {"title": "Rapport" if french else "Report", "lines": numbered(0, head)},
            {
                "title": (
                    ("Journal · 30 dernières minutes" if french else "Log · last 30 minutes")
                    if close
                    else (
                        f"Journal · 30 min autour de {stamp[-5:]}"
                        if french
                        else f"Log · 30 min around {stamp[-5:]}"
                    )
                ),
                "lines": numbered(len(head), recent),
            },
        ]
        file_name = f"torrentlinker-rapport-{datetime.now().strftime('%Y-%m-%d')}.txt"
        version = str(diagnostics.get("runtime", {}).get("app_version", "unknown"))
        newline = [{"t": "text", "v": "\n"}]

        def joined(lines: list[list[dict]]) -> list[dict]:
            return [seg for i, line in enumerate(lines) for seg in (newline if i else []) + line]

        flat_what, flat_expected = joined(what_segs), joined(expected_segs)
        return {
            "language": language,
            "blocks": blocks,
            "file": file_name,
            "github": {
                flag: self.github_url(
                    flat_what,
                    flat_expected,
                    version,
                    no_titles=flag == "no_titles",
                    language=language,
                    file_name=file_name,
                )
                for flag in ("titles", "no_titles")
            },
        }
