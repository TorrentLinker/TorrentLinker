"""The approved Community workspace, shared with the Web UI.

Qt renders only bundled assets. The channel exposes the owner Community service;
no browser session, arbitrary URL, filesystem or general API is exposed to JS.
"""

from __future__ import annotations

import json
import logging
import os
import re
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from PySide6.QtCore import QCoreApplication, QEvent, QObject, Qt, QUrl, Signal, Slot
from PySide6.QtGui import QCloseEvent, QDesktopServices, QGuiApplication, QHideEvent, QShowEvent
from PySide6.QtWidgets import QFileDialog, QLabel, QPushButton, QVBoxLayout, QWidget

from torrentlinker import i18n
from torrentlinker.community import message_library
from torrentlinker.profile_workspace import ProfileWorkspace

log = logging.getLogger(__name__)

if TYPE_CHECKING:
    from PySide6.QtWebEngineWidgets import QWebEngineView

ASSETS = Path(__file__).parents[1] / "web" / "static" / "community"


class ViewBridge(QObject):
    environment = Signal(str)

    def __init__(self, parent: QObject | None = None):
        super().__init__(parent)
        self.environment_value = "{}"

    @Slot()
    def ready(self) -> None:
        self.environment.emit(self.environment_value)


class CommunityBridge(ViewBridge):
    def __init__(
        self,
        workspace: ProfileWorkspace,
        parent: QObject | None,
        vote_sources: Callable[[], tuple[list, Any]] | None = None,
    ):
        super().__init__(parent)
        self.workspace = workspace
        # (client fetchers, c411 Catalogue) for bulk trust votes; unset where no client is known.
        self.vote_sources = vote_sources

    @Slot(str, str, result=str)
    def request(self, path: str, payload: str) -> str:
        try:
            body = json.loads(payload)
            if path == "community":
                result = self.workspace.community_state()
            elif path == "community/messages":
                result = {"entries": message_library()}
            elif path == "community/export" and isinstance(body, dict):
                text = body.get("text")
                if not isinstance(text, str) or len(text) > 10_000_000:
                    raise ValueError("Invalid history export.")
                filename, _ = QFileDialog.getSaveFileName(
                    None,
                    self.tr("Export community history"),
                    "torrentlinker-community-history.json",
                    "JSON (*.json)",
                )
                if filename:
                    Path(filename).write_text(text, encoding="utf-8")
                result = {"saved": bool(filename)}
            elif path in {
                "community/vote-candidates",
                "community/review-votes",
                "community/queue-votes",
            }:
                if self.vote_sources is None:
                    raise ValueError("Connect a Torrent Client to vote for several torrents.")
                from torrentlinker.trust_votes import owner_vote_action

                clients, catalogue = self.vote_sources()
                result = owner_vote_action(
                    self.workspace, clients, catalogue, path.split("/")[1], body
                )
            elif path in {
                "community/settings",
                "community/refresh",
                "community/save",
                "community/control",
            } and isinstance(body, dict):
                result = self.workspace.community_update(path.split("/")[1], body)
            else:
                raise ValueError("Unknown community operation.")
            return json.dumps({"data": result}, ensure_ascii=False)
        except (ValueError, TypeError, KeyError, OSError) as error:
            return json.dumps({"error": str(error)})


class BundledView(QWidget):
    def __init__(self, bridge: ViewBridge, assets: Path, channel_name: str, language: str = "en"):
        super().__init__()
        self.setProperty("ownsScrolling", True)
        self.assets = assets.resolve()
        self.channel_name = channel_name
        self.language = language
        self.bridge = bridge
        bridge.setParent(self)
        self.web: QWebEngineView | None = None
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(0, 0, 0, 0)
        # The lazy web view composites through Qt Quick. Adding the first one to a
        # shown raster window makes Qt destroy and recreate that native window,
        # which Wayland and X11 show as the app reopening. This hidden Qt Quick
        # widget makes the top level composite that way from its first show.
        from PySide6.QtQuickWidgets import QQuickWidget

        QQuickWidget(self).hide()

    @property
    def language(self) -> str:
        return i18n.pick_language(self._language)

    @language.setter
    def language(self, value: str) -> None:
        self._language = value

    def _load_view(self) -> None:
        # Load Chromium only when the Community tab is opened.
        # Wayland's GBM/Vulkan texture import can leave a live page entirely black.
        # This HTML workspace needs no GPU. Keep Qt's media/3D rendering unchanged.
        if QGuiApplication.platformName().startswith("wayland"):
            flags = os.environ.get("QTWEBENGINE_CHROMIUM_FLAGS", "")
            if "--disable-gpu" not in flags.split():
                os.environ["QTWEBENGINE_CHROMIUM_FLAGS"] = f"{flags} --disable-gpu".strip()
        from PySide6.QtWebChannel import QWebChannel
        from PySide6.QtWebEngineCore import (
            QWebEngineLoadingInfo,
            QWebEnginePage,
            QWebEngineSettings,
            QWebEngineUrlRequestInfo,
            QWebEngineUrlRequestInterceptor,
        )
        from PySide6.QtWebEngineWidgets import QWebEngineView

        assets = self.assets
        self_view = self

        class LocalAssets(QWebEngineUrlRequestInterceptor):
            def interceptRequest(self, info: QWebEngineUrlRequestInfo) -> None:
                url = info.requestUrl()
                allowed = (
                    url.toString() == "qrc:///qtwebchannel/qwebchannel.js"
                    or self_view.channel_name
                    in {"profile", "search", "assistant", "media", "documentation", "nowplaying"}
                    and re.match(r"^data:image/(png|jpeg|gif|webp);base64,", url.toString())
                    is not None
                    or url.isLocalFile()
                    and Path(url.toLocalFile()).resolve()
                    in {
                        assets / name
                        for name in (
                            "view.html",
                            "view.css",
                            "view.js",
                            "transfers.js",
                            "audit.js",
                            "tracker-updates.js",
                            "replacements.js",
                            "gone.js",
                            "transport.js",
                            "inspector.js",
                            "recovery.js",
                            "preparation.js",
                            "rules.js",
                            "results.js",
                            "release-score.js",
                            "indexers.js",
                            "connection-parts.css",
                            "connection-parts.js",
                            "irc.js",
                            "usenet.js",
                            "subtitles.js",
                            "media-servers.js",
                            "metadata.js",
                            "music.js",
                            "network.js",
                            "network.css",
                            "music.css",
                            "music-check.js",
                            "music-missing.js",
                            "cards.css",
                            "cards.js",
                            "music-pages.css",
                            "music-library.js",
                            "music-pages.js",
                            "music-playlists.js",
                            "music-player.js",
                            "explore.css",
                            "explore.js",
                            "features.js",
                            "journal.css",
                            "journal.js",
                            "webhooks.js",
                            "arr.js",
                            "arr-import.js",
                            "folder-import.js",
                            "seerr.js",
                            "arr-import.css",
                            "indexers.css",
                            "secrets.js",
                            "secrets.css",
                            "cross-seed.js",
                            "cross-seed.css",
                            "details.js",
                            "details.css",
                            "queue.js",
                            "browser.js",
                            "common.js",
                            "assistant.js",
                            "companion.js",
                            "agents.js",
                            "file-access.js",
                            "members.js",
                            "account.js",
                            "notifications.js",
                            "community-site.js",
                            "achievements.js",
                            "prerolls.js",
                            "prerolls.css",
                            "studio.js",
                            "ratings.js",
                            "requests.js",
                            "tracker-films.js",
                            "follows.js",
                            "tracker-series.js",
                            "replace.js",
                            "watch.js",
                            "center-navigation.js",
                        )
                    }
                    | {
                        assets.parent / "panel" / name
                        for name in (
                            "base.css",
                            "profile-cards.css",
                            "capacity-forecast.js",
                            "capacity-forecast.css",
                            "toast.js",
                            "toast.css",
                            "info.js",
                            "info.css",
                            "report.js",
                            "report.css",
                            "community-items.js",
                            "community-items.css",
                            "transport.js",
                            "i18n.js",
                            "media-flags.js",
                            "torrent-list.css",
                            "torrent-filters.js",
                            "file-access.js",
                            "file-access.css",
                            "follows.js",
                            "follows-kinds.js",
                            "override.css",
                            "override.js",
                            "follows.css",
                        )
                    }
                    or self_view.channel_name == "shell"
                    and url.isLocalFile()
                    and Path(url.toLocalFile()).resolve() == assets.parent / "favicon.svg"
                    or self_view.channel_name == "media"
                    and url.isLocalFile()
                    and Path(url.toLocalFile()).resolve() == assets.parent / "media.css"
                )
                if not allowed:
                    # A blocked page or script leaves the view blank: say which one.
                    log.warning("%s view blocked %s", self_view.channel_name, url.toString()[:200])
                info.block(not allowed)

        channel_name = self.channel_name
        host_view = self

        class LocalPage(QWebEnginePage):
            def javaScriptConsoleMessage(self, level, message, line, source):
                if level == QWebEnginePage.JavaScriptConsoleMessageLevel.ErrorMessageLevel:
                    name = source.rsplit("/", 2)[-2:]
                    log.warning("%s view: %s (%s:%s)", channel_name, message, "/".join(name), line)

            def createWindow(self, window_type):
                if channel_name != "upload":
                    return None
                from PySide6.QtWidgets import QDialog, QVBoxLayout

                dialog = QDialog(host_view)
                dialog.setWindowTitle("Postimages")
                dialog.resize(740, 720)
                view = QWebEngineView(dialog)
                # No WebChannel, file access or application bridge in remote content.
                page = QWebEnginePage(view)
                view.setPage(page)
                page.settings().setAttribute(
                    QWebEngineSettings.WebAttribute.LocalContentCanAccessFileUrls, False
                )
                layout = QVBoxLayout(dialog)
                layout.addWidget(view)
                page.windowCloseRequested.connect(dialog.close)
                dialog.finished.connect(lambda _: view.setUrl(QUrl("about:blank")))
                dialog.show()
                return page

            def acceptNavigationRequest(
                self,
                url: QUrl | str,
                navigation_type: QWebEnginePage.NavigationType,
                is_main_frame: bool,
            ) -> bool:
                target = QUrl(url)
                if (
                    channel_name == "search"
                    and navigation_type == QWebEnginePage.NavigationType.NavigationTypeLinkClicked
                    and target.scheme() in {"http", "https"}
                    and target.host()
                    and not target.userInfo()
                ):
                    QDesktopServices.openUrl(target)
                    return False
                if (
                    navigation_type == QWebEnginePage.NavigationType.NavigationTypeLinkClicked
                    and target.scheme() == "https"
                    and target.host() == "c411.org"
                    and re.fullmatch(r"/torrents/[a-fA-F0-9]{40}", target.path())
                    and not target.hasQuery()
                    and not target.hasFragment()
                ):
                    QDesktopServices.openUrl(target)
                    return False
                return (
                    target.isLocalFile()
                    and Path(target.toLocalFile()).resolve() == assets / "view.html"
                )

        self.web = QWebEngineView(self)
        page = LocalPage(self.web)
        self.interceptor = LocalAssets(page)
        page.setUrlRequestInterceptor(self.interceptor)
        self.web.setPage(page)
        settings = page.settings()
        for attribute in (
            QWebEngineSettings.WebAttribute.LocalContentCanAccessRemoteUrls,
            QWebEngineSettings.WebAttribute.JavascriptCanOpenWindows,
            QWebEngineSettings.WebAttribute.JavascriptCanAccessClipboard,
            QWebEngineSettings.WebAttribute.LocalStorageEnabled,
        ):
            settings.setAttribute(attribute, False)
        if self.channel_name == "upload":
            settings.setAttribute(QWebEngineSettings.WebAttribute.JavascriptCanOpenWindows, True)
        self.channel = QWebChannel(page)
        self.channel.registerObject(self.channel_name, self.bridge)
        page.setWebChannel(self.channel)
        self.web.loadFinished.connect(self.refresh)
        self._entry_url = QUrl.fromLocalFile(str(assets / "view.html"))
        self._renderer_stopped = False
        self._error_panel = QWidget(self)
        error_layout = QVBoxLayout(self._error_panel)
        error_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._error_message = QLabel(self._error_panel)
        self._error_message.setWordWrap(True)
        error_layout.addWidget(self._error_message)
        retry = QPushButton(QCoreApplication.translate("BundledView", "Retry"))
        retry.clicked.connect(self._open_entry)
        error_layout.addWidget(retry)
        self._layout.addWidget(self._error_panel)
        self._error_panel.hide()

        def load_changed(info: QWebEngineLoadingInfo) -> None:
            if (
                info.url() == self._entry_url
                and info.status() == QWebEngineLoadingInfo.LoadStatus.LoadFailedStatus
                and not self._renderer_stopped
            ):
                log.warning("%s view failed to load: %s", self.channel_name, info.errorString())
                self._show_error(
                    QCoreApplication.translate("BundledView", "The bundled page is unavailable.")
                )

        page.loadingChanged.connect(load_changed)
        page.renderProcessTerminated.connect(self._render_stopped)
        self._layout.addWidget(self.web)
        self._open_entry()

    def _open_entry(self) -> None:
        if self.web is not None:
            self._renderer_stopped = False
            self._error_panel.hide()
            self.web.show()
            self.web.setUrl(self._entry_url)

    def _show_error(self, message: str) -> None:
        if self.web is not None:
            self._error_message.setText(message)
            self.web.hide()
            self._error_panel.show()

    def _render_stopped(self, status, code: int) -> None:
        log.warning("%s view lost its render process: %s (%s)", self.channel_name, status, code)
        self._renderer_stopped = True
        self._show_error(self._renderer_message())

    def _renderer_message(self) -> str:
        return QCoreApplication.translate("BundledView", "The renderer for this page stopped.")

    def refresh(self) -> None:
        self.bridge.environment_value = json.dumps(
            {
                "language": self.language,
                "theme": "dark" if self.palette().window().color().lightness() < 128 else "light",
                "active": self.isVisible(),
            }
        )
        self.bridge.ready()

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        if self.web is None:
            self._load_view()
        self.refresh()

    def closeEvent(self, event: QCloseEvent) -> None:
        # pytest and shutdown can stop the event loop before deferred widget
        # destruction. Release the page before Qt destroys its shared profile.
        if self.web is not None:
            web = self.web
            self.web = None
            web.deleteLater()
            QCoreApplication.sendPostedEvents(web, QEvent.Type.DeferredDelete)
        super().closeEvent(event)

    def hideEvent(self, event: QHideEvent) -> None:
        super().hideEvent(event)
        self.refresh()

    def changeEvent(self, event: QEvent) -> None:
        super().changeEvent(event)
        if event.type() == QEvent.Type.PaletteChange and hasattr(self, "bridge"):
            self.refresh()


class CommunityView(BundledView):
    def __init__(
        self,
        workspace: ProfileWorkspace,
        language: str = "en",
        vote_sources: Callable[[], tuple[list, Any]] | None = None,
    ):
        self.workspace = workspace
        super().__init__(
            CommunityBridge(workspace, None, vote_sources), ASSETS, "community", language
        )
