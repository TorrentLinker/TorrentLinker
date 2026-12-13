"""Owner-defined music and audiobook naming templates through the Files panel."""

import asyncio
import os
from threading import Event

import pytest

from tests.file_features import FILES_ON
from tests.shell_support import shell_navigate
from tests.test_app_shell_browser import sign_in
from tests.test_cross_seed_browser import Served
from torrentlinker.config import Settings
from torrentlinker.domain import LibraryFolder
from torrentlinker.web.app import create_app

pytestmark = pytest.mark.skipif(os.getenv("TL_WEB_BROWSER") != "1", reason="opt-in browser test")


@pytest.mark.parametrize(
    ("locale", "kind", "label", "token", "foreign", "custom", "example", "default"),
    [
        (
            "en-US",
            "music",
            "Music",
            "{Track Title}",
            "{chapitre}",
            "{Artist Name}/{medium:00}-{track:00} {Track Title}",
            "Daft Punk / 01-01 One More Time.flac",
            "{artiste}/{album} ({année})/{piste} - {titre}",
        ),
        (
            "fr-FR",
            "audiobook",
            "Livres audio",
            "{chapitre}",
            "{album}",
            "{auteur}/{titre}/{piste} {chapitre}",
            "Antoine de Saint-Exupéry / Le Petit Prince / 01 Chapitre 1.mp3",
            "{auteur}/{titre} ({année})/{piste} - {chapitre}",
        ),
    ],
)
def test_folder_has_its_own_audio_template(
    tmp_path,
    locale,
    kind,
    label,
    token,
    foreign,
    custom,
    example,
    default,
):
    from playwright.sync_api import expect, sync_playwright

    root = tmp_path / "disk"
    first, second = root / "One", root / "Two"
    for folder in (first, second):
        folder.mkdir(parents=True)
    config = tmp_path / "config"
    config.mkdir()
    Settings(
        feature_choices=FILES_ON,
        library_folders=[LibraryFolder(first), LibraryFolder(second)],
    ).save(config / "settings.json")
    app = create_app(
        config, password="test-password-long", roots=(root,), monitor_verifications=False
    )
    delay_folders, waiting, release = Event(), Event(), Event()

    @app.middleware("http")
    async def delay_folder_response(request, call_next):
        response = await call_next(request)
        if request.url.path == "/api/files/organisation/folders" and delay_folders.is_set():
            waiting.set()
            await asyncio.to_thread(release.wait, 15)
        return response

    with Served(app) as url, sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(locale=locale)
        sign_in(page, url.rstrip("/"))
        headers = {"X-TorrentLinker": "1", "Origin": url.rstrip("/")}
        for folder in (first, second):
            result = page.request.post(
                url + "api/files/organisation/role",
                headers=headers,
                data={"path": str(folder), "role": "lib", "kind": "films"},
            )
            assert result.ok, result.text()
        shell_navigate(page, "files")
        panel = page.frame_locator("#files-frame")
        panel.locator('[data-tab="organisation"]').click()
        dialog = panel.get_by_role("dialog")
        panel.locator('[data-o="folders"]').click()
        for folder in (first, second):
            selector = dialog.locator(f'select[data-f="{folder}"]')
            expect(selector.locator(f'option[value="{kind}"]')).to_have_text(label)
            if folder == second:
                delay_folders.set()
            with page.expect_response(lambda r: r.url.endswith("/organisation/role") and r.ok):
                selector.select_option(label=label)
        assert waiting.wait(8), "The folder list was never requested"
        dialog.locator('[data-o="close"]').last.click()
        panel.locator('[data-o="settings"]').click()
        field = dialog.locator(f'input[data-f="{first}"]')
        other = dialog.locator(f'input[data-f="{second}"]')
        section = dialog.locator(f'.og-set:has(input[data-f="{first}"])')
        expect(field).to_have_value(default)
        expect(section.get_by_role("button", name=foreign, exact=True)).to_have_count(0)
        field.fill(custom.removesuffix(token))
        # Observe when the Files frame has processed the delayed response, including its redraw.
        field.evaluate("""() => {
            const done = event => {
                if (event.data?.type !== "files-response" || !event.data.value?.folders) return;
                removeEventListener("message", done);
                setTimeout(() => { document.documentElement.dataset.foldersReceived = "yes"; }, 0);
            };
            addEventListener("message", done);
        }""")
        release.set()
        expect(panel.locator("html")).to_have_attribute(
            "data-folders-received", "yes", timeout=8000
        )
        expect(field).to_be_focused()
        expect(field).to_have_value(custom.removesuffix(token))
        section.get_by_role("button", name=token, exact=True).click()
        expect(field).to_have_value(custom)
        expect(section.locator(".example")).to_contain_text(example)
        with page.expect_response(
            lambda r: (
                r.url.endswith("/organisation/template")
                and r.ok
                and r.request.post_data_json.get("template") == custom
                and not r.request.post_data_json.get("preview")
            )
        ):
            field.press("Tab")
        expect(other).to_have_value(default)
        page.reload()
        panel.locator('[data-tab="organisation"]').click()
        panel.locator('[data-o="settings"]').click()
        expect(field).to_have_value(custom)
        expect(other).to_have_value(default)
        section.locator('[data-o="tplreset"]').click()
        expect(field).to_have_value(default)
        browser.close()
