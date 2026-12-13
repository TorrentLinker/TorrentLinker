"""The subtitle providers behind `SubtitleSearch`. Public APIs only: a provider that would
need getting past bot protection is left out."""

from __future__ import annotations

import io
import re
import time
import zipfile
from typing import Any
from urllib.parse import quote

import httpx

from torrentlinker import net
from torrentlinker.subtitle_search import (
    Candidate,
    Provider,
    ProviderError,
    QuotaExhausted,
    RateLimited,
    SubtitleSearch,
    Want,
    moviehash,
)

ORDER = ["opensubtitles", "podnapisi", "subdl", "gestdown"]
OPENSUBTITLES = "https://api.opensubtitles.com/api/v1"
USER_AGENT = "TorrentLinker v1"


def build(search: SubtitleSearch) -> dict[str, Provider]:
    return {
        "opensubtitles": OpenSubtitles(search),
        "podnapisi": Podnapisi(search),
        "subdl": Subdl(search),
        "gestdown": Gestdown(search),
    }


class Http:
    """One provider's HTTP calls, spaced so its per-second limit is respected."""

    def __init__(self, pause: float) -> None:
        self.pause, self._last = pause, 0.0

    def call(self, method: str, url: str, **kwargs: Any) -> httpx.Response:
        wait = self._last + self.pause - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        try:
            with net.client(timeout=20, follow_redirects=True) as http:
                return http.request(method, url, **kwargs)
        except httpx.HTTPError as error:
            raise ProviderError(f"The provider did not answer ({type(error).__name__}).") from None
        finally:
            self._last = time.monotonic()


class OpenSubtitles(Provider):
    """OpenSubtitles.com with the Owner's own API key (and, for downloads, their account)."""

    name = "opensubtitles"
    label = "OpenSubtitles"
    KEY, USER, PASSWORD = (
        "opensubtitles-api-key",
        "opensubtitles-username",
        "opensubtitles-password",
    )

    def __init__(self, search: SubtitleSearch) -> None:
        self.search = search
        self.http = Http(pause=0.25)  # the API allows a few requests a second

    @property
    def base(self) -> str:
        return self.search.config()["urls"].get(self.name, OPENSUBTITLES).rstrip("/")

    def configured(self) -> bool:
        return bool(self.search.secret(self.KEY))

    def headers(self, token: str = "") -> dict[str, str]:
        headers = {
            "Api-Key": self.search.secret(self.KEY),
            "User-Agent": USER_AGENT,
            "Accept": "application/json",
        }
        if token:
            headers["Authorization"] = f"Bearer {token}"
        return headers

    def _answer(self, response: httpx.Response) -> Any:
        if response.status_code == 429:
            raise RateLimited(
                "OpenSubtitles asks to slow down.",
                float(response.headers.get("retry-after", 10) or 10),
            )
        if response.status_code in (401, 403):
            raise ProviderError("OpenSubtitles refused the API key or the account.")
        if response.status_code == 406:
            state = self._quota(response)
            raise QuotaExhausted("OpenSubtitles daily download quota is used up.", state)
        if response.status_code >= 400:
            raise ProviderError(f"OpenSubtitles answered {response.status_code}.")
        try:
            return response.json()
        except ValueError:
            raise ProviderError("OpenSubtitles sent an unreadable answer.") from None

    def _quota(self, response: httpx.Response) -> str:
        try:
            body = response.json()
        except ValueError:
            return ""
        reset = str(body.get("reset_time_utc") or body.get("reset_time") or "")
        self.search.remember(
            self.name,
            remaining=int(body.get("remaining", 0) or 0),
            allowed=int(body.get("allowed_downloads", body.get("allowed", 0)) or 0),
            reset=reset,
        )
        return reset

    def _token(self) -> str:
        """A login token when the Owner saved their account, which downloads need; kept an hour."""
        user, password = self.search.secret(self.USER), self.search.secret(self.PASSWORD)
        if not (user and password):
            return ""
        state = self.search.state(self.name)
        if state.get("token") and state.get("token_until", 0) > self.search.clock():
            return str(state["token"])
        body = self._answer(
            self.http.call(
                "POST",
                self.base + "/login",
                headers=self.headers(),
                json={"username": user, "password": password},
            )
        )
        token = str(body.get("token") or "")
        self.search.remember(self.name, token=token, token_until=self.search.clock() + 3600)
        return token

    def find(self, want: Want, language: str) -> list[Candidate]:
        base: dict[str, str] = {"languages": language}
        attempts: list[dict[str, str]] = []
        if want.path.is_file() and (digest := moviehash(want.path)):
            attempts.append({**base, "moviehash": digest})
        if want.tmdb_id:
            if want.is_episode:
                ids = {
                    "parent_tmdb_id": want.tmdb_id,
                    "season_number": str(want.season),
                    "episode_number": str(want.episode),
                }
            else:
                ids = {"tmdb_id": want.tmdb_id}
            attempts.append({**base, **ids})
        elif want.title:
            query = {"query": want.title}
            if want.is_episode:
                query |= {"season_number": str(want.season), "episode_number": str(want.episode)}
            elif want.year:
                query["year"] = want.year
            attempts.append({**base, **query})
        found: dict[str, Candidate] = {}
        for params in attempts:  # the file hash first: its matches outrank any title match
            body = self._answer(
                self.http.call(
                    "GET",
                    self.base + "/subtitles",
                    headers=self.headers(),
                    params=dict(sorted(params.items())),
                )
            )
            for row in body.get("data") or []:
                attributes = row.get("attributes") or {}
                files = attributes.get("files") or []
                if not files or str(attributes.get("language", "")).lower()[:2] != language:
                    continue
                identifier = str(files[0].get("file_id"))
                hashed = bool(attributes.get("moviehash_match"))
                old = found.get(identifier)
                found[identifier] = Candidate(
                    self.name,
                    identifier,
                    language,
                    hash_match=hashed or bool(old and old.hash_match),
                    downloads=int(attributes.get("download_count") or 0),
                )
            if any(c.hash_match for c in found.values()):
                break
        return list(found.values())

    def fetch(self, candidate: Candidate) -> bytes:
        state = self.search.state(self.name)
        if state.get("remaining") == 0 and state.get("reset"):
            raise QuotaExhausted("OpenSubtitles daily download quota is used up.", state["reset"])
        token = self._token()
        reply = self.http.call(
            "POST",
            self.base + "/download",
            headers={**self.headers(token), "Content-Type": "application/json"},
            json={"file_id": int(candidate.identifier), "sub_format": "srt"},
        )
        body = self._answer(reply)
        self.search.remember(
            self.name,
            remaining=int(body.get("remaining", 0) or 0),
            allowed=int(body.get("allowed", body.get("requests", 0)) or 0),
            reset=str(body.get("reset_time_utc") or body.get("reset_time") or ""),
        )
        link = str(body.get("link") or "")
        if not link.startswith("http"):
            raise ProviderError("OpenSubtitles sent no download link.")
        file = self.http.call("GET", link, headers={"User-Agent": USER_AGENT})
        if file.status_code != 200:
            raise ProviderError(f"OpenSubtitles file answered {file.status_code}.")
        return file.content

    def status(self) -> dict[str, Any]:
        state = self.search.state(self.name)
        key = self.search.secret(self.KEY)
        from torrentlinker.subtitle_search import secret_hint

        return {
            "key": secret_hint(key),
            "quota_remaining": state.get("remaining"),
            "quota_allowed": state.get("allowed"),
            "quota_reset": state.get("reset", ""),
        }


PODNAPISI = "https://www.podnapisi.net"
SUBDL = "https://api.subdl.com/api/v1"
SUBDL_FILES = "https://dl.subdl.com"
GESTDOWN = "https://api.gestdown.info"
MAX_SRT = 2 * 1024 * 1024
ENGLISH = {
    "fr": "French", "en": "English", "es": "Spanish", "de": "German", "it": "Italian",
    "pt": "Portuguese", "nl": "Dutch", "ru": "Russian", "ja": "Japanese", "ko": "Korean",
    "zh": "Chinese", "ar": "Arabic", "hi": "Hindi",
}  # fmt: skip


def check(provider: Provider, label: str, response: httpx.Response) -> httpx.Response:
    """A provider's answer, or the error that reports why it gave none."""
    if response.status_code == 429:
        raise RateLimited(
            f"{label} asks to slow down.", float(response.headers.get("retry-after", 30) or 30)
        )
    if response.status_code in (401, 403):
        raise ProviderError(f"{label} refused the request (key or access).")
    if response.status_code >= 400:
        raise ProviderError(f"{label} answered {response.status_code}.")
    return response


def json_of(label: str, response: httpx.Response) -> Any:
    try:
        return response.json()
    except ValueError:
        raise ProviderError(f"{label} sent an unreadable answer.") from None


def srt_from_zip(data: bytes, want: Want | None = None) -> bytes:
    """The .srt of an archive: the one of the episode when it holds several, else the first.
    Entries are size-checked before they are read."""
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        return data  # a provider that sent the .srt itself
    entries = [i for i in archive.infolist() if i.filename.lower().endswith(".srt")]
    entries = [i for i in entries if 0 < i.file_size <= MAX_SRT]
    if not entries:
        raise ProviderError("The archive holds no subtitle.")
    if want is not None and want.is_episode and len(entries) > 1:
        mark = re.compile(
            rf"(?i)s0*{want.season}[ ._-]*e0*{want.episode}(?!\d)"
            rf"|0*{want.season}x0*{want.episode}(?!\d)"
        )
        entries = [i for i in entries if mark.search(i.filename)] or entries
    return archive.read(entries[0])


class Podnapisi(Provider):
    """Podnapisi's public JSON search, no key. Matches by title, year, season and episode."""

    name = "podnapisi"
    label = "Podnapisi"

    def __init__(self, search: SubtitleSearch) -> None:
        self.search, self.http = search, Http(pause=0.5)

    @property
    def base(self) -> str:
        return self.search.config()["urls"].get(self.name, PODNAPISI).rstrip("/")

    def configured(self) -> bool:
        return True

    def find(self, want: Want, language: str) -> list[Candidate]:
        if not want.title:
            return []
        params = {"keywords": want.title, "language": language}
        if want.is_episode:
            params |= {
                "movie_type": "tv-series",
                "seasons": str(want.season),
                "episodes": str(want.episode),
            }
        else:
            params["movie_type"] = "movie"
            if want.year:
                params["year"] = want.year
        reply = check(
            self,
            self.label,
            self.http.call(
                "GET",
                self.base + "/subtitles/search/advanced",
                params=params,
                headers={"Accept": "application/json", "User-Agent": USER_AGENT},
            ),
        )
        found = []
        for row in json_of(self.label, reply).get("data") or []:
            if str(row.get("language", "")).lower()[:2] != language or not row.get("id"):
                continue
            found.append(
                Candidate(
                    self.name,
                    str(row["id"]),
                    language,
                    downloads=int(row.get("downloads") or row.get("num_downloads") or 0),
                )
            )
        return found

    def fetch(self, candidate: Candidate) -> bytes:
        reply = check(
            self,
            self.label,
            self.http.call(
                "GET",
                f"{self.base}/subtitles/{quote(candidate.identifier)}/download",
                headers={"User-Agent": USER_AGENT},
            ),
        )
        return srt_from_zip(reply.content)


class Subdl(Provider):
    """Subdl's API with the Owner's own key; its results are archives."""

    name = "subdl"
    label = "Subdl"

    def __init__(self, search: SubtitleSearch) -> None:
        self.search, self.http = search, Http(pause=0.5)
        self._wants: dict[str, Want] = {}

    @property
    def base(self) -> str:
        return self.search.config()["urls"].get(self.name, SUBDL).rstrip("/")

    def configured(self) -> bool:
        return bool(self.search.secret("subdl-api-key"))

    def find(self, want: Want, language: str) -> list[Candidate]:
        params = {
            "api_key": self.search.secret("subdl-api-key"),
            "languages": language.upper(),
            "type": "tv" if want.is_episode else "movie",
            "subs_per_page": "10",
        }
        if want.tmdb_id:
            params["tmdb_id"] = want.tmdb_id
        elif want.title:
            params["film_name"] = want.title
        else:
            return []
        if want.is_episode:
            params |= {"season_number": str(want.season), "episode_number": str(want.episode)}
        reply = check(
            self, self.label, self.http.call("GET", self.base + "/subtitles", params=params)
        )
        body = json_of(self.label, reply)
        if body.get("status") is False:
            raise ProviderError(f"Subdl: {str(body.get('error') or 'refused')[:80]}")
        found = []
        for row in body.get("subtitles") or []:
            if str(row.get("language") or row.get("lang") or "").lower()[:2] != language:
                continue
            if row.get("url"):
                found.append(Candidate(self.name, str(row["url"]), language))
                self._wants[str(row["url"])] = want
        return found

    def status(self) -> dict[str, Any]:
        from torrentlinker.subtitle_search import secret_hint

        return {"key": secret_hint(self.search.secret("subdl-api-key"))}

    def fetch(self, candidate: Candidate) -> bytes:
        url = self.base.replace("/api/v1", "") if self.base != SUBDL else SUBDL_FILES
        reply = check(self, self.label, self.http.call("GET", url + candidate.identifier))
        return srt_from_zip(reply.content, self._wants.get(candidate.identifier))


class Gestdown(Provider):
    """Gestdown (an Addic7ed gateway), no key. Series episodes only."""

    name = "gestdown"
    label = "Gestdown"

    def __init__(self, search: SubtitleSearch) -> None:
        self.search, self.http = search, Http(pause=0.5)

    @property
    def base(self) -> str:
        return self.search.config()["urls"].get(self.name, GESTDOWN).rstrip("/")

    def configured(self) -> bool:
        return True

    def find(self, want: Want, language: str) -> list[Candidate]:
        english = ENGLISH.get(language)
        if not (want.is_episode and want.title and english):
            return []
        shows = (
            json_of(
                self.label,
                check(
                    self,
                    self.label,
                    self.http.call("GET", f"{self.base}/shows/search/{quote(want.title)}"),
                ),
            ).get("shows")
            or []
        )
        show = next(
            (s for s in shows if want.tmdb_id and str(s.get("tmdbId")) == want.tmdb_id), None
        )
        show = show or (shows[0] if shows else None)
        if not show:
            return []
        reply = self.http.call(
            "GET", f"{self.base}/subtitles/get/{show['id']}/{want.season}/{want.episode}/{english}"
        )
        if reply.status_code == 404:
            return []
        body = json_of(self.label, check(self, self.label, reply))
        return [
            Candidate(
                self.name,
                str(row["subtitleId"]),
                language,
                downloads=int(row.get("downloadCount") or 0),
            )
            for row in body.get("matchingSubtitles") or []
            if row.get("completed") and row.get("subtitleId")
        ]

    def fetch(self, candidate: Candidate) -> bytes:
        reply = check(
            self,
            self.label,
            self.http.call("GET", f"{self.base}/subtitles/download/{quote(candidate.identifier)}"),
        )
        return reply.content
