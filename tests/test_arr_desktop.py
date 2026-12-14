"""The desktop Settings bridge saves a Sonarr/Radarr import preview as private JSON."""

from __future__ import annotations

import json
import os
import stat
import threading

import pytest


def test_import_preview_is_saved_privately_from_the_desktop(qtbot, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QFileDialog

    from tests.settings_support import settings_page

    dialog = settings_page(qtbot, tmp_path)
    destination = tmp_path / "preview.json"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *args: (str(destination), ""))
    report = {"app": "radarr", "counts": {"imported": 2, "skipped": 1}, "title": "Amélie"}
    dialog.view.bridge.requestAsync(
        998,
        "arr",
        json.dumps(
            {
                "_client": dialog.setup.settings.active_client_id,
                "action": "download-preview",
                "value": report,
            }
        ),
    )
    assert json.loads(destination.read_text(encoding="utf-8")) == report
    if os.name != "nt":
        assert stat.S_IMODE(destination.stat().st_mode) == 0o600


def test_cancelling_the_desktop_save_writes_nothing(qtbot, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QFileDialog

    from tests.settings_support import settings_page

    dialog = settings_page(qtbot, tmp_path)
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *args: ("", ""))
    dialog.view.bridge.requestAsync(
        997,
        "arr",
        json.dumps(
            {
                "_client": dialog.setup.settings.active_client_id,
                "action": "download-preview",
                "value": {"app": "sonarr"},
            }
        ),
    )
    assert list(tmp_path.glob("*.json")) == []


@pytest.mark.parametrize("app", ["radarr", "sonarr"])
def test_the_desktop_bridges_the_radarr_and_sonarr_imports(qtbot, tmp_path, app):
    from tests.settings_support import settings_page

    calls = []
    owner_thread = threading.get_ident()
    factory_threads = []

    class Importer:
        def run(self, app, *, confirm_disable_clients=False):
            assert threading.get_ident() != owner_thread
            calls.append(("run", app, confirm_disable_clients))
            return {"status": "waiting"}

        def status(self, app):
            calls.append(("status", app))
            return {"status": "waiting"}

        def rollback(self, app, run_id):
            calls.append(("rollback", app, run_id))
            return {"run_id": run_id, "removed": [], "kept": [], "unticked": []}

        def download_clients(self, app):
            calls.append(("clients", app))
            return [{"id": 1, "name": "qBittorrent", "implementation": "", "enabled": True}]

    dialog = settings_page(qtbot, tmp_path)

    def importer():
        factory_threads.append(threading.get_ident())
        return Importer()

    dialog.view.arr_importer = importer
    answers = []
    dialog.view.bridge.response.connect(lambda _, value: answers.append(json.loads(value)))
    client = dialog.setup.settings.active_client_id
    steps = [
        ("import", {"confirm_disable_clients": True}),
        ("import", {}),
        ("import-status", None),
        ("download-clients", None),
        ("rollback", {"run_id": "r1"}),
    ]
    for number, (action, value) in enumerate(steps, 1):
        message = {"_client": client, "action": action, "app": app}
        if value is not None:
            message["value"] = value
        dialog.view.bridge.requestAsync(number, "arr", json.dumps(message))
    qtbot.waitUntil(lambda: len(answers) == 5, timeout=10000)
    assert set(factory_threads) == {owner_thread}, "the native importer belongs to the Qt window"
    assert sorted(calls) == [
        ("clients", app),
        ("rollback", app, "r1"),
        ("run", app, False),
        ("run", app, True),
        ("status", app),
    ]
    assert all("error" not in answer for answer in answers)
