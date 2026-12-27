# ruff: noqa: E501  (inline JavaScript strings)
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
from tempfile import TemporaryDirectory, gettempdir
from unittest.mock import patch

import httpx
import uvicorn
from playwright.sync_api import expect, sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tests.shell_support import shell_navigate  # noqa: E402
from tests.test_profile import PROFILE  # noqa: E402
from tests.test_web_plan_execution import prepared, second_client  # noqa: E402
from torrentlinker.domain import Torrent  # noqa: E402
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
ENGLISH_ONLY = {"settings-downloads", "settings-search", "rss-editor", "library-web"}
# The English guides show no image for this screen.
FRENCH_ONLY: set[str] = set()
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
    "activity": "activity",
    "catalogue": "catalogue",
    "import-readarr": "import-readarr",
    "assistant-task": "assistant-task",
    "community-waitlist": "community-waitlist",
    "catalogue-fetch": "catalogue-fetch",
    "library-web": "library-web",
    "built-in-client": "client-integre",
    "move-torrents": "passer-torrents",
}


def local_only(connect):
    def guard(sock, address):
        if sock.family in (socket.AF_INET, socket.AF_INET6):
            host = address[0]
            if host != "localhost" and not ipaddress.ip_address(host).is_loopback:
                raise OSError("Documentation capture blocks external connections")
        return connect(sock, address)

    return guard


# Screens the guides show from the web folder: (name, language) -> file.
WEB_FILES = {
    ("library-web", "en"): "library-web.png",
    ("reseed-workspace", "en"): "reseed-workspace.png",
    ("reseed-workspace", "fr"): "reseed-workspace-fr.png",
    ("web-upload-details", "en"): "web-upload-details-en-dark.png",
    ("web-upload-details", "fr"): "web-upload-details-fr-dark.png",
    ("upload-guided", "en"): "upload-guided.png",
    ("reading-room-audio", "en"): "en/reading-room-audio.png",
    ("reading-room-audio", "fr"): "./reading-room-audio.png",
    ("jellyfin-approval", "en"): "en/jellyfin-approval.png",
    ("jellyfin-approval", "fr"): "./jellyfin-approval.png",
    ("radarr-import-preview", "fr"): "./radarr-import-preview-fr.png",
    ("web-active-players", "en"): "web-active-players-en.png",
    ("web-active-players", "fr"): "web-active-players-fr.png",
    ("c411-owner-notification", "en"): "en/c411-owner-notification.png",
    ("c411-owner-notification", "fr"): "./c411-owner-notification-fr.png",
    ("media-music-home", "en"): "en/media-music-home.png",
    ("media-music-home", "fr"): "./media-music-home.png",
    ("media-music-playlist", "en"): "en/media-music-playlist.png",
    ("media-music-playlist", "fr"): "./media-music-playlist.png",
    ("book-follow", "en"): "en/book-follow.png",
    ("book-follow", "fr"): "./book-follow.png",
    ("web-archive-confirmation", "en"): "web-archive-confirmation-en.png",
    ("web-archive-confirmation", "fr"): "web-archive-confirmation-fr.png",
}


BANNER = re.compile(
    r"unavailable|indisponible|API key|clé API|refused|refusé|failed|échoué|Loading…|Chargement…"
    r"|Something went wrong|Une erreur|No data|Aucune donnée|to get started|pour commencer",
    re.I,
)


def warn_banners(page, language, name):
    """Print any error or empty-state text on the page, so a shot never keeps one by accident."""
    for frame in page.frames:
        try:
            text = frame.evaluate("() => document.body.innerText")
        except Exception:
            continue
        for line in text.splitlines():
            if BANNER.search(line) and len(line) < 140:
                print(f"BANNER {language}/{name}: {line.strip()}")


# The capture's own temporary folder, the system one and the home folder, read at run time so no
# machine path is written here.
LEAKS = re.compile(
    "|".join(
        re.escape(str(p)) for p in {Path(gettempdir()), Path.home(), Path("/tmp")} if str(p) != "/"
    )
    + "|tl-guide-|pytest-of"
)


def clean_for_shot(page, language, name):
    """Neutral paths, no toast, and a hard stop if a machine path would still be visible."""
    import guide_scenarios

    guide_scenarios.neutralize(page)
    for frame in page.frames:
        frame.evaluate(
            "() => { if (!document.body) return;"
            " const s = document.createElement('style'); s.textContent = '.tl-toasts{display:none!important}';"
            " document.head.append(s);"
            " document.querySelectorAll('.tl-toasts > *').forEach(n => n.remove()); }"
        )
    time.sleep(0.3)
    for frame in page.frames:
        seen = frame.evaluate(
            "() => !document.body ? '' : document.body.innerText + ' ' + [...document.querySelectorAll('input, textarea')]"
            ".map(e => e.value).join(' ')"
        )
        leak = LEAKS.search(seen)
        if leak:
            raise SystemExit(f"{language}/{name}: a machine path would show: {leak.group(0)}")
    warn_banners(page, language, name)


def shoot(page, language, name, locator=None, pause=0.6):
    clean_for_shot(page, language, name)
    if (name, language) in WEB_FILES:
        (ROOT / "web").mkdir(exist_ok=True)
        time.sleep(pause)
        target = ROOT / "web" / WEB_FILES[(name, language)]
        if WEB_FILES[(name, language)].count("/"):  # a file of the plain guide folders
            target = ROOT / WEB_FILES[(name, language)]
        (locator or page).screenshot(path=str(target))
        return
    folder = ROOT / "en" if language == "en" else ROOT
    folder.mkdir(parents=True, exist_ok=True)
    file = str(folder / f"{NAMES[name] if language == 'fr' else name}.png")
    time.sleep(pause)
    if (language == "en" and name not in FRENCH_ONLY) or (
        language == "fr" and name not in ENGLISH_ONLY
    ):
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
    expect(buttons).to_have_count(14)
    buttons.nth(index).click()
    expect(panel.locator(".settings-form, .settings-card").first).to_be_visible()
    return panel


def match_footer(page, count):
    """The footer counts the Catalogue the cards show."""
    page.evaluate(
        "count => { catalogueUI.value = {...catalogueUI.value, count}; shellEnvironment(); }", count
    )
    time.sleep(0.5)


def demo_torrents(client, root):
    """Several torrents in different states, with real sizes, instead of one 4-byte row."""
    from dataclasses import replace

    gib = 1024**3
    downloads = Path(root) / "downloads"
    shows = (
        (
            "Example.Film.2024.1080p.WEB.H264-GRP",
            8.4,
            1.0,
            "uploading",
            2.31,
            0,
            1_400_000,
            "Films",
        ),
        ("Example.Series.S01.2160p.WEB-DL", 42.7, 1.0, "stalledUP", 1.08, 0, 0, "Series"),
        ("Example.Album.2023.FLAC", 0.62, 1.0, "uploading", 3.52, 0, 310_000, "Music"),
        (
            "Example.Documentary.2022.1080p",
            5.9,
            0.64,
            "downloading",
            0.0,
            18_500_000,
            120_000,
            "Films",
        ),
        ("Example.Novel.EPUB", 0.004, 1.0, "pausedUP", 0.87, 0, 0, "Books"),
        (
            "Example.Concert.2019.BluRay.1080p",
            23.1,
            0.18,
            "downloading",
            0.0,
            9_200_000,
            0,
            "Films",
        ),
        ("Example.Game.Collection.ISO", 14.6, 1.0, "stalledUP", 0.42, 0, 0, "Games"),
        ("Example.Series.S02.1080p.WEB", 18.3, 1.0, "pausedUP", 1.9, 0, 0, "Series"),
    )
    for number, (name, size, done, state, ratio, down, up, category) in enumerate(shows, 1):
        total = int(size * gib)
        client.by_hash[f"{number:x}" * 40] = Torrent(
            f"{number:x}" * 40,
            name,
            downloads,
            files={f"{name}/{name}.mkv": total},
            size=total,
            progress=done,
            state=state,
            tracker="https://tracker.example/announce",
            trackers=("https://tracker.example/announce",),
            category=category,
            ratio=ratio,
            download_rate=down,
            upload_rate=up,
            uploaded=int(total * ratio),
            downloaded=int(total * done),
            seeding_time=86400.0 * number,
            swarm_seeders=12 * number,
            eta=3600 if down else -1,
            added_at=1_790_000_000 - 86400 * number,
        )
    existing = client.by_hash["f" * 40]
    client.by_hash["f" * 40] = replace(
        existing,
        name="Example.Book.Collection.EPUB",
        size=int(1.4 * gib),
        state="stalledUP",
        category="Books",
        ratio=0.5,
    )


def queue_rows():
    """Six queued releases in different states, with real sizes."""
    gib = 1024**3
    spec = (
        ("Example.Film.2024.2160p.UHD.BluRay.x265", 38.2, "queued", "", 1.0, 9.0, 62.0),
        ("Example.Series.S03.1080p.WEB-DL", 21.4, "queued", "", 1.0, 6.0, 44.0),
        ("Example.Documentary.2022.1080p", 5.9, "sending", "", 1.0, 3.0, 25.0),
        ("Example.Concert.2019.BluRay.1080p", 23.1, "sent", "", 1.0, 5.0, 38.0),
        ("Example.Album.2023.FLAC", 0.62, "sent", "", 1.0, 1.0, 12.0),
        (
            "Example.Game.Collection.ISO",
            14.6,
            "failed",
            "The Torrent Client refused it.",
            1.0,
            4.0,
            30.0,
        ),
    )
    return [
        {
            "key": f"{number:064x}",
            "title": title,
            "size": int(size * gib),
            "status": status,
            "reason": reason,
            "tracker": "c411",
            "download_factor": factor,
            "free_download": False,
            "zen": zen,
            "note": note,
            "folder": "/data/downloads",
            "retry_safe": status == "failed",
            "category": 2000,
        }
        for number, (title, size, status, reason, factor, zen, note) in enumerate(spec, 1)
    ]


def queue_stub(route):
    """The Search workspace's queue and disk figures, answered with example values."""
    response = route.fetch()
    path = route.request.url.split("/workspace/")[1].split("?")[0]
    try:
        data = response.json()
    except ValueError:
        data = None
    if path == "state" and isinstance(data, dict):
        data["rows"] = queue_rows()
        data["active"] = None
    elif path == "forecast" and isinstance(data, dict):
        gib = 1024**3
        data["margin"] = {
            **data["margin"],
            "capacity": 250 * gib,
            "counted_margin": 250 * gib,
            "upload_credit": 250 * gib,
            "uploaded": 1200 * gib,
            "upload_actual": 1200 * gib,
            "downloaded": 800 * gib,
            "ceiling": 300 * gib,
        }
    route.fulfill(response=response, json=data) if data is not None else route.fulfill(
        response=response
    )


def demo_disk():
    """Round disk figures instead of what the capture machine really has."""
    import shutil
    from collections import namedtuple

    from torrentlinker import disk_report
    from torrentlinker.web import request_storage

    tib = 1024**4
    Usage = disk_report.Usage

    def usage(path):
        return Usage(4 * tib, int(2.5 * tib), int(1.5 * tib))

    Disk = namedtuple("usage", "total used free")  # noqa: PYI024

    def disk_usage(path):
        return Disk(4 * tib, int(2.5 * tib), int(1.5 * tib))

    return [
        patch.object(disk_report, "usage", usage),
        patch.object(request_storage, "usage", usage),
        patch.object(shutil, "disk_usage", disk_usage),
    ]


def community_state(folder, language="en"):
    """A scheduled community action, written through the real queue."""
    from torrentlinker.community import DEFAULTS, CommunityActions

    Path(folder).mkdir(parents=True, exist_ok=True)
    queue = CommunityActions(Path(folder), time.time)
    hashes = ("a" * 40, "b" * 40)
    queue.observe(
        "42",
        {
            "rules": {
                k: {"today": 0, "limit": 5, "cooldown": 30, "locked": False}
                for k in ("comment", "vote", "chat")
            },
            "page": 1,
            "channels": [
                {"id": 1, "name": "Général", "kind": "general"},
                {"id": 135, "name": "Classe", "kind": "class"},
            ],
            "candidates": [
                {"hash": hashes[0], "title": "Example.Film.2024.1080p"},
                {"hash": hashes[1], "title": "Example.Series.S01.1080p"},
            ],
        },
    )
    settings = {**DEFAULTS, "enabled": True}
    queue.settings("42", settings)
    titles = ("Example.Film.2024.1080p", "Example.Series.S01.1080p")
    texts = (
        ("Merci pour ce partage", "Très belle qualité, merci")
        if language == "fr"
        else ("Thanks for sharing this release", "Great quality, thank you")
    )
    for subject, title, text in zip(hashes, titles, texts, strict=True):
        identifier = queue.save(
            "42", {"kind": "comment", "subject": subject, "title": title, "content": text}
        )
        item = next(i for i in queue.state("42")["items"] if i["id"] == identifier)
        queue.control("42", identifier, "queue", item["revision"])
    return {**queue.state("42"), "paired": True}


def community(page, language, folder):
    state = community_state(Path(folder) / f"community-{language}", language)
    page.route(
        re.compile(r".*/api/community$"),
        lambda route: route.fulfill(json=state),
    )
    shell_navigate(page, "zen")
    page.locator("#zen-community-tab").click()
    panel = page.frame_locator("#community-frame")
    panel.locator("#community-app").wait_for()
    time.sleep(1.5)
    panel.get_by_role("button", name=re.compile("Inspect operation|Examiner l’opération")).click()
    panel.get_by_role("button", name=re.compile("Send now|Envoyer maintenant")).wait_for()
    time.sleep(0.8)
    shoot(page, language, "community-waitlist")
    panel.locator("#drawer").evaluate("dialog => dialog.close()")


def base(page, language):
    nav = page.frame_locator("#shell-navigation-frame")
    nav.locator("#language").select_option(language)
    nav.locator("#theme").select_option("dark")
    time.sleep(1)

    panel = section(page, SECTIONS["connections"])
    panel.get_by_role("tab").nth(0).click()
    shoot(page, language, "settings-connections")
    panel.get_by_role("tab").nth(3).click()
    shoot(page, language, "settings-clients")
    panel.get_by_role("tab").nth(2).click()
    panel.get_by_role("tab", name="Readarr").click()
    shoot(page, language, "import-readarr")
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
    page.locator("#zen-profile-tab").click()
    page.set_viewport_size({"width": 1700, "height": 1000})  # wide enough for every tile's note
    time.sleep(2)
    shoot(page, language, "zen")
    page.set_viewport_size({"width": 1440, "height": 1000})
    page.locator("#zen-plan-tab").click()
    plan = page.frame_locator("#plan-frame")
    expect(plan.locator("#plan-cached")).to_be_enabled()
    plan.locator("#plan-cached").check()
    plan.locator("#plan-min-count").fill("2")
    plan.locator("#plan-min-seeders").fill("1")
    shoot(page, language, "plan-controls")

    page.locator("#zen-catalogue-tab").click()
    time.sleep(1.5)
    shoot(page, language, "catalogue")

    shell_navigate(page, "library")
    shoot(page, language, "bibliotheque")
    page.route("**/api/search/workspace/**", queue_stub)
    shell_navigate(page, "search")
    shoot(page, language, "recherche")
    page.frame_locator("#search-frame").get_by_role("tab").nth(1).click()
    shoot(page, language, "file")
    shell_navigate(page, "upload")
    shoot(page, language, "upload")
    shell_navigate(page, "assistant")
    shoot(page, language, "assistant")
    page.frame_locator("#assistant-frame").get_by_role("tab").nth(1).click()
    time.sleep(1)
    shoot(page, language, "assistant-task")
    shell_navigate(page, "jobs")
    page.set_viewport_size({"width": 1440, "height": 1320})
    time.sleep(2)
    shoot(page, language, "activity")
    page.set_viewport_size({"width": 1440, "height": 1000})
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


CARDS_JS = """(env) => env.catalogue.cards.map((card, index) => {
    if (!card.fetchable) return card;
    if (index === 0)
        return { ...card, state: "year", ours: 41250, site: 63974, updated_at: Date.now() / 1000 - 3600 };
    return { ...card, state: "waiting", ours: card.ours || 1200, site: 4200 };
})"""


def catalogue_fetch(page, language, folder):
    """A fetch reading a capped category year by year, as the Catalogue tab shows it."""
    shell_navigate(page, "zen")
    page.locator("#zen-catalogue-tab").click()
    frame = page.frame_locator("#catalogue-frame")
    frame.locator(".category").first.wait_for()
    child = page.frame(name="catalogue-frame")
    cards_of = child.evaluate(f"() => ({CARDS_JS})(catalogueEnvironment)")
    total = sum(card.get("ours") or 0 for card in cards_of)  # the footer adds up the cards
    match_footer(page, total)
    time.sleep(1)
    page.evaluate("() => { window.catalogueEnvironment = () => {}; }")  # no later refresh
    child.evaluate(
        """([build, language, total]) => {
            const say = (en, fr) => (language === "fr" ? fr : en);
            const env = catalogueEnvironment;
            const cards = eval(build)(env);
            window.dispatchEvent(new CustomEvent("catalogue-environment", { detail: {
                ...env, running: true, yearPart: "2008", cards,
                catalogue: { ...env.catalogue, count: total, cards },
                phase: `${cards[0].name} · ${say("Year", "Année")} 2008 · page 7 · ${say("212 added", "212 ajoutés")}`,
                fraction: 0.42,
            } }));
        }""",
        [f"({CARDS_JS})", language, total],
    )
    time.sleep(0.8)
    shoot(page, language, "catalogue-fetch")


def scenarios(folder):
    """Screens with their own example data, each on its own server."""
    import guide_scenarios

    root = Path(folder) / "scenarios"
    guide_scenarios.library_review(root / "library", shoot)
    guide_scenarios.archive_confirmation(root / "archive", shoot)
    guide_scenarios.upload_screens(root / "upload", shoot)
    guide_scenarios.follow_book(root / "follows", shoot)
    guide_scenarios.reading_audio(root / "reading", shoot)
    guide_scenarios.jellyfin_approval(root / "jellyfin", shoot)
    guide_scenarios.radarr_preview(root / "radarr", shoot)
    guide_scenarios.active_players(root / "players", shoot)
    guide_scenarios.c411_notice(root / "notice", shoot)
    guide_scenarios.music_pages(root / "music", shoot)
    guide_scenarios.built_in_client(root / "builtin", shoot)


def torrents(page, language, folder=None):
    """The list with one torrent's details open beside it."""
    shell_navigate(page, "torrents")
    page.set_viewport_size({"width": 1440, "height": 760})
    page.frame_locator("#torrents-frame").locator("[data-open]").first.click()
    time.sleep(1.5)
    shoot(page, language, "torrents")
    page.set_viewport_size({"width": 1440, "height": 1000})


EXTRAS = {"torrents": torrents, "community": community, "catalogue": catalogue_fetch}


def capture(page, language, folder):
    """Every screen, or only those named on the command line while preparing one."""
    only = set(sys.argv[1:])
    page.goto(page.url.split("#")[0])  # drop the state the previous language's stubs left
    page.wait_for_function(
        "() => !document.querySelector('#workspace').hidden"
        " || document.querySelector('#login-password')?.offsetParent"
    )
    if page.locator("#login-password").is_visible():
        page.locator("#login-password").fill(PASSWORD)
        page.locator("#login-form button").click()
    page.locator("#workspace").wait_for(state="visible")
    if not only:
        base(page, language)
    if only == {"scenarios"}:
        return
    nav = page.frame_locator("#shell-navigation-frame")
    nav.locator("#language").select_option(language)
    nav.locator("#theme").select_option("dark")
    for name, function in EXTRAS.items():
        if not only or name in only:
            function(page, language, folder)


def main():
    connect = socket.socket.connect
    with TemporaryDirectory(prefix="tl-guide-") as temp:
        config, setup, client, _ = prepared(Path(temp))
        second_client(Path(temp), setup, client)
        demo_torrents(client, temp)
        setup.settings.theme = "dark"
        setup.save()
        setup.secrets.update({"indexer-api-key": "example-key"})
        profile = patch(
            "torrentlinker.profile.net.client",
            lambda **kw: httpx.Client(
                transport=httpx.MockTransport(
                    lambda request: httpx.Response(
                        200, json={**PROFILE, "username": "Demo account"}
                    )
                )
            ),
        )
        profile.start()
        # The sign-in window as the Docker image offers it, whatever this machine has.
        window = patch("torrentlinker.c411_window.missing", lambda: "")
        window.start()
        disk = demo_disk()
        for each in disk:
            each.start()
        setup.profile_workspace().refresh(setup.settings.indexer.url, "example-key")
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
                    page.hidden_prefix = str(temp)  # shown as /data in every shot
                    page.shown_prefix = "/data"
                    page.goto(f"http://127.0.0.1:{sock.getsockname()[1]}/")
                    page.locator("#login-password").fill(PASSWORD)
                    page.locator("#login-form button").click()
                    for language in ("en", "fr"):
                        capture(page, language, temp)
                    browser.close()
                if not sys.argv[1:] or "scenarios" in sys.argv[1:]:
                    scenarios(temp)
            finally:
                server.should_exit = True
                worker.join(5)
                profile.stop()
                window.stop()
                for each in disk:
                    each.stop()
    print("Captured the guide screens in English and French, dark theme, 1440x1000.")


if __name__ == "__main__":
    main()
