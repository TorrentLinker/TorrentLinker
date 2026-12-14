"""#290: the Sonarr/Radarr import maps Usenet downloads instead of marking them Unsupported, and an
adopted Usenet download completes into its library as the torrent ones do. Radarr is the fake of
tests/test_arr_import.py, SABnzbd a local stub server; nothing reaches a real client."""

# ruff: noqa: F811
from __future__ import annotations

import httpx
import pytest

from tests.fake_usenet import FakeSabnzbd
from tests.test_arr_adopt_rollback import take_over
from tests.test_arr_import import FURIOSA, SIZE, radarr, run  # noqa: F401
from tests.test_follows import world  # noqa: F401
from torrentlinker import net
from torrentlinker.usenet import UsenetClientSettings, UsenetKind

NAME = "Furiosa.2024.1080p.WEB-GRP"
NZO = "SABnzbd_nzo_abc"


class Split(httpx.BaseTransport):
    def __init__(self, other):
        self.other, self.real = other, httpx.HTTPTransport()

    def handle_request(self, request):
        return (self.real if request.url.host == "127.0.0.1" else self.other).handle_request(
            request
        )


@pytest.fixture
def sab():
    server = FakeSabnzbd()
    yield server
    server.close()


@pytest.fixture
def usenet(radarr, sab, monkeypatch):
    previous = net.client()
    monkeypatch.setattr(
        net, "client", lambda **kw: httpx.Client(transport=Split(previous._transport))
    )
    complete = radarr.tmp / "complete"
    complete.mkdir()
    from torrentlinker.domain import PathMapping

    radarr.setup.settings.usenet_clients.append(
        UsenetClientSettings(
            "sab1", "SAB", UsenetKind.SABNZBD, sab.url,
            path_mappings=[PathMapping(str(complete), "/downloads/complete")],
        )
    )  # fmt: skip
    radarr.setup.secrets.update({"usenet-sab1-api-key": sab.KEY})
    radarr.radarr.resources["queue"].append(
        {"id": 7, "movieId": 2, "title": NAME, "protocol": "usenet", "downloadId": NZO,
         "size": 200, "sizeleft": 120, "downloadClient": "SABnzbd"}
    )  # fmt: skip
    radarr.sab, radarr.complete = sab, complete
    return radarr


def finish(w):
    folder = w.complete / NAME
    folder.mkdir()
    (folder / f"{NAME}.mkv").write_bytes(b"f" * SIZE)
    w.sab.queue = []
    w.sab.history = [
        {"nzo_id": NZO, "name": NAME, "status": "Completed", "bytes": SIZE,
         "storage": f"/downloads/complete/{NAME}"}
    ]  # fmt: skip


def test_usenet_queue_rows_and_clients_are_no_longer_unsupported(usenet):
    shown = usenet.browser.post("/api/arr/radarr/preview").json()
    assert shown["counts"]["unsupported"] == 0
    usenet_rows = [r for b in shown["records"].values() for r in b if r["reason"] == "usenet"]
    assert usenet_rows == []
    clients = [
        (b, r["reason"]) for b, rs in shown["records"].items() for r in rs
        if r["kind"] == "downloadclient" and r["title"] == "Usenet"
    ]  # fmt: skip
    assert clients == [("imported", "usenet_client")]  # a Usenet client is connected


def test_without_a_usenet_client_the_source_client_asks_to_connect_one(radarr):
    shown = radarr.browser.post("/api/arr/radarr/preview").json()
    clients = [
        (b, r["reason"]) for b, rs in shown["records"].items() for r in rs
        if r["kind"] == "downloadclient" and r["title"] == "Usenet"
    ]  # fmt: skip
    assert clients == [("skipped", "connect_usenet_client")]


def test_a_downloading_nzb_is_adopted_with_its_progress_from_the_client(usenet):
    usenet.sab.queue = [
        {"nzo_id": NZO, "filename": NAME, "status": "Downloading", "percentage": "40", "mb": "200"}
    ]
    entry = {
        a["release"]: a for a in usenet.browser.post("/api/arr/radarr/preview").json()["adoption"]
    }[NAME]
    assert entry["follow"] is True and entry["range"] is True and entry["reason"] == "adopted"
    assert entry["progress"] == 40 and entry["folder"] in (None, "")


def test_an_adopted_nzb_completes_after_the_takeover_into_its_library(usenet):
    finish(usenet)
    [adopted] = [a for a in run(usenet)["adopted"] if a["release"] == NAME]
    assert adopted["range"] is True and adopted["follow"] is True and adopted["progress"] == 100
    assert adopted["folder"] == str(usenet.complete)
    ranged: list[list[dict]] = []
    usenet.app.state.auto_tidy.enqueue = lambda label, actor, rows: ranged.append(rows)
    clock = usenet.clock_now
    clock[0] += 120
    usenet.importer.watch()
    assert ranged == []  # Radarr still owns it
    take_over(usenet)
    clock[0] += 120
    usenet.importer.watch()
    [[row]] = ranged
    assert row["top"] == str(usenet.complete / NAME)
    assert row["keep"] == str(usenet.films)  # the title's library
    clock[0] += 120
    usenet.importer.watch()
    assert len(ranged) == 1  # once


def test_an_nzb_still_downloading_is_not_ranged(usenet):
    usenet.sab.queue = [
        {"nzo_id": NZO, "filename": NAME, "status": "Downloading", "percentage": "10", "mb": "200"}
    ]
    run(usenet)
    take_over(usenet)
    ranged: list[list[dict]] = []
    usenet.app.state.auto_tidy.enqueue = lambda label, actor, rows: ranged.append(rows)
    usenet.clock_now[0] += 120
    usenet.importer.watch()
    assert ranged == [] and FURIOSA


@pytest.mark.parametrize(
    "source_id,native_id",
    [(NZO, NZO), ("9D9F0B1C-11A1-46CC-9CF1-50CB13DC4ABB", "9d9f0b1c-11a1-46cc-9cf1-50cb13dc4abb")],
)
def test_import_finds_only_the_requested_archived_sab_job(usenet, source_id, native_id):
    from contextlib import closing

    from torrentlinker.usenet import SabnzbdApi

    finish(usenet)
    usenet.sab.archive, usenet.sab.history = usenet.sab.history, []
    usenet.sab.archive[0]["nzo_id"] = native_id
    queue = usenet.radarr.resources["queue"]
    sab_job = next(r for r in queue if r["downloadId"] == NZO)
    sab_job["downloadId"] = source_id
    for number, (protocol, identifier) in enumerate(
        (("torrent", "a" * 40), ("torrent", "b" * 64), ("usenet", "942")), 100
    ):
        queue.append(
            {
                **sab_job,
                "id": number,
                "title": "Other source",
                "protocol": protocol,
                "downloadId": identifier,
            }
        )
    with closing(SabnzbdApi(usenet.sab.url, api_key=usenet.sab.KEY)) as sab:
        assert not sab.jobs()
    shown = usenet.browser.post("/api/arr/radarr/preview").json()
    row = next(item for item in shown["adoption"] if item["release"] == NAME)
    assert row["reason"] == "adopted" and row["progress"] == 100
    queries = [r for r in usenet.sab.requests if r.get("archive") == "1"]
    assert queries and {i for q in queries for i in q["nzo_ids"].split(",")} == {native_id}
    assert all(r["limit"] == "1" for r in queries)
