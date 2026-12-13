"""Capture the signed-in release sandbox at a scenario's verified milestone."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from tests.shell_support import shell_navigate

if TYPE_CHECKING:
    from playwright.sync_api import Page


def release_screen(
    base_url: str, password: str, output: Path, view: str, ready: Callable[[Page], None]
) -> None:
    from playwright.sync_api import Route, sync_playwright

    origin = urlsplit(base_url)

    def same_origin(route: Route) -> None:
        url = urlsplit(route.request.url)
        if (url.scheme, url.netloc) == (origin.scheme, origin.netloc):
            route.continue_()
        else:
            route.abort()

    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        context = browser.new_context(
            base_url=base_url,
            viewport={"width": 1440, "height": 960},
            locale="fr-FR",
            service_workers="block",
        )
        try:
            context.route("**/*", same_origin)
            response = context.request.post(
                "/api/login",
                data={"password": password},
                headers={"X-TorrentLinker": "1"},
                max_redirects=0,
            )
            assert response.status == 200, f"Sandbox owner login returned {response.status}"
            page = context.new_page()
            page.goto("/")
            shell_navigate(page, view)
            ready(page)
            output.parent.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(output), animations="disabled")
        finally:
            context.close()
            browser.close()
