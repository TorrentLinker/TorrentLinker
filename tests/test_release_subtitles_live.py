"""L15: play, extract and find captions without changing any file in the native torrent."""

import base64
import hashlib
import json
import time
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.release_members import local_service
from tests.test_release_live import ENV, LIVE, digest, sandbox, torrents, until
from tests.test_release_media_navigation_live import navigation_page
from tests.test_release_sandbox import load
from tests.test_release_upgrade_live import app_boot

pytestmark = pytest.mark.skipif(not LIVE, reason="requires the isolated release sandbox")


def test_player_extraction_provider_files_and_native_piece_check(tmp_path):
    case = Path(ENV["TL_REL_DATA"]).resolve() / "scenarios" / (tmp_path.parent.name + "-captions")
    case.mkdir()
    proof = Path(ENV["TL_REL_EVIDENCE"]) / "subtitles" / case.name
    proof.mkdir(parents=True)
    spec = json.loads(sandbox.run("docker", "network", "inspect", sandbox.NETWORK))[0]
    assert spec["Internal"] and spec["Labels"]["tl.throwaway"] == "release-beta52"
    sandbox.prepare(case)
    sandbox.make_pki(case / "pki", subtitles=True)
    folder = case / "data/Movies/Harbour Signals (2024)"
    video = sandbox.release_media.video(
        folder / "Harbour Signals (2024).mkv", seconds=8, subtitles=("srt", "ass")
    )
    original = digest(video)
    blob, infohash = sandbox.release_media.make_torrent(
        folder, "http://tlrel-l15-tracker:6969/announce", private=True
    )
    fixture = load("release_subtitle_catalogue")
    with ExitStack() as stack:
        stack.enter_context(local_service(case, "tracker", prefix="l15"))
        native = stack.enter_context(local_service(case, "transmission", prefix="l15"))
        service = stack.enter_context(
            local_service(case, "catalogue", prefix="l15", subtitles=True)
        )
        owner, url, image = stack.enter_context(
            app_boot(
                case, sandbox.IMAGE, role="l15-tl", hosts={host: service for host in fixture.HOSTS}
            )
        )
        added = sandbox.rpc(
            native,
            "torrent-add",
            metainfo=base64.b64encode(blob).decode(),
            **{"download-dir": "/downloads/Movies", "paused": False},
        )
        assert added["arguments"]["torrent-added"]["hashString"] == infohash

        def verified():
            return any(
                r["hashString"] == infohash
                and r["status"] == 6
                and r["haveValid"] == video.stat().st_size
                and r["percentDone"] == 1
                for r in torrents(native, "status", "haveValid", "percentDone")
            )

        until(verified, "Transmission did not verify the generated original")
        owner.post(
            "/api/setup/client",
            {"client": "transmission", "host": "http://tlrel-l15-transmission:9091"},
        )
        owner.post(
            "/api/setup/folder",
            {"purpose": "library", "local": "/data/Movies", "kind": "movie", "depth": 3},
        )
        assert (
            owner.job(owner.post("/api/media/scan", {"client_id": "default"})["id"])["status"]
            == "completed"
        )
        [item] = owner.get(
            "/api/media", params={"client_id": "default", "kind": "video", "view": "films"}
        )["rows"]
        item_url = "/api/media/items/" + item["id"]
        assert {t["language"] for t in item["subtitles"]} == {"fr", "en"}
        with navigation_page(url) as (page, _streams):
            panel = page.frame_locator("#media-frame")
            panel.locator(".media-row-card").filter(has_text=item["title"]).first.click()
            panel.locator(".media-feature-actions .media-primary").click()
            page.wait_for_function(
                """() => [...document.querySelectorAll('#media-video track')].filter(
                t=>t.src.includes('/subtitles/embedded-')).length===2""",
                timeout=20000,
            )
            tracks = page.locator("#media-video track").evaluate_all(
                "(nodes)=>nodes.map(n=>n.srclang)"
            )
            assert {"en", "fr"} <= set(tracks)
        written = []
        for i in range(2):
            data = owner.post(
                item_url + f"/embedded-subtitles/{i}/extract", {"client_id": "default"}
            )
            assert Path(data["path"]).name == data["path"]
            p = folder / data["path"]
            assert p.parent == folder and p.suffix == ".srt" and "-->" in p.read_text()
            written.append(p.name)
        for provider, lang in (("opensubtitles", "es"), ("subdl", "it")):
            owner.post(
                "/api/subtitles/settings",
                {
                    "providers": [provider],
                    "disabled": [
                        n
                        for n in ("opensubtitles", "subdl", "podnapisi", "gestdown")
                        if n != provider
                    ],
                    "languages": [lang],
                    "opensubtitles_api_key": fixture.OPEN_KEY,
                    "opensubtitles_username": fixture.USER,
                    "opensubtitles_password": fixture.PASS,
                    "subdl_api_key": fixture.SUBDL_KEY,
                },
            )
            result = owner.post(item_url + "/subtitles/search", {"client_id": "default"})
            assert not result["errors"] and not result["missing"], result
            [found] = result["added"]
            assert found["language"] == lang and found["provider"] == provider
            assert Path(found["file"]).name == found["file"]
            p = folder / found["file"]
            assert p.parent == folder and p.read_text().strip() == fixture.SRT.decode().strip()
            written.append(p.name)
        assert sandbox.rpc(native, "torrent-stop", ids=[infohash])["result"] == "success"
        until(
            lambda: all(r["status"] == 0 for r in torrents(native, "status")),
            "Native torrent did not stop",
        )
        assert sandbox.rpc(native, "torrent-verify", ids=[infohash])["result"] == "success"
        assert sandbox.rpc(native, "torrent-start", ids=[infohash])["result"] == "success"
        until(verified, "The client found a bad original torrent piece after writing sidecars")
        [pieces] = torrents(native, "pieces", "pieceCount")
        checked = sum(b.bit_count() for b in base64.b64decode(pieces["pieces"]))
        assert checked == pieces["pieceCount"] and checked > 0
        assert digest(video) == original
        logs = [
            json.loads(line)
            for line in (case / "catalogue/tmdb-http.jsonl").read_text().splitlines()
        ]
        expected = {
            "opensubtitles.search",
            "opensubtitles.login",
            "opensubtitles.download",
            "opensubtitles.file",
            "subdl.search",
            "subdl.file",
        }
        assert {entry["route"] for entry in logs} == expected
        assert all(entry["status"] == 200 for entry in logs)
        (proof / "captions.json").write_text(
            json.dumps(
                {
                    "image": image,
                    "native_sha256": original,
                    "hash": infohash,
                    "original_bytes": video.stat().st_size,
                    "verified_pieces": checked,
                    "player_languages": tracks,
                    "sidecars": written,
                    "routes": sorted(expected),
                },
                indent=2,
            )
        )


@pytest.mark.parametrize("provider", ["podnapisi", "gestdown"])
def test_keyless_source_through_release_proxy(provider):
    from torrentlinker import net
    from torrentlinker.subtitle_providers import Gestdown, Podnapisi
    from torrentlinker.subtitle_search import Want

    root = Path(ENV["TL_REL_EVIDENCE"]) / "subtitles/keyless"
    root.mkdir(exist_ok=True, parents=True)
    receipt = root / (provider + ".json")
    # Successful upstream downloads are limited to one per provider for this rehearsal.
    if receipt.exists():
        saved = json.loads(receipt.read_text())
        if saved.get("status") == "downloaded":
            assert saved["bytes"] > 0 and len(saved["sha256"]) == 64
            return
    config = SimpleNamespace(config=lambda: {"urls": {}})
    adapter = (Podnapisi if provider == "podnapisi" else Gestdown)(config)
    want = (
        Want(root / "sample.mkv", "Nosferatu", "1922")
        if provider == "podnapisi"
        else Want(root / "sample.mkv", "Doctor Who", "2005", 1, 1, "57243")
    )
    start = time.time()
    host = {"podnapisi": "www.podnapisi.net", "gestdown": "api.gestdown.info"}[provider]

    def connections():
        return [
            {key: row[key] for key in ("host", "method", "status", "result")}
            for row in sandbox.proxy_log()
            if float(row["time"]) >= start and row["host"] == host
        ]

    net.configure(ENV["TL_REL_PROXY"])
    try:
        found = adapter.find(want, "en")
        assert found, "The provider returned no subtitles for the fixture query"
        # Claim before fetching so an interrupted download cannot consume a second allowance.
        marker = root / (provider + ".download-started")
        with marker.open("x") as f:
            f.write(found[0].identifier)
        data = adapter.fetch(found[0])
        assert b"-->" in data.lstrip(b"\xef\xbb\xbf") and len(data) > 30
        receipt.write_text(
            json.dumps(
                {
                    "provider": provider,
                    "status": "downloaded",
                    "bytes": len(data),
                    "proxy": connections(),
                    "sha256": hashlib.sha256(data).hexdigest(),
                }
            )
        )
    except Exception as error:
        receipt.write_text(
            json.dumps(
                {
                    "provider": provider,
                    "status": "unavailable",
                    "error": str(error)[:250],
                    "proxy": connections(),
                }
            )
        )
        raise
    finally:
        net.configure(None)
