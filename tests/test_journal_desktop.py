"""The desktop's Settings holds the same Journal tab, served by its bridge (ADR-0038)."""

import json
import time
from datetime import datetime

from tests.test_community_interfaces import js, wait_js
from tests.test_web_plan_execution import prepared
from torrentlinker.gui.settings_view import SettingsView
from torrentlinker.journal import Journal
from torrentlinker.settings_workspace import SettingsWorkspace


def test_the_desktop_journal_lists_entries_opens_one_and_reports_through_the_bridge(
    qtbot, tmp_path
):
    now = time.time()
    logs = tmp_path / "logs"
    logs.mkdir()
    stamp = datetime.fromtimestamp(now - 30).strftime("%Y-%m-%d %H:%M:%S,000")
    (logs / f"torrentlinker-{datetime.fromtimestamp(now).date()}.log").write_text(
        f"{stamp} ERROR torrentlinker.feeds: feed failed for 10.0.0.9\n"
    )
    _, setup, _, _ = prepared(tmp_path)
    journal = Journal(tmp_path, jobs=lambda: [])
    view = SettingsView(SettingsWorkspace(setup), section="journal", journal=lambda: journal)
    qtbot.addWidget(view)
    view.resize(1200, 900)
    view.show()
    wait_js(qtbot, view, "Boolean(document.querySelector('.jr-entry'))")
    assert (
        js(qtbot, view, "document.querySelector('.jr-pill[aria-pressed=true]').textContent")
        == "All 1"
    )
    js(qtbot, view, "document.querySelector('.jr-row').click()")
    wait_js(qtbot, view, "Boolean(document.querySelector('.jr-detail'))")
    # The detail is cleaned on the server before it reaches the page.
    detail = js(qtbot, view, "document.querySelector('.jr-detail').textContent")
    assert "feed failed for «IP removed»" in detail and "10.0.0.9" not in detail
    js(
        qtbot,
        view,
        "[...document.querySelectorAll('.jr-actions button')]"
        ".find(b=>b.textContent==='Report a problem').click()",
    )
    wait_js(qtbot, view, "Boolean(document.querySelector('dialog#tl-report[open]'))")
    js(
        qtbot,
        view,
        "document.querySelector('#rp-what').value='It hangs';"
        "document.querySelector('[data-act=to2]').click()",
    )
    wait_js(qtbot, view, "Boolean(document.querySelector('.rp-lines'))")
    shown = js(qtbot, view, "document.querySelector('.rp-lines').textContent")
    assert "10.0.0.9" not in shown and "«IP removed»" in shown
    assert json.loads(json.dumps(journal.listing()["counts"]))["error"] == 1
