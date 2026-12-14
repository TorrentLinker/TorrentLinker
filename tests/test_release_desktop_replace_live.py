"""L17: a new Linux desktop process finishes a queued replacement using its saved profile."""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
from contextlib import ExitStack
from pathlib import Path

import pytest

from tests.test_release_c411_live import films, path_info, release_to_peer, role
from tests.test_release_completion_live import completed, start_seeding
from tests.test_release_indexers_live import record
from tests.test_release_live import ENV, LIVE, digest, sandbox, torrents, until
from tests.test_release_sandbox import load
from tests.test_release_sonarr_live import complete_hashes
from torrentlinker.file_storage import TRASH_NAME

pytestmark = pytest.mark.skipif(not LIVE, reason="requires the isolated native release sandbox")


def desktop_process(phase, document):
    """Run a separate Qt application each time. Its credentials and HTTP routes are case-local."""
    import keyring
    from PySide6.QtCore import QTimer
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication

    from tests.conftest import MemoryKeyring
    from tests.file_features import FILES_ON
    from torrentlinker import c411_replacements, library_replace
    from torrentlinker.agent import desktop
    from torrentlinker.config import Settings, TransmissionSettings
    from torrentlinker.credentials import set_secret
    from torrentlinker.domain import LibraryFolder, PathMapping, TorrentClient
    from torrentlinker.gui.main_window import MainWindow
    from torrentlinker.store import Store

    cfg = json.loads(document.read_text())
    case = document.parent
    data = case / "data"
    proof = Path(cfg["proof"])
    profile = case / "desktop"
    profile.mkdir(exist_ok=True)
    path = profile / "settings.json"
    old, new = cfg["old"], cfg["new"]
    old_file = data / "complete" / old["name"] / old["files"][0]
    old_link = data / "Movies" / "Nosferatu (1922)" / old["files"][0]
    catalogue = load("release_c411")
    resolve = socket.getaddrinfo

    def case_address(host, *args, **kwargs):
        if host == "c411.org":
            host = cfg["catalogue_ip"]
        if host not in ("127.0.0.1", "localhost", "::1", cfg["catalogue_ip"], cfg["client_ip"]):
            raise OSError("Outside the desktop release fixture")
        return resolve(host, *args, **kwargs)

    def poll(read, message, seconds=45):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            if value := read():
                return value
            QTest.qWait(100)
        raise AssertionError(message)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(socket, "getaddrinfo", case_address)
        patch.setenv("SSL_CERT_FILE", str(case / "pki/ca.pem"))
        patch.setenv("NO_PROXY", "*")
        keyring.set_keyring(MemoryKeyring())
        set_secret("indexer-api-key", catalogue.API_KEY)
        # Only the clock interval changes; the native host's background loop performs every tick.
        patch.setattr(library_replace, "FOLLOW_SECONDS", 1.0)
        server = desktop.DesktopServer

        class CaseServer(server):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, port=0, **kwargs)

            def make_app(self, password=None):
                return super().make_app(password=ENV["TL_REL_PASSWORD"])

        patch.setattr(desktop, "DesktopServer", CaseServer)
        if phase == "confirm":
            settings = Settings(
                language="fr",
                client=TorrentClient.TRANSMISSION,
                transmission=TransmissionSettings(host=f"http://{cfg['client_ip']}:9091"),
                library_folders=[LibraryFolder(data / "Movies")],
                path_mappings=[PathMapping(str(data), "/downloads")],
                feature_choices=FILES_ON,
            )
            settings.ensure_profiles()
            settings.save(path)
        settings = Settings.load(path)
        store = Store(profile / "state.db")
        if phase == "confirm" and cfg["entry"] == "qt":
            notice = c411_replacements.parse(cfg["notice"])
            assert notice and notice["infohash"] == old["infohash"]
            store.save_c411_notifications(catalogue.ACCOUNT, time.time(), [notice])

        app = QApplication([])
        app.setOrganizationName("TorrentLinkerRelease")
        app.setApplicationName("TorrentLinker")
        window = MainWindow(settings, path, store)
        window.resize(1280, 960)
        window.show()

        def run_state():
            import sqlite3
            from contextlib import closing

            journal = (profile / "replacements.sqlite").as_uri() + "?mode=ro"
            with closing(sqlite3.connect(journal, uri=True)) as db:
                row = db.execute(
                    "SELECT state,error FROM replacement WHERE new_hash=?", (new["infohash"],)
                ).fetchone()
            outcomes = store.c411_replacement_outcomes(catalogue.ACCOUNT)
            assert all(
                o["outcome"] not in {"failed", "replace-failed", "replace-uncertain"}
                for o in outcomes.values()
            ), outcomes
            if row:
                assert row[0] not in {"failed", "cancelled"}, row
                return row[0]
            return None

        def click(selector):
            def attempt():
                result = []
                expr = """(s => {
                    const e = document.querySelector(s);
                    if (!e || e.disabled || !e.getClientRects().length) return false;
                    e.click(); return true;
                })"""
                window.torrents_tab.web.page().runJavaScript(
                    expr + "(" + json.dumps(selector) + ")", result.append
                )
                poll(lambda: result, "The native Torrents panel did not respond", 8)
                return result[0]

            poll(attempt, f"Native control unavailable: {selector}")

        try:
            if phase == "confirm":
                window.assistant_service()
                rt = window.agent_runtime
                swaps = rt.service.torrents_workspace.swaps
                swaps.storage.pair_names(old_file, old_link)
                swaps.storage.pair_names(old_file.parent, old_link.parent)
                if cfg["entry"] == "qt":
                    window.tabs.setCurrentWidget(window.torrents_tab)
                    click("#tab-repl")
                    click("[data-repl-replace]")
                    assert window.torrents_tab.grab().save(str(proof / "confirmer-qt.png"))
                    click("#repl-ok")
                else:
                    from tests.test_release_live import Owner

                    owner = Owner(rt.url.removesuffix("/mcp/"))
                    try:
                        result = owner.post(
                            "/api/media/replacements",
                            {
                                "client_id": "default",
                                "film": "Nosferatu (1922)",
                                "old_hash": old["infohash"],
                                "new_hash": new["infohash"],
                                "old_paths": [str(old_link)],
                                "new_size": new["size"],
                                "replace": True,
                                "wait": True,
                            },
                        )
                        assert result["id"]
                    finally:
                        owner.http.close()
                poll(
                    lambda: run_state() == "downloading", "Desktop did not journal the replacement"
                )
                assert old_file.samefile(old_link)
            else:
                assert library_replace.Replacements.interrupted(profile)
                assert window.agent_runtime is None
                window.start_saved_agent_access()
                assert window.agent_runtime and window.agent_runtime.app
                poll(
                    lambda: run_state() == "seeding-out",
                    "Relaunched desktop did not publish the library file",
                )
                (case / "published").touch()
                poll(
                    lambda: run_state() == "done",
                    "Relaunched desktop did not retire the release",
                    300,
                )
                if cfg["entry"] == "qt":
                    window.tabs.setCurrentWidget(window.torrents_tab)
                    click("#tab-repl")

                    def swapped():
                        result = []
                        window.torrents_tab.web.page().runJavaScript(
                            "document.body.innerText.includes('Fichiers échangés')", result.append
                        )
                        poll(lambda: result, "Native state not readable", 5)
                        return result[0]

                    poll(swapped, "Native row did not show the completed replacement")
                    assert window.torrents_tab.grab().save(
                        str(proof / "remplacement-termine-qt.png")
                    )
            record(proof, phase, {"pid": os.getpid(), "state": run_state(), "entry": cfg["entry"]})
        finally:
            window.close()
            QTimer.singleShot(0, app.quit)
            app.exec()


@pytest.mark.parametrize("entry", ["qt", "http"])
def test_linux_desktop_restarts_a_library_replacement(entry, tmp_path):
    checks = load("release_completion_client")
    catalogue = load("release_c411")
    base = Path(ENV["TL_REL_DATA"]).resolve()
    case = base / "scenarios" / (tmp_path.parent.name + "-desktop-" + entry)
    case.mkdir()
    proof = Path(ENV["TL_REL_EVIDENCE"]) / "desktop-replace" / case.name
    proof.mkdir(parents=True)
    network = json.loads(sandbox.run("docker", "network", "inspect", sandbox.NETWORK))[0]
    assert network["Internal"] and network["Labels"]["tl.throwaway"] == "release-beta52"
    sandbox.prepare(case)
    old, new = films(case)
    notices = catalogue.prepare(case, old, new)
    h, k = old["infohash"], new["infohash"]
    old_file = case / "data/complete" / old["name"] / old["files"][0]
    new_file = case / "data/complete" / new["name"] / new["files"][0]
    library = case / "data/Movies/Nosferatu (1922)"
    library.mkdir(parents=True)
    old_link = library / old["files"][0]
    other = sandbox.release_media.video(library / "Archive edition.mkv", hue=17)
    other_before = path_info(other, case / "data")
    with ExitStack() as stack:
        tracker = stack.enter_context(role(case, "tracker", "l20-tracker", checks))
        c411_ip = stack.enter_context(role(case, "c411", "l17-c411", checks))
        seed = stack.enter_context(role(case, "seeder", "l17-seeder", checks, tracker))
        native = stack.enter_context(
            checks.client(
                case, "transmission", role="l20-desktop-transmission", tracker_host=tracker
            )
        )
        for row in (old, new):
            release_to_peer(case, seed, row)
        until(lambda: complete_hashes(seed) == {h, k}, "The case seeder did not verify both films")
        assert sandbox.rpc(seed, "torrent-stop", ids=[k])["result"] == "success"
        until(
            lambda: any(
                t["hashString"] == k and t["status"] == 0 for t in torrents(seed, "status")
            ),
            "The new swarm stayed active",
        )
        assert native.add_original(old) == h
        until(lambda: completed(native, h), "Old film did not finish in Transmission", 240)
        old_link.hardlink_to(old_file)
        assert digest(old_link) == old["sha256"]
        if entry == "http":
            # The direct HTTP entry accepts an already queued download.
            release_to_peer(case, native.host, new)
        document = case / "desktop-case.json"
        document.write_text(
            json.dumps(
                {
                    "entry": entry,
                    "proof": str(proof),
                    "catalogue_ip": c411_ip,
                    "client_ip": native.host,
                    "old": old,
                    "new": new,
                    "notice": notices[catalogue.SUPERSEDED_ID],
                }
            )
        )
        child_env = {
            **os.environ,
            "XDG_DATA_HOME": str(case / "desktop-data"),
            "XDG_CONFIG_HOME": str(case / "desktop-config"),
            "QTWEBENGINE_CHROMIUM_FLAGS": (
                '--disable-gpu --disable-dev-shm-usage --host-resolver-rules="MAP * ~NOTFOUND"'
            ),
        }
        cmd = [sys.executable, "-m", "tests.test_release_desktop_replace_live", str(document)]
        subprocess.run([*cmd, "confirm"], check=True, env=child_env, timeout=100)
        held = native.snapshot()["torrents"]
        assert held[h]["seeding"] and held[k]["pieces_have"] == held[k]["downloaded"] == 0
        assert old_file.samefile(old_link)
        if entry == "qt":
            reads = [json.loads(s) for s in (case / "c411/log/http.jsonl").read_text().splitlines()]
            assert any(
                r.get("operation") == "get" and r.get("hash") == k and r["status"] == 200
                for r in reads
            )
        assert sandbox.rpc(seed, "torrent-stop", ids=[h])["result"] == "success"
        start_seeding(seed, [k])
        until(lambda: completed(native, k), "New film did not finish with desktop closed", 240)
        assert old_file.samefile(old_link) and h in native.snapshot()["torrents"]
        assert not list(library.glob(new["files"][0]))
        with subprocess.Popen([*cmd, "resume"], env=child_env) as process:
            try:

                def published():
                    assert process.poll() is None, (
                        "Desktop exited before publishing the replacement"
                    )
                    return (case / "published").is_file()

                until(published, "No automatic replacement after desktop launch", 75)
                [new_link] = [p for p in library.glob("*.mkv") if p.samefile(new_file)]
                assert digest(new_link) == new["sha256"] and old_file.samefile(old_link)
                held = native.snapshot()["torrents"]
                assert held[h]["seeding"] and held[h]["ratio"] < 1 and held[k]["seeding"]
                record(
                    proof,
                    "verified-before-retirement",
                    {
                        "old": path_info(old_link, case / "data"),
                        "original": path_info(old_file, case / "data"),
                        "new": path_info(new_link, case / "data"),
                        "download": path_info(new_file, case / "data"),
                        "old_ratio": held[h]["ratio"],
                    },
                )
                peer_case = case / "ratio-peer"
                sandbox.prepare(peer_case)
                with role(peer_case, "transmission", "l17-ratio-peer", checks, tracker) as peer:
                    release_to_peer(case, peer, old)
                    until(
                        lambda: h in complete_hashes(peer),
                        "Ratio peer did not receive the old film",
                        240,
                    )
                    assert (
                        digest(peer_case / "data/complete" / old["name"] / old["files"][0])
                        == old["sha256"]
                    )
                    assert process.wait(timeout=100) == 0
            finally:
                if process.poll() is None:
                    process.terminate()
                    process.wait(timeout=15)
        assert (
            json.loads((proof / "confirm.json").read_text())["pid"]
            != json.loads((proof / "resume.json").read_text())["pid"]
        )
        held = native.snapshot()["torrents"]
        assert h not in held and held[k]["seeding"] and new_link.samefile(new_file)
        assert not old_file.exists() and not old_link.exists()
        assert path_info(other, case / "data") == other_before
        assert any(
            TRASH_NAME in p.parts and digest(p) == old["sha256"]
            for p in (case / "data").rglob(old["files"][0])
        )
        record(
            proof,
            "retired",
            {
                "new_link": path_info(new_link, case / "data"),
                "old_in_trash": True,
                "archive_edition": other_before,
            },
        )


if __name__ == "__main__":
    desktop_process(sys.argv[2], Path(sys.argv[1]))
