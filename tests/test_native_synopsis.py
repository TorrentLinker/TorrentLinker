"""Keyboard scrolling in the desktop Media banner while its status refreshes."""

import threading


def test_synopsis_keeps_native_end_and_home_during_refresh(qtbot, tmp_path, request):
    from tests.webengine_support import isolated_webengine_render

    if isolated_webengine_render(request):
        return
    from PySide6.QtCore import Qt

    from tests.test_community_interfaces import js, wait_js
    from torrentlinker.config import Settings
    from torrentlinker.domain import LibraryFolder
    from torrentlinker.gui.media_browser import MediaBrowserPanel
    from torrentlinker.web.app import create_app

    library = tmp_path / "library"
    library.mkdir()
    (library / "Film.2020.mp4").write_bytes(b"fixture")
    synopsis_text = "A long synopsis. " * 500
    (library / "movie.nfo").write_text(
        f"<movie><title>Film</title><plot>{synopsis_text}</plot></movie>"
    )
    config = tmp_path / "config"
    config.mkdir()
    Settings(library_folders=[LibraryFolder(library)]).save(config / "settings.json")
    app = create_app(
        config, roots=(library,), password="local-test-password", monitor_verifications=False
    )
    agent = app.state.agent_service
    agent.media.scan("default", threading.Event(), lambda _: None)
    view = MediaBrowserPanel(lambda: agent, lambda: "default")
    qtbot.addWidget(view)
    view.resize(1280, 900)
    view.show()
    view.activate()
    try:
        synopsis = "document.querySelector('.media-feature-description')"
        wait_js(qtbot, view, f"{synopsis}?.scrollHeight > {synopsis}?.clientHeight")
        view.web.setFocus()
        js(
            qtbot,
            view,
            f"""(() => {{
            const node = {synopsis};
            node.focus();
            node.addEventListener('keydown', () => requestAnimationFrame(() => {{
                mediaRenderFeature();
                window.synopsisRefreshFinished = true;
            }}), {{once: true}});
        }})()""",
        )
        qtbot.keyClick(view.web.focusProxy(), Qt.Key.Key_End)
        wait_js(qtbot, view, "window.synopsisRefreshFinished === true")
        wait_js(
            qtbot,
            view,
            f"((node) => document.activeElement === node && node.scrollTop > 0 "
            f"&& node.scrollTop >= node.scrollHeight - node.clientHeight - 1)({synopsis})",
        )
        qtbot.keyClick(view.web.focusProxy(), Qt.Key.Key_Home)
        wait_js(qtbot, view, f"{synopsis}.scrollTop === 0")
    finally:
        view.close()
