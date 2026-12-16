"""Capture the guide screenshots from the shared Web UI with isolated example data.

Run .venv/bin/python scripts/capture_guide_ui.py from the repository root.
Requires development dependencies and Playwright Chromium. No real accounts or
clients are used; outbound connections are blocked. Dark theme; English images go
to docs/guide/images/en, French ones to docs/guide/images (same file names).
Screens that need richer data than the example fixture (Upload review, Media
players, Assistant tasks, import previews) are not produced here.
"""

import ipaddress
import re
import socket
import sys
import threading
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import uvicorn
from playwright.sync_api import expect, sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tests.shell_support import shell_navigate  # noqa: E402
from tests.test_web_plan_execution import prepared, second_client  # noqa: E402
from torrentlinker.web.app import create_app  # noqa: E402

ROOT = Path(__file__).resolve().parents[1] / "docs/guide/images"
PASSWORD = "documentation-only-password"
# Settings sections by position: the labels change with the language.
SECTIONS = {
    "connections": 0,
    "agents": 2,
    "folders": 5,
    "downloads": 6,
    "paths": 7,
    "search": 8,
    "score": 9,
}
# (English name, French name) of the same screen.
# The French guides show no image for these screens.
ENGLISH_ONLY = {"settings-downloads", "settings-search", "rss-editor"}
NAMES = {
    "settings-connections": "connexions",
    "settings-clients": "clients",
    "settings-downloads": "settings-downloads",
    "settings-paths": "chemins",
    "settings-search": "settings-search",
    "release-score-equipment": "release-score-equipment",
    "plan-controls": "plan",
    "bibliotheque": "bibliotheque",
    "ajouter-dossier": "ajouter-dossier",
    "zen": "zen",
    "recherche": "recherche",
    "file": "file",
    "upload": "upload",
    "torrents": "torrents",
    "documentation": "documentation",
    "assistant": "assistant",
    "agent-access": "agent-access",
    "rss-editor": "rss-editor",
}


def local_only(connect):
    def guard(sock, address):
        if sock.family in (socket.AF_INET, socket.AF_INET6):
            host = address[0]
            if host != "localhost" and not ipaddress.ip_address(host).is_loopback:
                raise OSError("Documentation capture blocks external connections")
        return connect(sock, address)

    return guard


def shoot(page, language, name, locator=None):
    folder = ROOT / "en" if language == "en" else ROOT
    folder.mkdir(parents=True, exist_ok=True)
    file = str(folder / f"{NAMES[name] if language == 'fr' else name}.png")
    time.sleep(0.6)
    if language == "en" or name not in ENGLISH_ONLY:
        (locator or page).screenshot(path=file)
    # The same screens, as the web pages of the guides show them.
    web = {"torrents": "torrents", "agent-access": "agent-access"}.get(name)
    if web:
        (ROOT / "web").mkdir(exist_ok=True)
        (locator or page).screenshot(path=str(ROOT / "web" / f"{web}-{language}.png"))


def section(page, index):
    shell_navigate(page, "setup")
    panel = page.frame_locator("#settings-frame")
    buttons = panel.locator("#settings-navigation button")
    expect(buttons).to_have_count(13)
    buttons.nth(index).click()
    expect(panel.locator(".settings-form, .settings-card").first).to_be_visible()
    return panel


def capture(page, language):
    nav = page.frame_locator("#shell-navigation-frame")
    nav.locator("#language").select_option(language)
    nav.locator("#theme").select_option("dark")
    time.sleep(1)

    panel = section(page, SECTIONS["connections"])
    panel.get_by_role("tab").nth(0).click()
    shoot(page, language, "settings-connections")
    panel.get_by_role("tab").nth(3).click()
    shoot(page, language, "settings-clients")
    panel = section(page, SECTIONS["downloads"])
    shoot(page, language, "settings-downloads")
    panel = section(page, SECTIONS["paths"])
    shoot(page, language, "settings-paths")
    panel = section(page, SECTIONS["score"])
    page.keyboard.press("Escape")
    shoot(page, language, "settings-search")
    equipment = panel.locator("details").filter(
        has=panel.locator("summary", has_text=re.compile("Your equipment|Votre équipement"))
    )
    equipment.locator("summary").click()
    equipment.scroll_into_view_if_needed()
    if language == "en":
        equipment.screenshot(path=str(ROOT / "en" / "release-score-equipment.png"))
    panel = section(page, SECTIONS["agents"])
    shoot(page, language, "agent-access")
    panel = section(page, SECTIONS["folders"])
    shoot(page, language, "ajouter-dossier")

    shell_navigate(page, "zen")
    shoot(page, language, "zen")
    page.locator("#zen-plan-tab").click()
    plan = page.frame_locator("#plan-frame")
    expect(plan.locator("#plan-cached")).to_be_enabled()
    plan.locator("#plan-cached").check()
    plan.locator("#plan-min-count").fill("2")
    plan.locator("#plan-min-seeders").fill("1")
    shoot(page, language, "plan-controls")

    shell_navigate(page, "library")
    shoot(page, language, "bibliotheque")
    shell_navigate(page, "search")
    shoot(page, language, "recherche")
    page.frame_locator("#search-frame").get_by_role("tab").nth(1).click()
    shoot(page, language, "file")
    shell_navigate(page, "upload")
    shoot(page, language, "upload")
    shell_navigate(page, "torrents")
    shoot(page, language, "torrents")
    shell_navigate(page, "assistant")
    shoot(page, language, "assistant")
    shell_navigate(page, "feeds")
    feeds = page.frame_locator("#feeds-frame")
    feeds.get_by_role("button").filter(
        has_text=re.compile("New subscription|Nouvel abonnement")
    ).first.click()
    shoot(page, language, "rss-editor")
    page.keyboard.press("Escape")
    shell_navigate(page, "documentation")
    docs = page.frame_locator("#documentation-frame")
    docs.locator("#guide-content h1").wait_for()
    shoot(page, language, "documentation")


def main():
    connect = socket.socket.connect
    with TemporaryDirectory(prefix="tl-guide-") as temp:
        config, setup, client, _ = prepared(Path(temp))
        second_client(Path(temp), setup, client)
        setup.settings.theme = "dark"
        setup.save()
        app = create_app(
            config, password=PASSWORD, service_override=setup, monitor_verifications=False
        )
        with patch.object(socket.socket, "connect", local_only(connect)), socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            sock.listen()
            server = uvicorn.Server(uvicorn.Config(app, log_level="error"))
            worker = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
            worker.start()
            try:
                for _ in range(400):
                    if server.started:
                        break
                    time.sleep(0.025)
                assert server.started
                with sync_playwright() as pw:
                    browser = pw.chromium.launch()
                    page = browser.new_page(viewport={"width": 1440, "height": 1000})
                    page.goto(f"http://127.0.0.1:{sock.getsockname()[1]}/")
                    page.locator("#login-password").fill(PASSWORD)
                    page.locator("#login-form button").click()
                    for language in ("en", "fr"):
                        capture(page, language)
                    browser.close()
            finally:
                server.should_exit = True
                worker.join(5)
    print("Captured the guide screens in English and French, dark theme, 1440x1000.")


if __name__ == "__main__":
    main()
