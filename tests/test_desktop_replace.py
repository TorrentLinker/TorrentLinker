"""Replace completes in the desktop app as on the web (#329): the same runner, ticked by the
desktop host, with the old torrent removed only once the new one is complete, and a replacement
interrupted by a quit resumed by the next launch. Every client and tracker is a fake."""

from __future__ import annotations

import time

from fastapi.testclient import TestClient

from tests.test_c411_replace_job import OLD, World, trashed
from tests.test_web_jobs import login
from torrentlinker import library_replace
from torrentlinker.library_replace import FinRule, Replacements


def waiting(check, *, seconds=10.0):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if check():
            return True
        time.sleep(0.02)
    return False


def test_the_desktop_host_follows_a_c411_replacement_to_its_end(tmp_path, monkeypatch):
    monkeypatch.setattr(library_replace, "FOLLOW_SECONDS", 0.05)
    world = World(tmp_path, monkeypatch, desktop=True)
    with TestClient(world.app) as browser:
        world.open(browser)
        state = world.replace(browser, confirmed=True).json()
        assert state["result"]["outcome"] == "replacing"
        # Still downloading: the old torrent and its files stay, however often the host looks.
        world.client._set(world.new, progress=0.4)
        time.sleep(0.3)
        assert world.client.removed == [] and world.old_file.exists()
        world.client.finish(world.new)
        # The worker removes the torrent before it journals the move to the Corbeille.
        assert waiting(lambda: not Replacements.interrupted(tmp_path / "app"))
        assert world.client.log == [f"remove {OLD[:4]} complete=True"]
        assert world.client.removed == [(OLD, False)]
        assert not world.old_file.exists() and trashed(world)  # in the Corbeille, restorable
        assert world.row(browser)["state"] == "swapped"


def test_a_replacement_interrupted_by_a_quit_resumes_on_the_next_launch(tmp_path, monkeypatch):
    monkeypatch.setattr(library_replace, "FOLLOW_SECONDS", 0.05)
    world = World(tmp_path, monkeypatch, desktop=True)
    directory = tmp_path / "app"
    assert Replacements.interrupted(directory) is False
    with TestClient(world.app) as browser:
        world.open(browser)
        world.replace(browser, confirmed=True)
    assert Replacements.interrupted(directory) is True  # the window closed mid-download
    world.client.finish(world.new)  # the new torrent completes while the app is closed
    assert world.client.removed == []
    with TestClient(world.runtime.make_app(password="test-password-long")) as browser:
        login(browser)
        assert waiting(lambda: not Replacements.interrupted(directory))
        assert world.client.removed == [(OLD, False)]
        assert not world.old_file.exists() and trashed(world)
    assert Replacements.interrupted(directory) is False


def test_the_windowed_app_starts_its_runner_for_an_interrupted_replacement(
    qtbot, tmp_path, monkeypatch
):
    import socket

    from torrentlinker.agent import desktop
    from torrentlinker.config import Settings
    from torrentlinker.gui.main_window import MainWindow
    from torrentlinker.store import Store

    with socket.socket() as available:
        available.bind(("127.0.0.1", 0))
        port = available.getsockname()[1]
    server_class = desktop.DesktopServer
    monkeypatch.setattr(
        desktop,
        "DesktopServer",
        lambda settings, path, store, **kw: server_class(settings, path, store, port=port, **kw),
    )
    window = MainWindow(Settings(), tmp_path / "settings.json", Store(tmp_path / "state.db"))
    qtbot.addWidget(window)
    window.start_saved_agent_access()
    assert window.agent_runtime is None  # nothing to follow: nothing is started

    from torrentlinker.file_storage import FileStorage

    runner = Replacements(tmp_path, FileStorage(tmp_path, ()))
    runner.start(
        "default",
        "Dune",
        new_hash="a" * 40,
        old_paths=[],
        replace=False,
        wait=False,
        rule=FinRule(),
        actor="owner",
    )
    runner.close()
    try:
        window.start_saved_agent_access()
        assert window.agent_runtime is not None and window.agent_runtime.app is not None
    finally:
        if window.agent_runtime is not None:
            window.agent_runtime.close()


def test_storage_uses_current_desktop_folders_before_and_after_a_host_reset(tmp_path):
    import pytest

    from torrentlinker.agent.desktop import DesktopServer
    from torrentlinker.config import Settings
    from torrentlinker.domain import LibraryFolder, PathMapping
    from torrentlinker.file_storage import StorageError
    from torrentlinker.store import Store

    old, active, replacement, mapped = [
        tmp_path / name for name in ("Old", "Active", "New", "Mapped")
    ]
    for folder in (old, active, replacement, mapped):
        folder.mkdir()
    host = DesktopServer(
        Settings(library_folders=[LibraryFolder(old)]),
        tmp_path / "settings.json",
        Store(tmp_path / "store.db"),
        port=0,
    )
    host.reset(Settings(library_folders=[LibraryFolder(active)]))
    host.start()
    try:
        storage = host.service.torrents_workspace.swaps.storage
        assert active in storage.disk_of(active).roots
        with pytest.raises(StorageError, match="outside"):
            storage.disk_of(old)
        host.reset(
            Settings(
                library_folders=[LibraryFolder(replacement)],
                path_mappings=[PathMapping(str(mapped), "/downloads")],
            )
        )
        assert replacement in storage.disk_of(replacement).roots
        assert mapped in storage.disk_of(mapped).roots
        with pytest.raises(StorageError, match="outside"):
            storage.disk_of(active)
    finally:
        host.close()
