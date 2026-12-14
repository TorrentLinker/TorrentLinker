"""L16: another browser controls the film, and a Shared Screen remembers its viewer."""

from __future__ import annotations

import json
import os
import re
from urllib.parse import urlsplit

import pytest

from tests.release_playback import playback  # noqa: F401
from tests.shell_support import media_option, shell_navigate
from tests.test_release_live import ENV, LIVE, until
from tests.test_web_media_browser import media_locator, open_video_grid, watch_control

pytestmark = pytest.mark.skipif(
    not LIVE or os.getenv("TL_WEB_BROWSER") != "1",
    reason="requires the local Chromium release sandbox",
)


def context_for(browser, base):
    origin = urlsplit(base)
    context = browser.new_context(base_url=base, locale="fr-FR", service_workers="block")

    def only_sandbox(route):
        url = urlsplit(route.request.url)
        if (url.scheme, url.netloc) == (origin.scheme, origin.netloc):
            route.continue_()
        else:
            route.abort()

    context.route("**/*", only_sandbox)
    return context


def sign_in(context, screen=None):
    login = {"password": ENV["TL_REL_PASSWORD"]}
    if screen:
        login["screen"] = screen
    response = context.request.post(
        "/api/login", data=login, headers={"X-TorrentLinker": "1"}, max_redirects=0
    )
    assert response.status == 200
    page = context.new_page()
    page.goto("/")
    return page


def play_movie(page, movie):
    from playwright.sync_api import expect

    open_video_grid(page)
    card = media_locator(page, ".media-card").filter(has_text=movie["title"])
    card.get_by_role("button", name="Lire", exact=True).click()
    player = page.locator("#media-video")
    expect(player).to_have_attribute("data-media-id", movie["id"])
    page.wait_for_function("""() => {
        const p = document.querySelector('#media-video');
        return !p.paused && p.videoWidth > 0 && p.currentTime >= 0.3;
    }""")
    return player


def test_remote_controls_on_a_playing_film(playback):  # noqa: F811
    from playwright.sync_api import expect, sync_playwright

    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=["--autoplay-policy=no-user-gesture-required"])
        with (
            context_for(browser, playback.url) as output,
            context_for(browser, playback.url) as remote,
        ):
            tv = sign_in(output)
            shell_navigate(tv, "media")
            player = play_movie(tv, playback.movie)
            phone = sign_in(remote)
            phone.set_viewport_size({"width": 390, "height": 844})
            shell_navigate(phone, "media")
            media_option(phone, "#media-live-players").click()
            dialog = phone.get_by_role("dialog", name="Lecteurs actifs")
            card = dialog.get_by_role("article").filter(has_text=playback.movie["title"])
            expect(card).to_contain_text("En lecture")
            card.get_by_role("button", name="Pause", exact=True).click()
            expect(player).to_have_js_property("paused", True)
            expect(card).to_contain_text("En pause")
            paused_at = player.evaluate("p => p.currentTime")
            volume = card.get_by_role("slider", name="Volume")
            volume.focus()
            volume.press("Home")
            expect(player).to_have_js_property("volume", 0)
            phone.screenshot(path=playback.proof / "lecteurs-actifs.png", animations="disabled")
            card.get_by_role("button", name="Lecture", exact=True).click()
            tv.wait_for_function(
                """at => {
                const p = document.querySelector('#media-video');
                return !p.paused && p.currentTime > at + 0.5;
            }""",
                arg=paused_at,
            )
            played_at = player.evaluate("p => p.currentTime")
            card.get_by_role("button", name="Arrêter").click()
            expect(player).not_to_have_attribute("src", re.compile(".+"))
            expect(player).to_have_js_property("paused", True)
            expect(card).to_have_count(0)
            (playback.proof / "lecteurs-actifs.json").write_text(
                json.dumps(
                    {
                        "film": playback.movie["title"],
                        "pause_s": paused_at,
                        "volume": 0,
                        "reprise_s": played_at,
                        "lecteur_arrete": True,
                    },
                    indent=2,
                )
            )
        browser.close()


def test_shared_screen_resumes_actual_subtitled_film(playback):  # noqa: F811
    from playwright.sync_api import expect, sync_playwright

    screen = "Salon"
    viewer = "Famille"
    playback.owner.post("/api/account/pin", {"password": ENV["TL_REL_PASSWORD"], "pin": "1357"})
    profiles = playback.owner.post(
        "/api/account/viewers/new", {"name": viewer, "permissions": ["films", "media-center"]}
    )["profiles"]
    [viewer_id] = [profile["id"] for profile in profiles if profile["name"] == viewer]
    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=["--autoplay-policy=no-user-gesture-required"])
        with context_for(browser, playback.url) as original:
            page = sign_in(original, screen)
            picker = page.locator("#who-screen")
            picker.get_by_role("button", name=viewer, exact=True).click()
            picker.get_by_role("button", name="Ouvrir Médias").click()
            player = play_movie(page, playback.movie)
            watch_control(page, "#watch-settings").click()
            menu = media_locator(page, "#watch-settings-menu")
            menu.get_by_role("menuitem", name=re.compile("Sous-titres")).click()
            choices = menu.get_by_role("menuitemradio")
            expect(choices).to_have_count(2)
            choices.nth(1).click()
            seek = watch_control(page, "#watch-seek")
            seek.fill("15")
            seek.dispatch_event("change")
            page.wait_for_function("""() => {
                const p = document.querySelector('#media-video');
                return !p.paused && p.currentTime >= 15 && p.textTracks[0]?.mode === 'showing';
            }""")
            watch_control(page, "#watch-toggle").click()
            expect(player).to_have_js_property("paused", True)
            stopped_at = player.evaluate("p => p.currentTime")

            def saved_playback():
                response = original.request.get("/api/media/screen-resume")
                assert response.ok
                state = response.json()["playback"]
                if (
                    state
                    and state["current_id"] == playback.movie["id"]
                    and state["paused"]
                    and abs(state["position"] - stopped_at) < 1
                    and state["tracks"].get("subtitles")
                ):
                    return state
                return None

            stored = until(
                saved_playback, "No actual paused heartbeat with the chosen subtitle", 20
            )
            track = stored["tracks"]["subtitles"]
            assert track["language"] == "en"
            cookies = [c for c in original.cookies() if c["name"] == "tl_session"]
            assert len(cookies) == 1
        with context_for(browser, playback.url) as reopened:
            reopened.add_cookies(cookies)
            page = reopened.new_page()
            page.goto("/")
            expect(page.locator("body")).to_have_class(re.compile("media-center-mode"))
            player = page.locator("#media-video")
            expect(player).to_have_attribute("data-media-id", playback.movie["id"])
            page.wait_for_function(
                """expected => {
                const p = document.querySelector('#media-video');
                return p.paused && p.videoWidth > 0 && Math.abs(p.currentTime - expected.at) < 1 &&
                  [...p.textTracks].some(t => t.mode === 'showing' &&
                    t.language === expected.lang && t.label === expected.label);
            }""",
                arg={"at": stopped_at, "lang": track["language"], "label": track["label"]},
            )
            profile = reopened.request.get("/api/screen").json()
            assert (profile["name"], profile["current"]) == (screen, viewer_id)
            resumed_at = player.evaluate("p => p.currentTime")
            page.screenshot(
                path=playback.proof / "reprise-ecran-partage.png", animations="disabled"
            )
            (playback.proof / "reprise-ecran-partage.json").write_text(
                json.dumps(
                    {
                        "ecran": screen,
                        "profil": viewer,
                        "film": playback.movie["title"],
                        "avant_fermeture_s": stopped_at,
                        "reprise_s": resumed_at,
                        "sous_titre": track["label"],
                        "langue": track["language"],
                        "en_pause": True,
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
        browser.close()
