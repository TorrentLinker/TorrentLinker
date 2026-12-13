"""Release screenshots show the requested signed-in screen after its data loads."""

import os

import pytest

from tests.test_arr_import_browser import served  # noqa: F401

pytestmark = pytest.mark.skipif(os.getenv("TL_WEB_BROWSER") != "1", reason="opt-in browser test")


def test_capture_waits_for_the_radarr_panel(served, tmp_path):  # noqa: F811
    from PIL import Image

    from tests.release_evidence import release_screen

    _, base, _ = served
    target = tmp_path / "evidence" / "radarr.png"

    def show_radarr(page):
        panel = page.frame_locator("#settings-frame")
        panel.get_by_role("tab", name="Imports", exact=True).click()
        panel.get_by_role("tab", name="Radarr", exact=True).click()
        panel.get_by_role("button", name="Simuler l’importation").wait_for()

    release_screen(base, "test-password-long", target, "setup", show_radarr)
    with Image.open(target) as capture:
        assert capture.format == "PNG"
        assert capture.size == (1440, 960)
