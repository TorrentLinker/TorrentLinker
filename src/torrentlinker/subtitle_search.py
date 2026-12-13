"""Subtitles fetched from providers, saved as sidecar .srt beside the video (#282, #283).

The Owner's languages and provider order drive one search: for each language a video lacks,
the providers are tried in the Owner's order. A provider that fails is reported and the next
one tried. A provider holds its own rate limit and daily quota, and reports both. The video's
bytes never change and the .srt is never added to a torrent."""

from __future__ import annotations

import json
import re
import sqlite3
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

DEFAULT_LANGUAGES = ["fr"]
RETRY_AFTER_DAYS = 7  # a file nothing was found for is searched again after a week


class ProviderError(Exception):
    """A provider could not answer. The message is shown to the Owner: never a key."""


class RateLimited(ProviderError):
    def __init__(self, message: str, retry_after: float = 10.0) -> None:
        super().__init__(message)
        self.retry_after = retry_after


class QuotaExhausted(ProviderError):
    def __init__(self, message: str, reset: str = "") -> None:
        super().__init__(message)
        self.reset = reset


@dataclass(frozen=True)
class Want:
    """What a video is, as far as the library knows it."""

    path: Path
    title: str = ""
    year: str = ""
    season: int | None = None
    episode: int | None = None
    tmdb_id: str = ""

    @property
    def is_episode(self) -> bool:
        return self.season is not None and self.episode is not None


@dataclass(frozen=True)
class Candidate:
    provider: str
    identifier: str
    language: str
    hash_match: bool = False
    downloads: int = 0
    extra: dict[str, Any] = field(default_factory=dict)


class Provider:
    """One source of subtitles. `find` lists candidates for a language, `fetch` returns .srt
    text. Rate limit and quota failures raise RateLimited and QuotaExhausted."""

    name = ""
    label = ""

    def configured(self) -> bool:
        raise NotImplementedError

    def find(self, want: Want, language: str) -> list[Candidate]:
        raise NotImplementedError

    def fetch(self, candidate: Candidate) -> bytes:
        raise NotImplementedError

    def status(self) -> dict[str, Any]:
        return {}


def moviehash(path: Path) -> str:
    """OpenSubtitles' file hash: the size plus the 64-bit little-endian words of the first and
    last 64 KiB, modulo 2**64. "" for a file under 128 KiB."""
    size = path.stat().st_size
    block = 65536
    if size < block * 2:
        return ""
    total = size
    with open(path, "rb") as handle:
        for offset in (0, size - block):
            handle.seek(offset)
            data = handle.read(block)
            for i in range(0, block, 8):
                total += int.from_bytes(data[i : i + 8], "little")
    return f"{total & 0xFFFFFFFFFFFFFFFF:016x}"


def srt_text(data: bytes) -> bytes:
    """The subtitle as UTF-8 .srt, or ProviderError when the bytes are not a subtitle."""
    for encoding in ("utf-8-sig", "cp1252"):
        try:
            text = data.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    else:
        raise ProviderError("The subtitle is not readable text.")
    if not re.search(r"\d\d:\d\d:\d\d[,.]\d{3}\s*-->", text):
        raise ProviderError("The provider sent something that is not a subtitle.")
    return text.replace("\r\n", "\n").encode()


def language_code(value: str) -> str:
    code = value.strip().lower()
    if not re.fullmatch(r"[a-z]{2}", code):
        raise ValueError("A language is two letters, such as fr or en.")
    return code


class SubtitleSearch:
    def __init__(
        self, media: Any, clock: Callable[[], float] = time.time, providers: Any = None
    ) -> None:
        self.media, self.clock = media, clock
        self.db, self.lock = media.db, media.lock
        with self.lock, self.db:
            self.db.execute(
                "CREATE TABLE IF NOT EXISTS subtitle_attempts "
                "(client TEXT, id TEXT, tried REAL, PRIMARY KEY (client, id))"
            )
        self._providers = providers  # tests may hand fakes; else built from the config
        self.blocked: dict[str, float] = {}

    # -- Owner's settings ----------------------------------------------------------------------

    def config(self) -> dict[str, Any]:
        from torrentlinker.subtitle_providers import ORDER

        with self.lock:
            row = self.db.execute(
                "SELECT body FROM media_options WHERE key='subtitles-config'"
            ).fetchone()
        saved = json.loads(row["body"]) if row else {}
        order = [p for p in saved.get("providers", []) if p in ORDER]
        order += [p for p in ORDER if p not in order]
        return {
            "languages": saved.get("languages") or list(DEFAULT_LANGUAGES),
            "providers": order,
            "disabled": [p for p in saved.get("disabled", []) if p in ORDER],
            "urls": saved.get("urls", {}),
            "automatic": bool(saved.get("automatic", True)),
        }

    def save_config(self, **changes: Any) -> dict[str, Any]:
        from torrentlinker.subtitle_providers import ORDER

        config = self.config()
        if "languages" in changes:
            languages = [language_code(v) for v in changes["languages"]]
            config["languages"] = list(dict.fromkeys(languages)) or list(DEFAULT_LANGUAGES)
        if "providers" in changes:
            wanted = list(dict.fromkeys(changes["providers"]))
            if any(p not in ORDER for p in wanted):
                raise ValueError("Unknown subtitle provider.")
            config["providers"] = wanted + [p for p in ORDER if p not in wanted]
        if "disabled" in changes:
            if any(p not in ORDER for p in changes["disabled"]):
                raise ValueError("Unknown subtitle provider.")
            config["disabled"] = list(dict.fromkeys(changes["disabled"]))
        if "urls" in changes:
            for name, url in changes["urls"].items():
                if name not in ORDER or not re.fullmatch(r"https?://[^\s]+", url or ""):
                    raise ValueError("A provider address starts with http:// or https://.")
            config["urls"] = dict(changes["urls"])
        if "automatic" in changes:
            config["automatic"] = bool(changes["automatic"])
        with self.lock, self.db:
            self.db.execute(
                "INSERT OR REPLACE INTO media_options VALUES ('subtitles-config', ?)",
                (json.dumps(config),),
            )
        return config

    def providers(self) -> list[Provider]:
        """The providers in the Owner's order, those switched off left out."""
        from torrentlinker.subtitle_providers import build

        config = self.config()
        built = self._providers or build(self)
        return [built[n] for n in config["providers"] if n in built and n not in config["disabled"]]

    def state(self, name: str) -> dict[str, Any]:
        with self.lock:
            row = self.db.execute(
                "SELECT body FROM media_options WHERE key=?", (f"subtitles-state:{name}",)
            ).fetchone()
        return json.loads(row["body"]) if row else {}

    def remember(self, name: str, **values: Any) -> None:
        merged = {**self.state(name), **values}
        with self.lock, self.db:
            self.db.execute(
                "INSERT OR REPLACE INTO media_options VALUES (?, ?)",
                (f"subtitles-state:{name}", json.dumps(merged)),
            )

    def secret(self, name: str) -> str:
        return self.media.agent.setup.secrets.get(name)

    def status(self) -> dict[str, Any]:
        """Each provider: whether it is set up, its quota and when its rate limit ends."""
        rows = []
        for provider in self.providers():
            until = self.blocked.get(provider.name, 0)
            rows.append(
                {
                    "provider": provider.name,
                    "label": provider.label,
                    "configured": provider.configured(),
                    "rate_limited_for": max(0, round(until - self.clock())),
                    **provider.status(),
                }
            )
        return {**self.config(), "status": rows}

    # -- Searching -------------------------------------------------------------------------------

    def want(self, client_id: str, identifier: str) -> tuple[Want, list[str], dict[str, Any]]:
        """The item as a Want, the languages it already has, and its row."""
        row = self.media.record(client_id, identifier)
        body = json.loads(row["body"])
        if body.get("kind") != "video":
            raise ValueError("Subtitles are searched for videos.")
        video = self.media.checked_path(
            client_id, str(self.media.resolve(client_id, identifier)), row["folder"]
        )
        episode = bool(body.get("series"))
        want = Want(
            path=video,
            title=str(body.get("series") if episode else body.get("title") or ""),
            year=str(body.get("year") or ""),
            season=body.get("season") if episode else None,
            episode=body.get("episode") if episode else None,
            tmdb_id=str(body.get("tmdb_id") or ""),
        )
        from torrentlinker.media import embedded_subtitle_tracks, sidecar_subtitles

        have = {s["language"] for s in sidecar_subtitles(video) if s["language"]}
        have |= {t["language"] for t in embedded_subtitle_tracks(body) if t["language"]}
        return want, sorted(have), body

    def search_item(self, client_id: str, identifier: str) -> dict[str, Any]:
        """Fetch the preferred languages the video lacks. The report names what was written,
        what is still missing, every provider failure, and each provider's quota."""
        want, have, _ = self.want(client_id, identifier)
        languages = [v for v in self.config()["languages"] if v not in have]
        added: list[dict[str, Any]] = []
        errors: list[dict[str, str]] = []
        providers = self.providers()
        for language in languages:
            done = self._language(client_id, identifier, want, language, providers, added, errors)
            if not done and not providers:
                errors.append({"provider": "", "message": "No subtitle provider is set up."})
                break
        with self.lock, self.db:
            self.db.execute(
                "INSERT OR REPLACE INTO subtitle_attempts VALUES (?,?,?)",
                (client_id, identifier, self.clock()),
            )
        missing = [v for v in languages if v not in {a["language"] for a in added}]
        return {
            "added": added,
            "missing": missing,
            "errors": errors,
            "providers": self.status()["status"],
        }

    def _language(
        self,
        client_id: str,
        identifier: str,
        want: Want,
        language: str,
        providers: list[Provider],
        added: list[dict[str, Any]],
        errors: list[dict[str, str]],
    ) -> bool:
        for provider in providers:
            if not provider.configured():
                continue
            if self.blocked.get(provider.name, 0) > self.clock():
                errors.append({"provider": provider.name, "message": "Rate limit: waiting."})
                continue
            try:
                found = sorted(
                    provider.find(want, language), key=lambda c: (not c.hash_match, -c.downloads)
                )
                for candidate in found[:3]:
                    data = srt_text(provider.fetch(candidate))
                    written = self.media.add_subtitle(client_id, identifier, data, language)
                    added.append(
                        {
                            "language": language,
                            "provider": provider.name,
                            "hash_match": candidate.hash_match,
                            "file": written,
                        }
                    )
                    return True
            except RateLimited as error:
                self.blocked[provider.name] = self.clock() + error.retry_after
                errors.append({"provider": provider.name, "message": str(error)})
            except ProviderError as error:
                errors.append({"provider": provider.name, "message": str(error)})
            except Exception as error:  # noqa: BLE001 - a network failure is a failure of this provider
                errors.append({"provider": provider.name, "message": type(error).__name__})
        return False

    def due(self, client_id: str, identifier: str) -> bool:
        with self.lock:
            row = self.db.execute(
                "SELECT tried FROM subtitle_attempts WHERE client=? AND id=?",
                (client_id, identifier),
            ).fetchone()
        return row is None or self.clock() - row["tried"] > RETRY_AFTER_DAYS * 86400

    def search_new(self, client_id: str, identifiers: list[str]) -> int:
        """The videos that arrived: each one not searched lately, when automatic search is on.
        Returns how many subtitles were written."""
        if not self.config()["automatic"] or not any(p.configured() for p in self.providers()):
            return 0
        written = 0
        for identifier in identifiers:
            if not self.due(client_id, identifier):
                continue
            try:
                written += len(self.search_item(client_id, identifier)["added"])
            except sqlite3.ProgrammingError:
                return written  # the library closed: the app is stopping
            except (ValueError, OSError):
                continue
        return written


def secret_hint(value: str) -> str:
    """Enough of a key to recognise it, never the key."""
    return "…" + value[-4:] if len(value) >= 12 else ("…" if value else "")
