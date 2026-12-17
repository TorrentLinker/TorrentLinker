"""The Journal and "Signaler un problème" in an actual browser (ADR-0038)."""

import os
import re

import pytest

from tests.journal_support import APIKEY, PASSKEY, RELEASE, serve
from tests.shell_support import shell_navigate

pytestmark = pytest.mark.skipif(os.getenv("TL_WEB_BROWSER") != "1", reason="opt-in browser test")


@pytest.fixture(autouse=True)
def detail_switch_off():
    """The detail switch raises the app's log level; a test must not leave it raised."""
    import logging

    yield
    logging.getLogger("torrentlinker").setLevel(logging.NOTSET)


def owner_page(browser, url, *, locale="en-US", viewport=None):
    page = browser.new_page(viewport=viewport or {"width": 1400, "height": 900}, locale=locale)
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    # Nothing reaches GitHub from a test.
    page.context.route("https://github.com/**", lambda route: route.fulfill(body="issue form"))
    page.goto(url)
    page.get_by_role("button", name="I am the owner").click()
    page.get_by_label("Server password").fill("test-password-long")
    page.locator("#login-form button.primary").click()
    return page, errors


def test_the_owner_reads_a_slow_page_and_builds_a_cleaned_report_in_three_steps(tmp_path):
    from playwright.sync_api import expect, sync_playwright

    with serve(tmp_path) as (app, url), sync_playwright() as pw:
        browser = pw.chromium.launch()
        page, errors = owner_page(browser, url)
        shell_navigate(page, "setup")
        panel = page.frame_locator("#settings-frame")
        tabs = panel.locator("#settings-navigation button")
        assert tabs.last.inner_text() != "" and "Journal" in tabs.all_inner_texts()
        assert (
            tabs.all_inner_texts().index("Journal") == tabs.all_inner_texts().index("Features") + 1
        )
        panel.get_by_role("button", name="Journal", exact=True).click()
        expect(panel.get_by_role("button", name=re.compile(r"^All \d+$"))).to_be_visible(
            timeout=15000
        )
        for chip in ("Errors 4", "Slow pages 2", "Reports 0"):
            expect(panel.get_by_role("button", name=chip)).to_be_visible()
        # Retention is stated inside an info box only.
        expect(panel.get_by_text("14 days at most")).to_have_count(0)
        panel.locator(".jr-filters .info").click()
        expect(panel.locator("#tl-tip")).to_contain_text("14 days at most and 50 MB at most")

        panel.get_by_role("button", name="Slow pages").click()
        rows = panel.locator(".jr-row")
        expect(rows).to_have_count(2)
        expect(rows.first).to_contain_text("9.2 s")
        rows.nth(1).click()
        detail = panel.locator(".jr-detail")
        expect(detail.get_by_text("What was the app doing?")).to_be_visible()
        expect(detail.locator(".jr-wait")).to_have_text("waits for a lock")
        expect(detail).to_contain_text("torrentlinker-films")
        expect(detail).to_contain_text("Films.sync_index → Films._scan_folder")
        panel.get_by_role("button", name="Slow pages").click()  # the filter keeps the list

        # The detail switch survives a reload: its state is kept by the server.
        switch = panel.get_by_role("switch")
        switch.check()
        expect(panel.locator(".jr-remaining")).to_contain_text("min")
        assert app.state.journal.verbose_until() > 0
        page.reload()
        shell_navigate(page, "setup")
        panel = page.frame_locator("#settings-frame")
        panel.get_by_role("button", name="Journal", exact=True).click()
        expect(panel.get_by_role("switch")).to_be_checked()
        panel.get_by_role("switch").uncheck()
        expect(panel.locator(".jr-remaining")).to_have_text("")

        # Report a problem: Describe, Check, Send.
        panel.get_by_role("button", name="Report a problem").click()
        dialog = panel.locator("dialog#tl-report")
        expect(dialog.get_by_role("heading", name="Report a problem")).to_be_visible()
        dialog.get_by_role("button", name="Next").click()
        expect(dialog.locator("#rp-what")).to_have_class(re.compile("invalid"))
        dialog.locator("#rp-what").fill("Invincible stays at 0 %. Mail lea@example.com")
        dialog.locator("#rp-expected").fill("It starts")
        dialog.get_by_role("button", name="Next").click()
        lines = dialog.locator(".rp-lines")
        expect(lines).to_contain_text("«passkey removed»", timeout=15000)
        shown = lines.inner_text()
        for secret in (PASSKEY, APIKEY, "hunter2xyz", "192.168.1.20", "lea@example.com"):
            assert secret not in shown, secret
        for marker in (
            "«key removed»",
            "«password removed»",
            "«IP removed»",
            "«e-mail removed»",
            "«path shortened»",
        ):
            assert marker in shown, marker
        expect(dialog.locator("mark.rp-title", has_text=RELEASE)).to_be_visible()
        expect(dialog.locator("mark.rp-title", has_text="Doctor Who (1963)")).to_be_visible()
        first = dialog.locator(".rp-line", has_text="Doctor Who (1963)")
        first.locator(".rp-strike").click()
        expect(first).to_have_class(re.compile("struck"))
        expect(dialog.locator(".rp-count")).to_contain_text("1 line struck")
        dialog.get_by_role("button", name="Remove all titles").click()
        expect(dialog.locator(".rp-lines mark.rp-title")).to_have_count(0)
        expect(dialog.locator(".rp-rep-title").first).to_be_visible()
        step_two_text = "\n".join(
            dialog.locator(".rp-lines").evaluate(
                "root => [...root.querySelectorAll('.rp-section, .rp-line:not(.struck) .rp-text')]"
                ".map(n => n.textContent)"
            )
        )
        dialog.get_by_role("button", name="Next").click()

        with page.expect_download() as download:
            dialog.get_by_role("button", name="Export the file").click()
        exported = open(download.value.path(), encoding="utf-8").read()
        assert download.value.suggested_filename.startswith("torrentlinker-rapport-")
        # What Check shows is exactly what is exported, struck lines and removed titles included.
        sections = [s for s in re.split(r"^## ", exported, flags=re.M) if s.strip()]
        rebuilt = "\n".join(
            part
            for section in sections
            for part in [
                section.split("\n", 1)[0],
                *section.split("\n", 1)[1].rstrip("\n").split("\n"),
            ]
        )
        assert rebuilt == step_two_text
        assert "Doctor Who" not in exported and RELEASE not in exported
        for secret in (PASSKEY, APIKEY, "hunter2xyz", "192.168.1.20", "lea@example.com"):
            assert secret not in exported, secret

        with page.context.expect_page() as popup:
            dialog.get_by_role("button", name="Open a GitHub issue").click()
        link = popup.value.url
        assert link.startswith("https://github.com/TorrentLinker/TorrentLinker/issues/new?title=")
        assert "tracker.c411.org" not in link and PASSKEY not in link and "answered in" not in link
        assert "%C2%AB" in link or "e-mail" in link  # the cleaned description, not the file
        expect(dialog.get_by_text("Issue opened")).to_be_visible()
        dialog.get_by_role("button", name="Done").click()
        assert not errors
        browser.close()


def test_a_member_reports_from_their_requests_and_the_owner_handles_it(tmp_path):
    from playwright.sync_api import expect, sync_playwright

    with serve(tmp_path) as (app, url), sync_playwright() as pw:
        browser = pw.chromium.launch()
        member = browser.new_page(viewport={"width": 1280, "height": 900}, locale="en-US")
        errors = []
        member.on("pageerror", lambda error: errors.append(str(error)))
        member.goto(url)
        member.get_by_label("Sign-in name").fill("lea")
        member.get_by_label("Password", exact=True).fill("lea-password-long")
        member.locator("#login-form button.primary").click()
        member.wait_for_url("**#/media/video")
        frame = member.frame_locator("#media-frame")
        frame.locator("#media-requests-bell").click()
        drawer = frame.locator("#media-requests")
        drawer.get_by_role("button", name="Report a problem").click()
        dialog = frame.locator("dialog#tl-report")
        expect(dialog.locator(".rp-steps")).to_have_count(0)  # Describe only
        expect(dialog.get_by_text("Your latest actions")).to_be_visible()
        expect(dialog.locator(".rp-actions-list li")).to_have_count(3)
        expect(dialog.get_by_text("Invincible")).to_be_visible()
        dialog.locator("#rp-what").fill("My film does not start")
        dialog.locator("#rp-expected").fill("It starts")
        dialog.get_by_role("button", name="Send to the owner").click()
        expect(dialog.get_by_text("Sent to the owner")).to_be_visible()
        dialog.get_by_role("button", name="Close", exact=True).last.click()
        # The member never reads the Journal.
        assert member.evaluate("fetch('api/journal').then(r => r.status)") == 403

        owner, owner_errors = owner_page(browser, url)
        shell_navigate(owner, "setup")
        panel = owner.frame_locator("#settings-frame")
        panel.get_by_role("button", name="Journal", exact=True).click()
        panel.get_by_role("button", name="Reports 1").click()
        row = panel.locator(".jr-row")
        expect(row).to_have_count(1)
        expect(row).to_contain_text("Léa · My film does not start")
        row.click()
        detail = panel.locator(".jr-detail")
        expect(detail).to_contain_text("It starts")
        expect(detail).to_contain_text("Sick (2022)")
        detail.get_by_role("button", name="Add the logs and forward").click()
        builder = panel.locator("dialog#tl-report")
        expect(
            builder.get_by_role("listitem").filter(has_text="My film does not start")
        ).to_be_visible(timeout=15000)
        builder.get_by_role("button", name="Back").click()
        expect(builder.locator("#rp-what")).to_have_value("My film does not start")
        builder.get_by_role("button", name="Cancel").click()
        detail.get_by_role("button", name="Mark as handled").click()
        expect(panel.locator(".jr-meta")).to_have_text("handled")
        lea = app.state.accounts.members()[0]["id"]
        [notice] = app.state.notifications.listing(lea)["notices"]
        assert notice["event"] == "report-handled" and notice["state"] == "handled"
        assert not errors and not owner_errors
        browser.close()
