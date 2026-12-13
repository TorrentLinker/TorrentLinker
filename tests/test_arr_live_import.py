"""The Radarr and Sonarr import on real containers (#275), at the web API seam. Opt-in, never in CI.

Real Radarr, Sonarr and Transmission containers sit on an internal Docker network (no Internet);
`scripts/arr_sandbox.py` writes the #236 topology into them offline. Only the Indexers and TMDb
are fakes. Run:

    base=/storage/claude/torrentlinker/tmp/backlog-20261212/arr-live
    python scripts/arr_sandbox.py up $base radarr sonarr transmission
    python scripts/arr_sandbox.py seed $base
    export $(python scripts/arr_sandbox.py env $base)
    TL_TEST_TREE=bl-arr-live /storage/claude/torrentlinker/tmp/combined-run/run-selected-docker \\
        warr-live tests/test_arr_live_import.py

A test that imports and takes over ends by `python scripts/arr_sandbox.py reset` + `up` + `seed`,
which it does itself for the app it used: every test starts from the seeded state.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import sqlite3
import subprocess
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient

from tests.test_follows import FakeTmdb, Indexers
from tests.test_send import release
from tests.test_web_jobs import login
from torrentlinker import net
from torrentlinker.arr_import import PROBE_EVERY, STOPPED_AFTER
from torrentlinker.domain import ItemState, LibraryFolder
from torrentlinker.library import build_library
from torrentlinker.transmission import TransmissionApi
from torrentlinker.web.app import create_app

NAMES = (
    "TL_ARR_DATA",
    "TL_ARR_RADARR",
    "TL_ARR_RADARR_KEY",
    "TL_ARR_SONARR",
    "TL_ARR_SONARR_KEY",
    "TL_ARR_TRANSMISSION",
)
ENV = {k: v for k, v in os.environ.items() if k.startswith("TL_ARR_")}
LIVE = all(ENV.get(name) for name in NAMES)
SPEC = importlib.util.spec_from_file_location(
    "arr_sandbox", Path(__file__).parents[1] / "scripts" / "arr_sandbox.py"
)
assert SPEC and SPEC.loader
sandbox = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(sandbox)
DISKS = sandbox.DISKS

pytestmark = pytest.mark.skipif(not LIVE, reason="set the TL_ARR_* variables (see the docstring)")


class Router(httpx.BaseTransport):
    """The container network answers for real; the Indexers and TMDb are the follows fakes."""

    def __init__(self, indexers: Indexers):
        self.indexers, self.real = indexers, httpx.HTTPTransport()
        self.seen: list[tuple[str, str]] = []

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        if request.url.host.startswith("192.168."):
            self.seen.append((request.method, request.url.path))
            return self.real.handle_request(request)
        if request.url.host == "api.themoviedb.org":
            return httpx.Response(200, json={"tv_results": [], "movie_results": []})
        return self.indexers.handler(request)


class Films(FakeTmdb):
    """TMDb knows the topology's films as well."""

    FILMS = {
        **FakeTmdb.FILMS,
        "603": ("Matrix", "The Matrix", "1999-03-31", "tt0133093", 136),
        "27205": ("Inception", "Inception", "2010-07-15", "tt1375666", 148),
        "680": ("Pulp Fiction", "Pulp Fiction", "1994-09-10", "tt0110912", 154),
        "438631": ("Dune", "Dune", "2021-09-15", "tt1160419", 155),
    }


class Client(TransmissionApi):
    """The real Transmission, as the app's connector gives it."""

    def check(self) -> str:
        return "transmission"

    def folder_settings(self) -> list:
        return []


INTRUSIVE = ("Search", "Rename", "Delete", "Import", "Backup", "Restore", "Refresh", "Rescan")
# What the apps do on their own: not what a connected TorrentLinker could cause.
OWN = {
    "ImportListSync",
    "RefreshMonitoredDownloads",
    "ProcessMonitoredDownloads",
    "RssSync",
    "MessagingCleanup",
    "ClearExpiredCache",
    "CheckHealth",
    "Housekeeping",
    "Backup",
}
NOISE = {
    "ScheduledTasks",
    "Commands",
    "VersionInfo",
    "__EFMigrationsHistory",
    "Logs",
    "sqlite_sequence",
}


class Watch:
    """The old app's database and command history, read straight from its SQLite file."""

    def __init__(self, base: Path, app: str) -> None:
        name = "whisparr2" if app == "whisparr" else app
        self.file = f"file:{base / 'config' / app / name}.db?mode=ro"
        self.first = self.last_command()

    def connection(self) -> sqlite3.Connection:
        return sqlite3.connect(self.file, uri=True)

    def last_command(self) -> int:
        conn = self.connection()
        found = conn.execute("SELECT COALESCE(MAX(Id), 0) FROM Commands").fetchone()[0]
        conn.close()
        return int(found)

    def digest(self) -> dict[str, str]:
        """One hash per table: the failing assertion names the table that changed."""
        conn = self.connection()
        found = {}
        for (table,) in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' ORDER BY 1"
        ):
            if table not in NOISE:
                rows = conn.execute(f'SELECT * FROM "{table}" ORDER BY 1').fetchall()
                found[table] = hashlib.sha256(repr(rows).encode()).hexdigest()
        conn.close()
        return found

    def commands_since(self) -> list[str]:
        """Commands queued since this watch began that no scheduler of the app queued: a search,
        a rename, a delete, a refresh or an import would show here."""
        conn = self.connection()
        names = [
            r[0]
            for r in conn.execute("SELECT Name FROM Commands WHERE Id > ?", (self.first,))
            if r[0] not in OWN
        ]
        conn.close()
        return names


@pytest.fixture
def live(tmp_path, monkeypatch):
    base = Path(ENV["TL_ARR_DATA"])
    disks = [base / d for d in DISKS]
    transmission = Client(ENV["TL_ARR_TRANSMISSION"])
    indexers = Indexers(release(tmp_path))
    router = Router(indexers)
    monkeypatch.setattr(
        net, "client", lambda **kw: httpx.Client(transport=router, timeout=kw.get("timeout") or 30)
    )
    app = create_app(
        tmp_path / "config",
        password="test-password-long",
        roots=tuple(disks),
        connector=lambda *args: transmission,
        monitor_verifications=False,
        members_enabled=True,
    )
    with TestClient(app) as browser:
        login(browser)
        browser.post(
            "/api/setup/client", json={"client": "qbittorrent", "host": "https://b.example"}
        )
        for disk in disks:
            added = browser.post(
                "/api/setup/folder",
                json={
                    "local": str(disk),
                    "client_path": f"/client/{disk.name}",
                    "purpose": "download",
                },
            )
            assert added.status_code == 200, added.text
        service = app.state.agent_service
        service.setup.secrets.update({"tmdb-api-key": "tmdb"})
        service.media.tmdb_client = lambda key: Films()
        follows = service.feed_control.follows
        libraries = [
            {"path": str(base / d / lib), "kind": "series" if a == "sonarr" else "films"}
            for a, d, lib, *_ in sandbox.TOPOLOGY
        ] + [{"path": str(base / "extdrive" / "Music"), "kind": "other"}]
        follows.libraries = lambda: libraries
        w = SimpleNamespace(
            app=app,
            browser=browser,
            base=base,
            setup=service.setup,
            follows=follows,
            service=service,
            importer=app.state.arr_import,
            router=router,
            disks=disks,
            transmission=transmission,
            indexers=indexers,
        )
        w.storage = w.importer.storage
        yield w


def connect(w, app: str) -> dict:
    answer = w.browser.post(
        f"/api/arr/{app}/connect",
        json={"url": ENV[f"TL_ARR_{app.upper()}"], "api_key": ENV[f"TL_ARR_{app.upper()}_KEY"]},
    )
    assert answer.status_code == 200, answer.text
    return answer.json()


def test_connecting_shows_the_app_its_version_and_its_instance_name(live):
    radarr = connect(live, "radarr")
    assert radarr["app"] == "radarr" and radarr["instance_name"] == "Radarr"
    assert radarr["version"].split(".")[0] in {"5", "6", "7"}
    sonarr = connect(live, "sonarr")
    assert sonarr["app"] == "sonarr" and sonarr["version"].startswith("4.")
    saved = live.browser.get("/api/arr").json()
    assert ENV["TL_ARR_RADARR_KEY"] not in json.dumps(saved)  # a key is never shown again
    # US 26: the keys live with the other credentials, never in the connection file.
    kept = (live.setup.path.parent / "arr-connections.json").read_text()
    assert ENV["TL_ARR_RADARR_KEY"] not in kept and ENV["TL_ARR_SONARR_KEY"] not in kept


def test_a_key_of_another_app_or_a_wrong_key_is_refused(live):
    wrong = live.browser.post(
        "/api/arr/sonarr/connect",
        json={"url": ENV["TL_ARR_RADARR"], "api_key": ENV["TL_ARR_RADARR_KEY"]},
    )
    assert wrong.status_code >= 400 and "Sonarr" in wrong.text
    bad = live.browser.post(
        "/api/arr/radarr/connect", json={"url": ENV["TL_ARR_RADARR"], "api_key": "0" * 32}
    )
    assert bad.status_code >= 400 and "0" * 32 not in bad.text


# -- Radarr ------------------------------------------------------------------------------------


def restore(app: str) -> None:
    """A test that changed or stopped a real app puts its seeded state back."""
    base = Path(ENV["TL_ARR_DATA"])
    sandbox.reset(base, [app])
    sandbox.up(base, [app])
    sandbox.seed(base, [app])
    for name, value in sandbox.env(base).items():  # a new container has a new address and key
        ENV[name] = os.environ[name] = value


def movies(w) -> Path:  # noqa: ANN001
    return w.base / "extdrivemovies"


def importing(w, app: str, **body) -> dict:  # noqa: ANN001
    answer = w.browser.post(f"/api/arr/{app}/import", json=body)
    assert answer.status_code == 200, answer.text
    return answer.json()


def records(w, app: str, kind: str) -> dict:  # noqa: ANN001
    with w.follows.lock:
        return {
            r["source_id"]: dict(r)
            for r in w.follows.db.execute(
                "SELECT * FROM arr_record WHERE source=? AND kind=?", (app, kind)
            )
        }


def test_connecting_reading_and_a_dry_run_send_nothing_but_gets(live):
    """US 4: the old app's database and command history are the same before and after."""
    watches = {a: Watch(live.base, a) for a in ("radarr", "sonarr")}
    before = {a: w.digest() for a, w in watches.items()}
    for app in ("radarr", "sonarr"):
        connect(live, app)
        answer = live.browser.post(f"/api/arr/{app}/preview")
        assert answer.status_code == 200, answer.text
    importing(live, "radarr")
    importing(live, "sonarr")
    assert {m for m, _ in live.router.seen} == {"GET"}, live.router.seen
    assert {a: w.digest() for a, w in watches.items()} == before
    assert {a: w.commands_since() for a, w in watches.items()} == {"radarr": [], "sonarr": []}


def test_the_dry_run_counts_what_is_gained_and_why_on_the_real_topology(live):
    """US 5-9, 11: roots mapped and proven (hardlink, alias, copy), counts with reasons."""
    connect(live, "radarr")
    result = live.browser.post("/api/arr/radarr/preview").json()
    proofs = {r["source"]: r["proof"]["relationship"] for r in result["roots"] if r["proof"]}
    assert proofs == {
        "/data/extdrivemovies/Movies": "hardlink",
        "/data/extdrive/Kids animes": "independent_copy",
        "/data/extdrivemovies/Documentaries": "docker_path_alias",
    }
    local = {r["source"]: r["local"] for r in result["roots"]}
    assert local["/data/extdrivemovies/Movies"] == str(movies(live) / "Movies")
    kinds = {(r["kind"], b, r["reason"]) for b, rs in result["records"].items() for r in rs}
    assert ("movie", "imported", "verified_path") in kinds
    assert ("movie", "skipped", "no_file") in kinds
    assert result["counts"]["conflicted"] == 0


# What each app's import must give on the seeded topology: records by kind and a path its guard
# refuses while the app is not taken over.
JOURNEY = {
    "radarr": (
        ("movie", {"The Matrix", "Inception", "Pulp Fiction", "Dune"}),
        "extdrivemovies/Movies/The Matrix (1)",
    ),
    "sonarr": (
        ("series", {"Breaking Bad", "Better Call Saul", "The Wire", "Severance"}),
        "extdrive/TV Shows/The Wire (5)",
    ),
}


def connected(w, app: str):  # noqa: ANN001, ANN201
    connect(w, app)
    w.clock_now = [1_000.0]
    w.importer.clock = lambda: w.clock_now[0]
    return w


@pytest.mark.parametrize("app", sorted(JOURNEY))
def test_the_import_is_one_click_idempotent_and_rolls_back(live, app):
    """US 10, 13, 14, 23, 24: a clean setup needs one click; a re-run changes nothing; a
    rollback removes what the run wrote."""
    connected(live, app)
    first = importing(live, app)
    assert first["status"] == "waiting" and first["source"] == app
    (kind, titles), _ = JOURNEY[app]
    imported = records(live, app, kind)
    assert {r["title"] for r in imported.values()} == titles, first["reasons"]
    again = importing(live, app)
    assert again["run_id"] != first["run_id"]
    assert again["records"]["created"] == 0 and again["records"]["updated"] == 0, again["records"]
    gone = live.browser.post(f"/api/arr/{app}/import/{first['run_id']}/rollback")
    assert gone.status_code == 200, gone.text
    assert records(live, app, kind) == {}


@pytest.mark.parametrize("app", sorted(JOURNEY))
def test_each_title_keeps_the_library_its_root_folder_put_it_in(live, app):
    """US 14: the library of a title is its root folder, even when three share a download folder."""
    connected(live, app)
    importing(live, app)
    found = records(live, app, "series" if app == "sonarr" else "movie")
    libraries = {r["title"]: Path(r["library"]).relative_to(live.base) for r in found.values()}
    if app == "sonarr":
        assert libraries["Breaking Bad"] == Path("extdrive/Kids TV Show")
        assert libraries["Better Call Saul"] == Path("extdrive/Manga animes")
        assert libraries["The Wire"] == Path("extdrive/TV Shows")
    else:
        assert libraries["The Matrix"] == Path("extdrivemovies/Movies")
        assert libraries["Inception"] == Path("extdrive/Kids animes")
        assert libraries["Pulp Fiction"] == Path("extdrivemovies/Documentaries")


@pytest.mark.parametrize("app", sorted(JOURNEY))
def test_nothing_acts_on_the_old_apps_folders_until_it_is_stopped_or_silenced(live, app):
    """US 19-21: the guard names the owner; the confirmed write is the only write and it is the
    download client disable; ownership then flips."""
    connected(live, app)
    importing(live, app)
    folder = live.base / JOURNEY[app][1]
    assert app.title() in (live.storage.owner_of(folder) or "")
    watch = Watch(live.base, app)
    before = watch.digest()
    live.router.seen.clear()
    done = importing(live, app, confirm_disable_clients=True)
    try:
        assert done["status"] == "taken_over" and done["takeover"]["how"] == "confirmed"
        assert [m for m, _ in live.router.seen if m != "GET"] == ["PUT"]
        assert live.storage.owner_of(folder) is None
        assert watch.digest() != before and watch.commands_since() == []
        sandbox_client = sqlite3.connect(
            f"file:{live.base / 'config' / app / (app + '.db')}?mode=ro", uri=True
        )
        enabled = sandbox_client.execute("SELECT Enable FROM DownloadClients").fetchall()
        sandbox_client.close()
        assert enabled == [(0,)]
    finally:
        restore(app)


def test_a_library_file_that_is_a_hardlink_of_a_seeding_torrent_is_seeded(live):
    """US 7, 34: what the real Radarr hardlinked is Seeded; its real copy is not; a file the
    torrent itself holds is Seeded without being a hardlink."""
    from dataclasses import replace

    torrents = [
        replace(t, save_path=Path(str(t.save_path).replace("/client/", f"{live.base}/", 1)))
        for t in live.transmission.torrents(with_files=True)
        if "tl-arr-live" in t.tags
    ]
    folders = [
        live.base / "extdrivemovies" / "Movies",
        live.base / "extdrive" / "Kids animes",
        live.base / "extdrivemovies" / "Documentaries",
    ]
    entries = build_library([LibraryFolder(f) for f in folders], torrents)
    found = {next(p for p in e.item.path.parts if " (" in p).split(" (")[0]: e for e in entries}
    assert found["The Matrix"].state == ItemState.SEEDED and found["The Matrix"].hardlinked
    assert found["Inception"].state == ItemState.ORPHAN and not found["Inception"].hardlinked
    assert found["Pulp Fiction"].state == ItemState.SEEDED


def test_radarr_exclusions_switches_naming_snapshot_and_queue_come_across(live):
    """US 15-18, 27, 30: exclusions become marks, Radarr's settings tick the switches, naming
    becomes the library template, a snapshot is kept, the pending download is adopted."""
    connected(live, "radarr")
    result = importing(live, "radarr")
    assert live.importer.never_proposed("872585") and not live.importer.never_proposed("603")
    settings = live.follows.settings()
    assert settings["auto"] and settings["retry"] and settings["keep_library"]
    assert settings["daily_gb"] >= 1_000_000 and settings["daily_torrents"] == 1000
    assert settings["reserve_gb"] >= 1
    assert live.storage.link_into_library() is True  # copyUsingHardlinks is on
    template = live.storage.templates()[str(live.base / "extdrivemovies" / "Movies")]["film"]
    assert (
        template == "{Movie Title} ({Release Year})/{Movie Title} ({Release Year}) {Quality Full}"
    )
    snapshot = live.importer.dir / result["run_id"] / "snapshot.json"
    assert snapshot.exists()
    assert ENV["TL_ARR_RADARR_KEY"] not in snapshot.read_text()
    assert [p["name"] for p in json.loads(snapshot.read_text())["profiles"]][:2] == ["Any", "SD"]
    with live.follows.lock:
        adopted = [dict(r) for r in live.follows.db.execute("SELECT * FROM arr_adoption")]
    assert [a["title"] for a in adopted] == ["Dune.2021.1080p.BluRay"]
    assert Path(adopted[0]["folder"]) == live.base / "extdrivemovies" / "pending-radarr"


def test_sonarr_identity_conflicts_and_unsupported_series_are_listed_with_reasons(live):
    """US 9, 12, 28, 29: untranslatable series Conflicted, daily series unsupported, TVDB kept."""
    connected(live, "sonarr")
    # No TMDb answer for the unknown TVDB id (the router returns an empty find): Conflicted.
    result = importing(live, "sonarr")
    assert set(result["reasons"]["conflicted"]) == {"untranslated_tvdb_id"}  # series and season
    assert set(result["reasons"]["unsupported"]) == {"daily_series"}
    found = {
        r["title"]: json.loads(r["evidence"]) for r in records(live, "sonarr", "series").values()
    }
    assert found["Breaking Bad"]["ids"] == {"tmdb": "82189", "tvdb": "81189"}
    assert "Obscure Show" not in found and "The Daily Show" not in found
    # US 13, 16, 44: the monitored series are followed by season; the naming is the template.
    followed = {f["tmdb"]: f for f in live.browser.get("/api/follows/series").json()["follows"]}
    assert set(followed) == {"82189", "274181", "80126", "95396"}, set(followed)
    assert followed["95396"]["seasons"] == [1]  # Severance, wanted
    assert result["reasons"]["imported"].get("naming_template") == 1, result["reasons"]
    library = str(live.base / "extdrive" / "TV Shows")
    assert live.storage.templates()[library]["series"].startswith("{Series Title}/Season"), (
        live.storage.templates()
    )


def test_radarr_stopping_ends_its_ownership_after_three_missed_probes(live):
    """US 19, 20: a stopped container stops guarding its folders."""
    connected(live, "radarr")
    importing(live, "radarr")
    folder = live.base / JOURNEY["radarr"][1]
    assert "Radarr" in (live.storage.owner_of(folder) or "")
    subprocess.run(["docker", "stop", "tlbl-radarr"], check=True, capture_output=True)
    try:
        for _ in range(STOPPED_AFTER):
            live.clock_now[0] += PROBE_EVERY
            live.importer.watch()
        assert live.storage.owner_of(folder) is None
        status = live.browser.get("/api/arr/radarr/import").json()
        assert status["status"] == "taken_over" and status["takeover"]["how"] == "stopped"
    finally:
        restore("radarr")
