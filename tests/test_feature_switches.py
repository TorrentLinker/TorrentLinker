"""Owner switches hide pages or stop acting features immediately and preserve their data."""

import json

import pytest
from fastapi.testclient import TestClient

from tests.file_features import FILES_ON
from tests.test_members_signin import member, sign_in
from tests.test_web_jobs import login
from torrentlinker import features
from torrentlinker.config import LibraryFolder, Settings
from torrentlinker.features import ACTING, PAGES, PREDATING_SWITCHES
from torrentlinker.web.app import create_app


def application(directory, root):
    return create_app(
        directory,
        password="test-password-long",
        roots=(root,),
        members_enabled=True,
        monitor_verifications=False,
    )


def switch(browser, name, enabled=True):
    return browser.post("/api/settings/features/" + name, json={"enabled": enabled})


def test_acting_features_require_opt_in_and_keep_their_configuration(tmp_path):
    root, config = tmp_path / "root", tmp_path / "config"
    root.mkdir()
    with TestClient(application(config, root)) as browser:
        login(browser)
        assert browser.get("/api/files/trash").status_code == 404
        assert browser.get("/api/cross-seed").status_code == 404
        status = browser.get("/api/settings/features").json()
        assert [name for name, row in status.items() if not row["enabled"]] == list(ACTING)
        assert switch(browser, "files").is_success
        assert browser.get("/api/files/trash").is_success
        assert browser.post("/api/files/trash/retention", json={"days": 17}).is_success
        assert switch(browser, "files", False).is_success
        assert browser.get("/api/files/journal").status_code == 404
        assert switch(browser, "search", False).is_success
        assert switch(browser, "community", False).is_success
        shell = browser.get("/api/shell").json()
        assert "search" not in shell["pages"]
        assert shell["features"]["search"] is False and shell["features"]["community"] is False
        assert shell["features"]["profile"] is True
        assert switch(browser, "community").is_success
        assert switch(browser, "search").is_success
        assert "search" in browser.get("/api/shell").json()["pages"]
    with TestClient(application(config, root)) as browser:
        login(browser)
        assert browser.get("/api/files/trash").status_code == 404
        switch(browser, "files").raise_for_status()
        assert browser.get("/api/files/trash").json()["retention_days"] == 17


@pytest.mark.parametrize("old_cross_seed", [False, True])
def test_an_upgraded_install_keeps_the_acting_features_it_already_ran(tmp_path, old_cross_seed):
    root, config = tmp_path / "root", tmp_path / "config"
    root.mkdir()
    config.mkdir()
    # A settings file written before the switches existed, from a copy of a fixture.
    fixture = Settings(library_folders=[LibraryFolder(str(root))])
    fixture.cross_seed.enabled = old_cross_seed
    fixture.save(config / "settings.json")
    saved = json.loads((config / "settings.json").read_text())
    saved.pop("feature_choices")
    saved["cross_seed"].pop("on_completion")  # beta.51 did not have this trigger
    (config / "settings.json").write_text(json.dumps(saved))
    # Where folders have a role the features were in use, so they stay on.
    (config / "files-settings.json").write_text(
        json.dumps({"board": {"roles": {str(root): "lib"}}})
    )
    with TestClient(application(config, root)) as browser:
        login(browser)
        status = browser.get("/api/settings/features").json()
        assert status["cross-seed"]["enabled"] == old_cross_seed
        assert browser.get("/api/indexers").json()["cross_seed"]["on_completion"] is False
        assert all(status[name]["enabled"] for name in ("files", "organisation", "ranger", "disks"))
        assert all(status[name]["enabled"] for name in PAGES)
        assert browser.get("/api/files/trash").status_code == 200
        assert "files" in browser.get("/api/shell").json()["pages"]

        # A later Owner choice must win over the one-time upgrade defaults.
        switch(browser, "ranger", False).raise_for_status()
    with TestClient(application(config, root)) as browser:
        login(browser)
        status = browser.get("/api/settings/features").json()
        assert status["ranger"]["choice"] is False
        assert all(status[name]["enabled"] for name in ("files", "organisation", "disks"))
        assert status["cross-seed"]["enabled"] == old_cross_seed
        assert browser.get("/api/indexers").json()["cross_seed"]["on_completion"] is False


def _predating(tmp_path, board):
    path = tmp_path / "settings.json"
    Settings().save(path)
    saved = json.loads(path.read_text())
    saved.pop("feature_choices")
    path.write_text(json.dumps(saved))
    if board is not None:
        (tmp_path / "files-settings.json").write_text(json.dumps({"board": board}))
    return path


@pytest.mark.parametrize("board", [None, {}, {"roles": {}}, {"roles": {"/x": "none"}}])
def test_an_upgraded_install_with_no_folder_role_starts_the_acting_features_off(tmp_path, board):
    upgraded = Settings.load(_predating(tmp_path, board))
    assert not any(features.chosen(upgraded, name) for name in PREDATING_SWITCHES)


@pytest.mark.parametrize("role", ["lib", "prov"])
def test_an_upgraded_install_with_a_folder_role_keeps_the_acting_features_on(tmp_path, role):
    upgraded = Settings.load(_predating(tmp_path, {"roles": {"/x": role}}))
    assert all(features.chosen(upgraded, name) for name in PREDATING_SWITCHES)


def test_a_saved_choice_is_kept_whatever_the_folder_roles(tmp_path):
    Settings(feature_choices={"files": False}).save(tmp_path / "settings.json")
    (tmp_path / "files-settings.json").write_text(json.dumps({"board": {"roles": {"/x": "lib"}}}))
    assert Settings.load(tmp_path / "settings.json").feature_choices == {"files": False}


def test_a_fresh_install_and_a_later_acting_feature_start_off(tmp_path, monkeypatch):
    root, config = tmp_path / "root", tmp_path / "config"
    root.mkdir()
    config.mkdir()
    Settings(library_folders=[LibraryFolder(str(root))]).save(config / "settings.json")
    with TestClient(application(config, root)) as browser:
        login(browser)
        status = browser.get("/api/settings/features").json()
        assert not any(
            status[name]["enabled"] for name in ("files", "organisation", "ranger", "disks")
        )
        for path in (
            "/api/files/trash",
            "/api/files/disks",
            "/api/files/rebalance",
            "/api/files/organisation",
            "/api/media/cleanup",
            "/api/media/replacements",
        ):
            assert browser.get(path).status_code == 404, path
        assert browser.post("/api/files/organisation/ranger", json={}).status_code == 404
        pages = browser.get("/api/shell").json()["pages"]
        assert "files" not in pages and "zen" in pages
    # An acting feature added after the switches is absent from every saved choice: it is off.
    monkeypatch.setattr(features, "ACTING", (*features.ACTING, "later"))
    upgraded = Settings.load(config / "settings.json")
    assert features.chosen(upgraded, "later") is False


def test_each_acting_feature_has_its_own_switch_and_needs_the_one_it_builds_on(tmp_path):
    root, config = tmp_path / "root", tmp_path / "config"
    root.mkdir()
    app = application(config, root)
    with TestClient(app) as browser:
        login(browser)

        def reached(path):
            return browser.get(path).status_code != 404

        # Organisation and Ranger are chosen but cannot run without Fichiers.
        for name in ("organisation", "ranger", "disks"):
            switch(browser, name).raise_for_status()
        status = browser.get("/api/settings/features").json()
        assert status["ranger"] == {
            "enabled": False,
            "choice": True,
            "locked": False,
            "requires": "organisation",
        }
        assert not reached("/api/files/organisation") and not reached("/api/files/disks")
        assert not app.state.auto_tidy.enabled() and not app.state.file_tasks.enabled("ranger")
        switch(browser, "files").raise_for_status()
        assert reached("/api/files/organisation") and reached("/api/files/disks")
        assert reached("/api/files/rebalance")
        assert app.state.auto_tidy.enabled() and app.state.file_tasks.enabled("ranger")
        # Each one alone goes off without taking its siblings along.
        switch(browser, "ranger", False).raise_for_status()
        assert browser.post("/api/files/organisation/ranger", json={}).status_code == 404
        assert reached("/api/files/organisation") and reached("/api/files/disks")
        assert not app.state.auto_tidy.enabled() and not app.state.file_tasks.enabled("ranger")
        assert app.state.file_tasks.enabled("files") and app.state.file_tasks.enabled("disks")
        switch(browser, "disks", False).raise_for_status()
        assert not reached("/api/files/disks") and not reached("/api/files/rebalance")
        assert reached("/api/files/organisation") and reached("/api/files/trash")
        # Fichiers off takes down everything that builds on it, and its choices stay.
        switch(browser, "ranger").raise_for_status()
        switch(browser, "files", False).raise_for_status()
        assert not reached("/api/files/organisation") and not reached("/api/media/cleanup")
        status = browser.get("/api/settings/features").json()
        assert status["organisation"]["choice"] and not status["organisation"]["enabled"]
        assert "files" not in browser.get("/api/shell").json()["pages"]
        switch(browser, "files").raise_for_status()
        assert reached("/api/files/organisation") and app.state.file_tasks.enabled("ranger")
        assert "files" in browser.get("/api/shell").json()["pages"]


def test_environment_and_member_cannot_enable_features(tmp_path, monkeypatch):
    root, config = tmp_path / "root", tmp_path / "config"
    root.mkdir()
    config.mkdir()
    settings = Settings(feature_choices=FILES_ON)
    settings.cross_seed.enabled = True
    settings.save(config / "settings.json")
    monkeypatch.setenv("TL_WEB_FEATURES_OFF", "files,cross-seed")
    app = application(config, root)
    with TestClient(app) as browser:
        login(browser)
        status = browser.get("/api/settings/features").json()
        assert status["cross-seed"]["enabled"] is False and status["cross-seed"]["locked"]
        # What builds on a forced-off feature is locked off with it.
        assert all(status[n]["locked"] and not status[n]["enabled"] for n in FILES_ON)
        assert not status["search"]["locked"]
        for name in ("cross-seed", "ranger"):
            assert switch(browser, name).status_code == 403
        assert browser.post("/api/cross-seed/settings", json={"enabled": True}).status_code == 404
        assert browser.get("/api/files/trash").status_code == 404
        member(app, "lea")
        browser.cookies.clear()
        sign_in(browser, "lea")
        assert browser.get("/api/settings/features").status_code == 403
        assert "features" not in browser.get("/api/shell").json().get("sections", [])
        assert switch(browser, "search", False).status_code == 403
    monkeypatch.delenv("TL_WEB_FEATURES_OFF")
    with TestClient(application(config, root)) as browser:
        login(browser)
        status = browser.get("/api/settings/features").json()
        assert status["cross-seed"]["enabled"] and status["ranger"]["enabled"]


def test_desktop_feature_choices_survive_client_saves_and_failed_writes(tmp_path, monkeypatch):
    from tests.test_web_plan_execution import prepared

    _, root, _, _ = prepared(tmp_path)
    local = root.for_client(root.settings.active_client_id)
    local.set_feature("files", True)
    assert Settings.load(root.path).feature_choices["files"] is True
    root.set_feature("files", False)
    local.save()
    assert root.feature_settings()["files"]["enabled"] is False
    assert Settings.load(root.path).feature_choices["files"] is False

    def failed():
        raise OSError("read-only fixture")

    monkeypatch.setattr(root, "save", failed)
    import pytest

    with pytest.raises(OSError):
        root.set_feature("files", True)
    assert root.feature_settings()["files"]["enabled"] is False


def test_hiding_a_page_keeps_agent_approvals_and_agents_cannot_change_switches(tmp_path):
    import asyncio

    from torrentlinker.agent.service import AgentRequest

    root = tmp_path / "root"
    root.mkdir()
    app = application(tmp_path / "config", root)
    with TestClient(app) as browser:
        login(browser)
        agent = app.state.agent_service
        before = agent.fingerprint()
        browser.post("/api/settings/features/search", json={"enabled": False}).raise_for_status()
        assert agent.fingerprint() == before

        def tool_names():
            return {t.name for t in asyncio.run(app.state.assistant.mcp.list_tools())}

        off = tool_names()
        for name in (*FILES_ON, "cross-seed"):
            switch(browser, name).raise_for_status()
        # No tool belongs to an acting feature, so none appears or goes with a switch.
        assert tool_names() == off
        terms = ("feature", "cross", "ranger", "organis", "trash", "rebalanc", "disk")
        assert not [name for name in off for term in terms if term in name]
        for name in (*FILES_ON, "cross-seed"):
            switch(browser, name, False).raise_for_status()
        assert tool_names() == off
        import pytest
        from pydantic import ValidationError

        with pytest.raises(ValidationError):
            AgentRequest(kind="set-feature", client_id="default")


def test_switch_waits_for_current_move_and_rejects_later_requests(tmp_path, monkeypatch):
    import threading
    import time
    from concurrent.futures import ThreadPoolExecutor

    root = tmp_path / "root"
    root.mkdir()
    finished, untouched = root / "first.mkv", root / "second.mkv"
    finished.write_bytes(b"first")
    untouched.write_bytes(b"second")
    app = application(tmp_path / "config", root)
    entered, release = threading.Event(), threading.Event()
    real_trash = app.state.file_storage.trash

    def slow(*args, **kwargs):
        entered.set()
        if not release.wait(5):
            raise TimeoutError("The test did not release its pending move")
        return real_trash(*args, **kwargs)

    monkeypatch.setattr(app.state.file_storage, "trash", slow)
    with TestClient(app) as browser, ThreadPoolExecutor(2) as pool:
        login(browser)
        switch = "/api/settings/features/files"
        browser.post(switch, json={"enabled": True}).raise_for_status()
        moving = pool.submit(browser.post, "/api/files/trash", json={"path": str(finished)})
        try:
            assert entered.wait(3)
            disabled = pool.submit(browser.post, switch, json={"enabled": False})
            for _ in range(50):
                if browser.get("/api/files/journal").status_code == 404:
                    break
                time.sleep(0.01)
            else:
                raise AssertionError("The feature kept accepting new work while switching off")
            assert not disabled.done()
            assert (
                browser.post("/api/files/trash", json={"path": str(untouched)}).status_code == 404
            )
        finally:
            release.set()
        moving.result().raise_for_status()
        disabled.result().raise_for_status()
        assert not finished.exists() and untouched.read_bytes() == b"second"
