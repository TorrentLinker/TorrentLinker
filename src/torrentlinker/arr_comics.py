"""Import a Mylar3 or Kapowarr library (#288, ADR-0036): its comic folders, then its watched
series.

Like the Readarr import this is one click and has no run to undo:

* The comic folders become Library Folders of the Ebooks kind (CBZ and CBR are read as ebooks),
  and the comics in them are found by scanning them. That is all an app that no longer starts
  needs: the folders are given by hand, or read from its config folder (Mylar3's `config.ini`,
  Kapowarr's `kapowarr.db`, opened read-only).
* When the app answers, its watched series become ComicVine follows (new issues only), held by
  the app until it stops answering: it can still search, so it is not asked twice. A series
  without a ComicVine id is skipped.

Nothing is ever written to the app: `ComicSource` only sends GETs, and for Mylar3 the single
read command `getIndex`.
"""

from __future__ import annotations

import json
import re
import sqlite3
from contextlib import closing
from pathlib import Path, PurePosixPath
from typing import Any, Literal

import httpx

from torrentlinker import net
from torrentlinker.arr_readarr import ReadarrImport
from torrentlinker.arr_sources import source_url
from torrentlinker.comicvine import volume_id
from torrentlinker.web.security import atomic_private

ComicApp = Literal["mylar", "kapowarr"]
COMIC_APPS: tuple[str, ...] = ("mylar", "kapowarr")
NAMES = {"mylar": "Mylar3", "kapowarr": "Kapowarr"}
PROBE_EVERY = 300.0  # seconds between two probes of an app whose follows it still holds
STOPPED_AFTER = 3  # consecutive probes that find it gone


class ComicSource:
    """A Mylar3 or Kapowarr, read-only: it cannot send anything but a GET of the inventory."""

    def __init__(self, base: str, key: str, app: str) -> None:
        if app not in COMIC_APPS:
            raise ValueError("Unknown comic app.")
        self.base, self.app = source_url(base), app
        if not key or key in self.base:
            raise ValueError("Enter the API key separately from the instance address.")
        self._key = key

    def _get(self, path: str, params: dict[str, str]) -> Any:
        key = {"apikey" if self.app == "mylar" else "api_key": self._key}
        try:
            with net.client(torrent_client=True, timeout=15, follow_redirects=False) as http:
                response = http.get(f"{self.base}{path}", params={**params, **key})
                response.raise_for_status()
                return response.json()
        except httpx.HTTPStatusError as error:
            raise ValueError(f"The instance returned HTTP {error.response.status_code}.") from None
        except (ValueError, httpx.HTTPError):
            raise ValueError("Could not read the instance API response.") from None

    def _rows(self, path: str, params: dict[str, str]) -> list[dict[str, Any]]:
        found = self._get(path, params)
        if isinstance(found, dict):  # Kapowarr's `result`, Mylar3's `data`
            found = found.get("result", found.get("data"))
        if not isinstance(found, list) or not all(isinstance(r, dict) for r in found):
            raise ValueError("Invalid series inventory.")
        return found

    def series(self) -> list[dict[str, Any]]:
        """Every series the app knows: its title, year, ComicVine id, folder and whether it is
        watched."""
        if self.app == "mylar":
            rows = self._rows("/api", {"cmd": "getIndex"})
            # A real Mylar3 answers `id`, `name`, `year` and `status` and no folder; the database's
            # own column names are still read, for an older answer.
            return [
                {
                    "id": str(r.get("id") or r.get("ComicID") or ""),
                    "title": str(r.get("name") or r.get("ComicName") or ""),
                    "year": str(r.get("year") or r.get("ComicYear") or ""),
                    "volume": volume_id(r.get("id") or r.get("ComicID")),
                    "folder": str(r.get("ComicLocation") or ""),
                    "watched": str(r.get("status") or r.get("Status") or "").lower() == "active",
                }
                for r in rows
            ]  # fmt: skip
        rows = self._rows("/api/volumes", {})
        return [
            {
                "id": str(r.get("id") or ""), "title": str(r.get("title") or ""),
                "year": str(r.get("year") or ""), "volume": volume_id(r.get("comicvine_id")),
                "folder": str(r.get("folder") or ""), "watched": bool(r.get("monitored")),
            }
            for r in rows
        ]  # fmt: skip

    def roots(self, series: list[dict[str, Any]] | None = None) -> list[str]:
        """The comic folders: Kapowarr's root folders, or the parent folders of Mylar3's series."""
        if self.app == "kapowarr":
            return [str(r["folder"]) for r in self._rows("/api/rootfolder", {}) if r.get("folder")]
        found: list[str] = []
        for row in series if series is not None else self.series():
            parent = str(PurePosixPath(row["folder"]).parent) if row["folder"] else ""
            if parent and parent != "." and parent not in found:
                found.append(parent)
        return found

    def reachable(self) -> bool:
        """Whether the app answers at all: any HTTP answer but a proxy's 502, 503 or 504 counts;
        a refused connection or a timeout does not."""
        key = {"apikey" if self.app == "mylar" else "api_key": self._key}
        path, params = (
            ("/api", {"cmd": "getIndex"}) if self.app == "mylar" else ("/api/volumes", {})
        )
        try:
            with net.client(torrent_client=True, timeout=10, follow_redirects=False) as http:
                response = http.get(f"{self.base}{path}", params={**params, **key})
        except httpx.TransportError:
            return False
        return response.status_code not in (502, 503, 504)

    def status(self, app: str) -> dict[str, str]:
        self.series()  # an address and a key that do not read the inventory are refused
        return {"app": app, "version": "", "instance_name": NAMES[app], "url": self.base}


def config_roots(app: str, config: str) -> list[str]:
    """The comic folders a config folder gives: Mylar3's `config.ini` (`comic_dir`) or
    Kapowarr's `kapowarr.db` (its root folders, opened read-only)."""
    path = Path(config)
    name = "config.ini" if app == "mylar" else "kapowarr.db"
    if path.is_dir():  # Kapowarr names its file Kapowarr.db
        named = {c.name.lower(): c for c in path.iterdir()}
        path = named.get(name, path / name)
    if not path.is_file():
        raise ValueError(f"{NAMES[app]}'s configuration was not found there.")
    if app == "mylar":
        try:
            text = path.read_text(errors="replace")
        except OSError:
            raise ValueError("Mylar3's configuration could not be read.") from None
        found = re.search(r"^\s*comic_dir\s*=\s*(\S.*?)\s*$", text, re.MULTILINE)
        if not found:
            raise ValueError("Mylar3's configuration names no comic folder.")
        return [found[1]]
    for suffix in ("mode=ro", "mode=ro&immutable=1"):
        try:
            with closing(sqlite3.connect(f"{path.resolve().as_uri()}?{suffix}", uri=True)) as db:
                return [
                    str(r[0]) for r in db.execute("SELECT folder FROM root_folders ORDER BY id")
                ]
        except sqlite3.Error:
            continue
    raise ValueError("Kapowarr's database could not be read.")


def preview(source: ComicSource, app: str) -> dict[str, Any]:
    """What the screen shows before the import: the comic folders as the app names them."""
    return {
        "source": source.status(app),
        "roots": [{"source": r, "local": None, "proof": None} for r in source.roots()],
        "counts": {b: 0 for b in ("imported", "skipped", "conflicted", "unsupported")},
        "records": {b: [] for b in ("imported", "skipped", "conflicted", "unsupported")},
        "profiles": [], "metadata_profiles": [], "adoption": [],
    }  # fmt: skip


class ComicsImport(ReadarrImport):
    def __init__(self, setup, follows, make_source, app: str, **kw) -> None:
        super().__init__(setup, follows, make_source, **kw)
        self.app = app
        self.path = setup.path.parent / f"arr-{app}.json"

    def _running(self) -> ComicSource | None:  # type: ignore[override]
        try:
            source = self.make_source(self.app)
        except ValueError:  # not connected
            return None
        return source if source.reachable() else None  # type: ignore[return-value]

    def _follows(self, series: list[dict[str, Any]]) -> dict[str, Any]:  # type: ignore[override]
        done: list[str] = []
        skipped: dict[str, str] = {}
        for row in series:
            key = f"series:{row['id']}"
            if not row["watched"]:
                skipped[key] = "unmonitored"
            elif not row["volume"]:
                skipped[key] = "no_comicvine_id"
            elif not row["title"]:
                skipped[key] = "no_name"
            else:
                made = self.follows.comics.create({
                    "comicvine": row["volume"], "title": row["title"], "year": row["year"],
                    "held_by": f"{self.app}:import",
                })  # fmt: skip
                done.append(str(made["id"]))
        return {"made": {"series": done}, "skipped": skipped}

    def run(self, *, roots: list[str] | None = None, config: str = "") -> dict[str, Any]:
        source = self._running()
        series = source.series() if source is not None else None
        if source is not None and series is not None:
            remotes = source.roots(series)
        elif config.strip():
            remotes = config_roots(self.app, config.strip())
        else:
            remotes = []
        remotes += [r for r in (roots or []) if r and r not in remotes]
        if not remotes and series is None:  # Mylar3 names no folder: its series still import
            raise ValueError(
                f"{NAMES[self.app]} does not answer: give its comic folders, or its config folder."
            )
        folders = [self._register(r) for r in remotes]
        result: dict[str, Any] = {
            "source": self.app, "status": "imported" if source else "scanned",
            "running": source is not None, "folders": folders,
            "books": sum(f["books"] for f in folders), "follows": {"made": {}, "skipped": {}},
            "finished": self.clock(), "probe_failures": 0, "last_probe": None, "taken_over": False,
        }  # fmt: skip
        if series is not None:
            self._switches()
            result["follows"] = self._follows(series)
        else:  # it no longer answers: nothing it held waits for it
            self.follows.comics.release_holds(self.app)
            result["taken_over"] = True
        atomic_private(self.path, json.dumps(result, sort_keys=True).encode())
        return result

    def watch(self) -> None:
        """Called from a background loop: an app whose follows are held is probed every
        PROBE_EVERY seconds, and its follows start once it has not answered STOPPED_AFTER times."""
        state = self.status()
        if not state or state.get("taken_over") or not state.get("follows", {}).get("made"):
            return
        now = self.clock()
        if now - (state.get("last_probe") or -PROBE_EVERY) < PROBE_EVERY:
            return
        try:
            source = self.make_source(self.app)
        except ValueError:
            return
        state["last_probe"] = now
        state["probe_failures"] = 0 if source.reachable() else state.get("probe_failures", 0) + 1
        if state["probe_failures"] >= STOPPED_AFTER:
            self.follows.comics.release_holds(self.app)
            state["taken_over"] = True
        atomic_private(self.path, json.dumps(state, sort_keys=True).encode())


__all__ = ["COMIC_APPS", "ComicApp", "ComicSource", "ComicsImport"]
