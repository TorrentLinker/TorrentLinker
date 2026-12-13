"""Replacing a superseded c411 torrent on real clients (#324). Opt-in, run locally before a
release, never in CI.

The release sandbox (`scripts/release_sandbox.py`): a Transmission holding the old release, a
Torznab indexer that serves the new release's `.torrent` by info hash (`t=get`), and a seeder for
its data, reached by their addresses on the internal network. TorrentLinker runs in this process
against that Transmission; c411 and its companion are a fake notification. Anything this process
sends outside 192.168.240.0/24 is refused. Nothing here touches any other client, c411 or the
Internet.

    export TMPDIR=build/release-beta52/tmp
    python scripts/release_sandbox.py up
    python scripts/release_sandbox.py seed
    export $(python scripts/release_sandbox.py env)
    TL_TEST_TREE=beta52 "$TL_RUN_SELECTED_DOCKER" \\
        replace-live tests/test_c411_replace_live.py

With the TL_REL_* variables unset the test is skipped. It removes what it added, data included.
"""

from __future__ import annotations

import json
import os
import shutil
import time
import uuid
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from tests.file_features import FILES_ON
from tests.test_c411_replacements import DAY, Session, deleted, iso
from tests.test_web_jobs import login
from torrentlinker import net
from torrentlinker.config import Settings
from torrentlinker.domain import PathMapping
from torrentlinker.file_storage import TRASH_NAME
from torrentlinker.transmission import TransmissionApi
from torrentlinker.web.app import create_app

ENV = {k: v for k, v in os.environ.items() if k.startswith("TL_REL_")}
NEEDED = ("TL_REL_DATA", "TL_REL_TRANSMISSION", "TL_REL_INDEXER", "TL_REL_INDEXER_KEY")
pytestmark = pytest.mark.skipif(
    not all(ENV.get(name) for name in NEEDED), reason="needs the release sandbox (TL_REL_*)"
)
OLD = "Nosferatu.1922.720p.BluRay.x264-TLREL"
NEW = "Nosferatu.1922.MULTi.1080p.BluRay.x264-TLREL"
WAIT = 120  # seconds: the files are a few dozen KiB


class Sandbox(httpx.BaseTransport):
    """Only the sandbox's own addresses are reachable."""

    def __init__(self) -> None:
        self.inner = httpx.HTTPTransport()

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        if not request.url.host.startswith("192.168.240."):
            raise httpx.ConnectError(f"refused: {request.url.host} is outside the sandbox")
        return self.inner.handle_request(request)


def until(condition, what: str, seconds: int = WAIT):  # type: ignore[no-untyped-def]
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        found = condition()
        if found:
            return found
        time.sleep(1)
    raise AssertionError(f"{what} did not happen within {seconds} s")


def test_a_superseded_torrent_is_replaced_on_a_real_transmission(tmp_path, monkeypatch):
    monkeypatch.setattr(net, "client", lambda **kw: httpx.Client(transport=Sandbox(), timeout=30))
    data = Path(ENV["TL_REL_DATA"])
    catalogue = {r["name"]: r for r in json.loads((data / "indexer/releases.json").read_text())}
    old, new = catalogue[OLD], catalogue[NEW]
    host = ENV["TL_REL_TRANSMISSION"].removeprefix("http://")
    api = TransmissionApi(host)
    assert {old["infohash"], new["infohash"]}.isdisjoint(
        {t.hash for t in api.torrents(with_files=False)}
    ), "the sandbox Transmission already holds one of the releases"
    root = data / "data"
    folder = f"replace-live-{uuid.uuid4().hex[:8]}"
    local, remote = root / "complete" / folder, f"/downloads/complete/{folder}"
    trash_before = (root / TRASH_NAME).exists()
    shutil.copytree(data / "seeder/complete" / OLD, local / OLD)
    added = []
    try:
        old_data = (data / "indexer/torrents" / f"{old['infohash']}.torrent").read_bytes()
        api.download(old_data, remote, [])
        added.append(old["infohash"])
        until(
            lambda: (t := api.torrent(old["infohash"], with_files=False)) and t.progress >= 1,
            "the old torrent's check",
        )
        api.pause(old["infohash"])  # not seeding: no Fin du partage wait (offline tests cover it)
        Settings(feature_choices=FILES_ON).save(tmp_path / "app" / "settings.json")
        app = create_app(
            tmp_path / "app", password="test-password-long", roots=(root,),
            monitor_verifications=False,
        )  # fmt: skip
        app.state.agent_service.torrents_workspace.session = Session(
            [
                [
                    deleted(
                        1, old["infohash"], torrentName=OLD,
                        replacement={"infoHash": new["infohash"], "name": NEW},
                        freeDownloadUntil=iso(time.time() + 2 * DAY),
                    )
                ]
            ]
        )  # fmt: skip
        with TestClient(app) as browser:
            login(browser)
            assert browser.post(
                "/api/setup/client",
                json={"client": "transmission", "host": ENV["TL_REL_TRANSMISSION"]},
            ).is_success
            setup = app.state.agent_service.setup
            setup.settings.path_mappings = [PathMapping(str(root), "/downloads")]
            setup.save()
            assert browser.post(
                "/api/setup/indexer",
                json={"url": ENV["TL_REL_INDEXER"] + "/api", "api_key": ENV["TL_REL_INDEXER_KEY"]},
            ).is_success

            def ask(action, **body):
                return browser.post(
                    "/api/torrents/workspace",
                    json={"action": action, "body": {"client_id": "default", **body}},
                )

            ask("replacement-refresh")
            key = "1:default"
            added.append(new["infohash"])
            state = ask("replacement-replace", id=key, confirmed=True).json()
            assert state["result"]["outcome"] == "replacing", state["result"]
            # The new torrent is at the old one's location, the old one is untouched.
            now = api.torrent(new["infohash"], with_files=False)
            assert now is not None and str(now.save_path) == remote
            assert api.torrent(old["infohash"], with_files=False) is not None
            log = (data / "indexer/http.jsonl").read_text()
            assert f"t=get&id={new['infohash']}" in log

            # It completes; only then are the files swapped and the old torrent removed.
            def swapped() -> bool:
                browser.post("/api/media/replacements/tick?client_id=default")
                return api.torrent(old["infohash"], with_files=False) is None

            until(swapped, "the swap")
            done = next(i for i in ask("replacements").json()["items"] if i["key"] == key)
            assert done["state"] == "swapped"
            finished = api.torrent(new["infohash"], with_files=False)
            assert finished is not None and finished.progress >= 1
            assert not (local / OLD).exists() and (local / NEW / f"{NEW}.mkv").exists()
            assert list(root.rglob(f"{OLD}.mkv")), "the old files are in the Corbeille"
    finally:
        for infohash in added:
            if api.torrent(infohash, with_files=False) is not None:
                api.remove(infohash, delete_files=True)
        shutil.rmtree(local, ignore_errors=True)
        if not trash_before:
            shutil.rmtree(root / TRASH_NAME, ignore_errors=True)
