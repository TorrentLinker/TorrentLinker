"""Replacing a torrent c411 superseded with its new version, once the owner confirms (#299, #324).

c411, the companion and the clients are fakes. The step order is the point: the new torrent is
fetched and sent first, the files are swapped and the old torrent removed only when it completes,
and a failure anywhere leaves the old torrent and the Library files exactly as they were."""

from __future__ import annotations

import time

import httpx
import pytest
from fastapi.testclient import TestClient

from tests.fake_qbit import FakeQbit
from tests.file_features import FILES_ON
from tests.test_agent_access import call
from tests.test_c411_replacements import DAY, NOW, Session, deleted, h, iso, superseded
from tests.test_send import release
from tests.test_web_jobs import finished, login
from torrentlinker import net
from torrentlinker.config import Settings
from torrentlinker.domain import Torrent
from torrentlinker.torrent_meta import read_torrent
from torrentlinker.web.app import create_app

OLD_NAME = "Dune.Part.Two.2024.2160p.VFF.WEB-DL.x265-LIB"
NEW_NAME = "Dune.Part.Two.2024.2160p.MULTI.WEB-DL.x265-LIB"
OLD = h("a")
KEY = "101:default"
TRASH = ".torrentlinker-trash"


class Client(FakeQbit):
    send_error: str = ""  # a client that fails while taking the torrent in
    attempts: int = 0
    log: list[str]

    def check(self):
        return "fake"

    def folder_settings(self):
        return []

    def download(self, data, save_path, tags, **options):
        self.attempts += 1
        if self.send_error:
            raise RuntimeError(self.send_error)
        return super().download(data, save_path, tags, **options)

    def remove(self, hash, *, delete_files=False):
        self.log.append(f"remove {hash[:4]} complete={self.by_hash[self.new].progress >= 1}")
        super().remove(hash, delete_files=delete_files)

    def finish(self, hash, **fields):
        self._set(hash, progress=1.0, state="uploading", **fields)


class World:
    def __init__(self, tmp_path, monkeypatch, *, fetch=200, desktop=False):
        self.root = tmp_path / "library"
        self.films = self.root / "Films"
        (self.films / OLD_NAME).mkdir(parents=True)
        self.old_file = self.films / OLD_NAME / "Dune.mkv"
        self.old_file.write_bytes(b"old" * 100)
        self.data = release(tmp_path, NEW_NAME)
        self.meta = read_torrent(self.data)
        self.new = self.meta.infohash
        self.fetched: list[str] = []
        self.fetch = fetch

        def serve(request):
            if request.url.params.get("t") == "caps":
                return httpx.Response(200, text="<caps><categories/></caps>")
            self.fetched.append(request.url.params.get("id", ""))
            if self.fetch != 200:
                return httpx.Response(self.fetch, text="down")
            return httpx.Response(200, content=self.data)

        monkeypatch.setattr(
            net, "client", lambda **kw: httpx.Client(transport=httpx.MockTransport(serve))
        )
        self.client = Client(
            by_hash={
                OLD: Torrent(
                    OLD, OLD_NAME, self.films, {f"{OLD_NAME}/Dune.mkv": 300}, progress=1.0,
                    state="stoppedUP", seeding_time=0,
                ),
            }
        )  # fmt: skip
        self.client.log = []
        self.client.new = self.new
        if desktop:  # the windowed app's own host: the same app, its loops started by the desktop
            self.app = self.desktop_app(tmp_path / "app")
        else:
            Settings(feature_choices=FILES_ON).save(tmp_path / "app" / "settings.json")
            self.app = create_app(
                tmp_path / "app", password="test-password-long", roots=(self.root,),
                connector=lambda *args: self.client, monitor_verifications=False,
            )  # fmt: skip
        self.workspace = self.app.state.agent_service.torrents_workspace
        self.workspace.session = Session(
            [
                [
                    deleted(
                        101, OLD, torrentName=OLD_NAME,
                        replacement={"infoHash": self.new, "name": self.meta.name},
                        freeDownloadUntil=iso(time.time() + 2 * DAY),
                    ),
                    superseded("s-1", h("c"), h("d")),
                ]
            ]
        )  # fmt: skip

    def desktop_app(self, directory):
        from torrentlinker.agent.desktop import DesktopServer
        from torrentlinker.credentials import set_secret
        from torrentlinker.domain import LibraryFolder
        from torrentlinker.store import Store

        directory.mkdir(parents=True, exist_ok=True)
        settings = Settings(
            feature_choices=FILES_ON, library_folders=[LibraryFolder(self.films)], language="en"
        )
        settings.indexer.url = "https://tracker.example/api"
        settings.ensure_profiles()
        settings.capture_client()
        set_secret("indexer-api-key", "k" * 20)
        self.runtime = DesktopServer(
            settings, directory / "settings.json", Store(directory / "s.db")
        )
        self.runtime.setup.connector = lambda *args: self.client
        self.runtime.setup.snapshot()  # the Library folders become the storage roots
        return self.runtime.make_app(password="test-password-long")

    def open(self, browser):
        login(browser)
        browser.post(
            "/api/setup/client", json={"client": "qbittorrent", "host": "https://b.example"}
        )
        browser.post(
            "/api/setup/indexer", json={"url": "https://tracker.example/api", "api_key": "k" * 20}
        )
        self.post(browser, "replacement-refresh", client_id="default")

    @staticmethod
    def post(browser, action, **body):
        return browser.post("/api/torrents/workspace", json={"action": action, "body": body})

    def replace(self, browser, key=KEY, **body):
        return self.post(browser, "replacement-replace", id=key, client_id="default", **body)

    def row(self, browser, key=KEY):
        state = self.post(browser, "replacements", client_id="default").json()
        return next(i for i in state["items"] if i["key"] == key)

    def tick(self, browser):
        return browser.post("/api/media/replacements/tick?client_id=default").json()


@pytest.fixture
def world(tmp_path, monkeypatch):
    return World(tmp_path, monkeypatch)


def serving(world):
    with TestClient(world.app) as browser:
        world.open(browser)
        yield browser


@pytest.fixture
def browser(world):
    yield from serving(world)


def trashed(world):
    return list(world.root.rglob("Dune.mkv"))


def test_nothing_is_fetched_or_sent_until_the_owner_confirms(world, browser):
    assert not world.replace(browser).is_success
    assert world.fetched == [] and world.client.downloads == []
    assert world.row(browser)["state"] == "open" and world.row(browser)["replaceable"] is True


def test_the_new_torrent_goes_to_the_old_ones_client_and_save_location_first(world, browser):
    state = world.replace(browser, confirmed=True).json()
    assert state["result"] == {"outcome": "replacing", "detail": ""}
    assert world.fetched == [world.new]  # by info hash, through the configured key
    assert world.client.downloads == [world.new]
    assert world.client.by_hash[world.new].save_path == world.films
    assert world.client.by_hash[world.new].state == "downloading"  # started, not stopped
    # The old torrent and its files are untouched; the row shows the download.
    assert OLD in world.client.by_hash and world.client.removed == []
    assert world.old_file.exists()
    row = world.row(browser)
    assert row["state"] == "downloading" and row["progress"] == 0.0 and row["replaceable"] is False
    assert state["count"] == 0
    # Nothing was queued for the Search screen to find later.
    assert browser.get("/api/queue").json() == []


def test_the_old_torrent_is_removed_only_after_the_new_one_completes(world, browser):
    world.replace(browser, confirmed=True)
    world.client._set(world.new, progress=0.4)
    world.tick(browser)
    assert world.client.removed == [] and world.row(browser)["progress"] == 0.4
    world.client.finish(world.new)
    world.tick(browser)
    assert world.client.log == [f"remove {OLD[:4]} complete=True"]
    assert world.client.removed == [(OLD, False)]  # the torrent only, never its data here
    # The old files left the folder for the Corbeille, where they can be restored.
    assert not world.old_file.exists() and trashed(world)
    state = world.post(browser, "replacements", client_id="default").json()
    done = next(i for i in state["items"] if i["key"] == KEY)
    assert done["state"] == "swapped" and done["done_at"] and done["ending"] is False
    assert state["count"] == 0  # nothing is left to handle


def test_an_old_torrent_still_seeding_follows_the_fin_du_partage_rule(world, browser):
    world.client._set(OLD, state="uploading")
    world.replace(browser, confirmed=True)
    world.client.finish(world.new)
    world.tick(browser)
    assert world.client.removed == [] and world.old_file.exists()  # waiting for the rule
    row = world.row(browser)
    assert row["state"] == "swapped" and row["ending"] is True
    world.client._set(OLD, seeding_time=8 * 24 * 3600)
    world.tick(browser)
    assert world.client.removed == [(OLD, False)] and not world.old_file.exists()


def test_a_failed_fetch_leaves_everything_in_place_and_is_shown_on_the_row(tmp_path, monkeypatch):
    world = World(tmp_path, monkeypatch, fetch=500)
    with TestClient(world.app) as browser:
        world.open(browser)
        state = world.replace(browser, confirmed=True).json()
        assert state["result"]["outcome"] == "failed" and state["result"]["detail"]
        assert world.client.downloads == [] and world.client.removed == []
        assert OLD in world.client.by_hash and world.old_file.exists()
        row = world.row(browser)
        assert row["state"] == "open" and row["error_kind"] == "replace" and row["error"]
        assert row["uncertain"] is False and row["replaceable"] is True
        assert browser.get("/api/queue").json() == []
        # Nothing tries again by itself; the owner may, explicitly.
        asked = len(world.fetched)
        world.tick(browser)
        assert len(world.fetched) == asked
        world.fetch = 200
        assert world.replace(browser, confirmed=True).json()["result"]["outcome"] == "replacing"


def test_a_send_nobody_can_confirm_is_uncertain_and_never_sent_again(world, browser):
    world.client.send_error = "the client hung up"
    state = world.replace(browser, confirmed=True).json()
    assert state["result"]["outcome"] == "uncertain"
    row = world.row(browser)
    assert row["state"] == "open" and row["uncertain"] is True and row["replaceable"] is False
    assert row["error_kind"] == "replace" and "hung up" in row["error"]
    assert OLD in world.client.by_hash and world.old_file.exists()
    world.client.send_error = ""
    assert not world.replace(browser, confirmed=True).is_success
    world.post(browser, "replacement-refresh", client_id="default")
    world.tick(browser)
    assert world.client.attempts == 1 and world.fetched == [world.new]


def test_the_run_swaps_the_files_of_the_library_items_the_old_torrent_covers(world, browser):
    world.workspace.swap_items = lambda client_id, paths: ["film-item"]
    world.replace(browser, confirmed=True)
    [run] = browser.get("/api/media/replacements").json()["replacements"]
    assert run["old_items"] == ["film-item"] and run["replace"] is True
    assert run["old_paths"] == [str(world.films / OLD_NAME)]
    assert (run["old_hash"], run["new_hash"]) == (OLD, world.new)


def test_a_swap_that_fails_leaves_the_old_torrent_and_the_library_files(world, browser):
    def broken(client, run):
        raise RuntimeError("Médias is unavailable")

    world.app.state.replacements.on_complete = broken
    world.replace(browser, confirmed=True)
    world.client.finish(world.new)
    world.tick(browser)
    assert world.client.removed == [] and world.old_file.exists()
    row = world.row(browser)
    assert row["state"] == "downloading" and row["error_kind"] == "swap"
    assert "Médias is unavailable" in row["error"]


def test_a_replacement_with_the_old_name_is_refused_before_anything_is_sent(world, browser):
    world.workspace.session = Session(
        [
            [
                deleted(
                    102,
                    OLD,
                    torrentName=OLD_NAME,
                    deletedAt=iso(NOW + DAY),
                    replacement={"infoHash": world.new, "name": OLD_NAME},
                )
            ]
        ]
    )
    world.post(browser, "replacement-refresh", client_id="default")
    state = world.replace(browser, "102:default", confirmed=True).json()
    assert state["result"]["outcome"] == "failed"
    assert "old torrent's name" in state["result"]["detail"]
    assert world.fetched == [] and world.client.downloads == []


def test_a_replacement_the_client_already_holds_is_not_sent_again(world, browser):
    world.client.by_hash[world.new] = Torrent(world.new, NEW_NAME, world.films)
    state = world.replace(browser, confirmed=True).json()
    assert state["result"]["outcome"] == "failed" and "already" in state["result"]["detail"]
    assert world.fetched == [] and world.client.downloads == []


def test_without_the_replace_runner_the_button_does_nothing(world, browser):
    world.workspace.swaps = None
    assert not world.replace(browser, confirmed=True).is_success
    assert world.fetched == [] and world.client.downloads == []


def test_only_a_listed_open_row_with_a_replacement_can_be_replaced(world, browser):
    for key in ("s-1:default", "nope:default"):  # no matching torrent in the client
        assert not world.replace(browser, key, confirmed=True).is_success
    assert world.fetched == []
    world.replace(browser, confirmed=True)
    assert not world.replace(browser, confirmed=True).is_success  # already under way
    assert world.client.attempts == 1


def tool(browser, token, name, **arguments):
    return call(browser, token, name, arguments)["structuredContent"]


def grant(browser, **fields):
    made = browser.post(
        "/api/agents",
        json={"name": "Helper", "clients": ["default"], "mode": "execute", **fields},
    ).json()
    browser.put("/api/agents", json={"enabled": True})
    return made["token"]


def test_an_agent_only_proposes_the_replacement_and_the_owner_decides(world, browser):
    token = grant(browser, permissions=["downloads", "controls"])
    proposal = tool(browser, token, "propose_c411_replacement", request_id="r1", key=KEY)
    assert proposal["requires_owner_approval"] is True
    assert world.fetched == [] and world.client.downloads == []
    assert (
        tool(browser, token, "propose_c411_replacement", request_id="r1", key=KEY)["id"]
        == (proposal["id"])
    )
    for number, key in enumerate(("s-1:default", "x:default")):
        assert "error" in tool(
            browser, token, "propose_c411_replacement", request_id=f"e{number}", key=key
        )
    approved = browser.post(f"/api/agents/proposals/{proposal['id']}/approve")
    assert approved.is_success, approved.text
    assert finished(browser, approved.json()["job_id"])["status"] == "completed"
    assert world.client.downloads == [world.new] and OLD in world.client.by_hash
    assert world.row(browser)["state"] == "downloading"


def test_an_agent_cannot_propose_for_a_client_outside_its_grant(world, browser):
    token = grant(browser, permissions=["downloads"])
    result = tool(browser, token, "propose_c411_replacement", request_id="r1", key="101:other")
    assert "error" in result and world.client.downloads == []


def test_a_refused_approval_sends_nothing(world, browser):
    token = grant(browser, permissions=["downloads"])
    proposal = tool(browser, token, "propose_c411_replacement", request_id="r1", key=KEY)
    refused = browser.post(f"/api/agents/proposals/{proposal['id']}/reject")
    assert refused.is_success, refused.text
    assert world.fetched == [] and world.client.downloads == []


@pytest.mark.parametrize("legacy", [False, True])
def test_a_replacement_keeps_the_linked_film_and_other_editions_in_its_library(
    world, browser, tmp_path, legacy
):
    import shutil

    library = world.root / "Main library" / "Dune Part Two (2024)"
    library.mkdir(parents=True)
    old_link = library / "Dune Part Two (2024).mkv"
    old_link.hardlink_to(world.old_file)
    other_edition = library / "Extended edition.mkv"
    other_edition.write_bytes(b"independent edition")
    storage = world.workspace.swaps.storage
    storage.pair_names(world.old_file, old_link)
    storage.pair_names(world.old_file.parent, library)
    assert world.replace(browser, confirmed=True).json()["result"]["outcome"] == "replacing"
    if legacy:
        import json

        swaps = world.workspace.swaps
        with swaps._db:
            swaps._db.execute(
                "UPDATE replacement SET old_paths=?, library_file='', old_files='{}'",
                (json.dumps([str(world.old_file.parent)]),),
            )
    world.tick(browser)
    assert old_link.samefile(world.old_file) and OLD in world.client.by_hash
    downloaded = world.films / NEW_NAME
    shutil.copytree(tmp_path / "elsewhere" / NEW_NAME, downloaded)
    world.client.finish(world.new)
    world.tick(browser)
    assert other_edition.is_file() and other_edition.read_bytes() == b"independent edition"
    assert (library / "film.mkv").samefile(downloaded / "film.mkv")
    assert OLD not in world.client.by_hash


def test_a_notification_does_not_send_when_a_library_link_is_unverified(world, browser):
    unknown = world.root / "Unknown library film.mkv"
    unknown.hardlink_to(world.old_file)
    result = world.replace(browser, confirmed=True).json()["result"]
    assert result["outcome"] == "failed"
    assert world.client.downloads == [] and OLD in world.client.by_hash
    assert unknown.samefile(world.old_file)


def test_a_notification_leaves_an_unregistered_edition_in_the_source_folder(world, browser):
    protected = world.old_file.parent / "Other edition.mkv"
    protected.write_bytes(b"other edition")
    assert world.replace(browser, confirmed=True).json()["result"]["outcome"] == "replacing"
    assert OLD in world.client.by_hash
    world.client.finish(world.new)
    world.tick(browser)
    assert OLD not in world.client.by_hash and not world.old_file.exists()
    assert protected.read_bytes() == b"other edition"
