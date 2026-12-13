import os
import signal
import sys

import pytest
from PySide6.QtWidgets import QLabel, QPushButton

from tests.test_community_interfaces import wait_js
from tests.webengine_support import isolated_webengine_render
from torrentlinker.gui.community_view import BundledView, ViewBridge


@pytest.mark.parametrize("failure", ["missing", "denied", "stopped"])
def test_retry_bundled_page(qtbot, tmp_path, request, failure):
    if failure == "stopped" and sys.platform != "linux":
        pytest.skip("Linux disposable Chromium renderer fixture")
    if failure == "denied" and (os.name != "posix" or os.getuid() == 0):
        pytest.skip("Requires enforced POSIX file permissions")
    if isolated_webengine_render(request):
        return
    entry = tmp_path / "view.html"
    if failure != "missing":
        entry.write_text("<title>Initial</title>")
    if failure == "denied":
        entry.chmod(0)
    view = BundledView(ViewBridge(), tmp_path, "community")
    qtbot.addWidget(view)
    view.show()
    try:
        if failure == "stopped":
            wait_js(qtbot, view, "document.title === 'Initial'")
            pid = view.web.page().renderProcessPid()
            assert pid > 1 and pid != os.getpid()
            os.kill(pid, signal.SIGKILL)
        retry = view.findChild(QPushButton)
        qtbot.waitUntil(retry.isVisible, timeout=10000)
        message = view.findChild(QLabel).text()
        assert message == (
            "The bundled page is unavailable."
            if failure != "stopped"
            else "The renderer for this page stopped."
        )
        if failure == "denied":
            entry.chmod(0o600)
        entry.write_text("<title>Recovered</title>")
        retry.click()
        wait_js(qtbot, view, "document.title === 'Recovered'")
        assert view.web.url().toLocalFile() == str(entry)
        assert view.web.isVisible() and not retry.isVisible()
    finally:
        view.close()
