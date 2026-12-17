"""Desktop bridge for the bundled owner Settings editor."""

from __future__ import annotations

import json
from pathlib import Path

from pydantic import ValidationError
from PySide6.QtCore import QCoreApplication, Signal, Slot
from PySide6.QtWidgets import QVBoxLayout, QWidget
from shiboken6 import isValid

from torrentlinker.gui.community_view import BundledView, ViewBridge
from torrentlinker.gui.tasks import run_in_background
from torrentlinker.i18n import pick_language
from torrentlinker.settings_workspace import SettingsWorkspace, explain_validation


class SettingsBridge(ViewBridge):
    response = Signal(int, str)

    def __init__(self, view: SettingsView):
        super().__init__()
        self.view = view

    @Slot(int, str, str)
    def requestAsync(self, identifier: int, action: str, payload: str) -> None:
        view = self.view
        workspace = view.workspace
        view.pending += 1

        def done(value):
            view.pending -= 1
            if not isValid(self):
                return
            self.response.emit(identifier, json.dumps({"data": value}))
            if action in {"save", "clients", "indexers", "connections-api", "set-feature"} or (
                action == "storage"
                and body.get("action")
                in {"save", "download", "mapping", "remove", "remove-mapping", "categories"}
            ):
                view.changed.emit()
                view.refresh()

        def failed(error):
            view.pending -= 1
            if isinstance(error, ValidationError):
                error = ValueError(explain_validation(error))
            if isValid(self):
                self.response.emit(
                    identifier, json.dumps({"error": workspace.setup.secrets.redact(str(error))})
                )

        try:
            body = json.loads(payload)
            if (
                not isinstance(body, dict)
                or body.pop("_client", None) != workspace.setup.settings.active_client_id
            ):
                raise ValueError("The target client changed. Reopen Settings.")
            if action == "section":
                view.section = str(body.get("section", "connections"))
                done(None)
                return
            if action == "select-client":
                root = workspace.setup._root or workspace.setup
                view.workspace = SettingsWorkspace(root.for_client(body["client_id"]))
                view.section = "connections"
                view.refresh()
                done(None)
                return
            if action == "diagnostics":
                view.diagnostics_requested.emit()
                done(None)
                return
            if action == "save-text":
                from PySide6.QtWidgets import QFileDialog

                from torrentlinker.web.security import atomic_private

                name = Path(str(body.get("name", "torrentlinker.txt"))).name
                path, _ = QFileDialog.getSaveFileName(
                    view, QCoreApplication.translate("SettingsView", "Save"), name, "Text (*.txt)"
                )
                if path:
                    atomic_private(Path(path), str(body.get("text", "")).encode("utf-8"))
                done(None)
                return
            if action == "open-url":
                from PySide6.QtCore import QUrl
                from PySide6.QtGui import QDesktopServices

                url = str(body.get("url", ""))
                if not url.startswith("https://github.com/TorrentLinker/TorrentLinker/issues/new"):
                    raise ValueError("This address cannot be opened from here.")
                QDesktopServices.openUrl(QUrl(url))
                done(None)
                return
            if action == "choose-folder":
                from torrentlinker.gui.settings_common import choose_directory

                path = choose_directory(
                    view,
                    QCoreApplication.translate("SettingsView", "Choose folder"),
                    body.get("path", ""),
                )
                done(path)
                return
            if action == "save-token":
                from PySide6.QtWidgets import QFileDialog

                path, _ = QFileDialog.getSaveFileName(
                    view,
                    QCoreApplication.translate("SettingsView", "Save token"),
                    "torrentlinker-token.txt",
                    "Text (*.txt)",
                )
                if path and body.get("token"):
                    from torrentlinker.web.security import atomic_private

                    atomic_private(Path(path), (str(body["token"]) + "\n").encode("utf-8"))
                done(None)
                return
            elif action == "journal":
                if view.journal is None:
                    raise ValueError("The Journal is unavailable.")
                journal = view.journal()

                def work():
                    return journal.request(
                        body["path"], body.get("body"), body.get("method", "GET")
                    )
            elif action == "agents":
                from torrentlinker.agent.settings_panel import AgentSettingsService

                if view.agent_service is None:
                    raise ValueError("Agent access is unavailable.")
                service = view.agent_service()

                def work():
                    return AgentSettingsService(service, view.queue_approval).request(
                        body["path"], body.get("body"), body.get("method", "GET")
                    )
            elif action == "community-site":
                from torrentlinker.community_site import SITE_URL, community_site

                if body.get("action") == "save-ledger":
                    from PySide6.QtWidgets import QFileDialog

                    from torrentlinker.web.security import atomic_private

                    path, _ = QFileDialog.getSaveFileName(
                        view, "Save private ledger", "torrentlinker-ledger.json", "JSON (*.json)"
                    )
                    if path:
                        document = body.get("value", {}).get("document", {})
                        atomic_private(Path(path), json.dumps(document).encode("utf-8"))
                    done(None)
                    return
                if body.get("action") == "open":
                    from PySide6.QtCore import QUrl
                    from PySide6.QtGui import QDesktopServices

                    page = body.get("value", {}).get("page")
                    if page not in {"link", "account", "achievements"}:
                        raise ValueError("Unknown community page.")
                    if page in {"account", "achievements"}:
                        page = f"space/{page}"
                    language = pick_language(workspace.setup.settings.language)
                    QDesktopServices.openUrl(QUrl(f"{SITE_URL}/{language}/{page}"))
                    done(None)
                    return

                site = (
                    view.community_service()
                    if view.community_service is not None
                    else community_site(workspace.setup)
                )

                def work():
                    return site.request(body.get("action", "state"), body.get("value", {}))
            elif action == "companion":
                if view.companion_action is None:
                    raise ValueError("Companion controls are unavailable.")
                done(view.companion_action(body))
                return
            elif action == "assistant":
                from torrentlinker.assistant.settings_panel import AssistantSettingsService

                if view.assistant_service is None:
                    raise ValueError("Assistant service is unavailable.")
                service = view.assistant_service()

                def work():
                    from fastapi.encoders import jsonable_encoder

                    return jsonable_encoder(
                        AssistantSettingsService(service).request(
                            body["path"], body.get("body"), body.get("method", "GET")
                        )
                    )
            elif action == "arr":
                from torrentlinker.arr_sources import ArrConnections, SourceConnection

                if body.get("action") == "download-preview":
                    from PySide6.QtWidgets import QFileDialog

                    from torrentlinker.web.security import atomic_private

                    path, _ = QFileDialog.getSaveFileName(
                        view,
                        "Save import preview",
                        "torrentlinker-import-preview.json",
                        "JSON (*.json)",
                    )
                    if path:
                        atomic_private(
                            Path(path), json.dumps(body["value"], ensure_ascii=False).encode()
                        )
                    done(None)
                    return

                operation = body.get("action")
                app = body.get("app")
                if operation != "state" and app not in {
                    "sonarr",
                    "radarr",
                    "lidarr",
                    "whisparr",
                    "readarr",
                    "mylar",
                    "kapowarr",
                }:
                    raise ValueError("Unknown source application.")
                # Acquiring the importer can start the desktop service and refresh this Qt view.
                # Only its network and database work belongs on the worker.
                importer = (
                    view.arr_importer()
                    if operation in {"import", "import-status", "download-clients", "rollback"}
                    else None
                )

                if operation in {"import", "rollback"}:
                    # An interrupted import can already have saved some settings.
                    view.changed.emit()

                def work():
                    if importer is not None:
                        if operation == "import":
                            if app in {"readarr", "mylar", "kapowarr"}:
                                value = body.get("value", {})
                                return importer.run(
                                    app, roots=value.get("roots"), config=value.get("config", "")
                                )
                            confirm = bool(body.get("value", {}).get("confirm_disable_clients"))
                            return importer.run(app, confirm_disable_clients=confirm)
                        if operation == "import-status":
                            return importer.status(app)
                        if operation == "rollback":
                            return importer.rollback(app, str(body["value"]["run_id"]))
                        return importer.download_clients(app)
                    connections = ArrConnections(workspace.setup)
                    if operation == "state":
                        return connections.visible()
                    if operation == "preview":
                        return connections.preview(app)
                    if operation == "disconnect":
                        return connections.disconnect(app)
                    if operation in {"test", "connect"}:
                        return connections.connect(
                            app, SourceConnection(**body["value"]), save=operation == "connect"
                        )
                    raise ValueError("Unknown source operation.")
            elif action == "indexers":
                from torrentlinker.indexers_panel import IndexersPanel

                def work():
                    return IndexersPanel(workspace.setup).request(
                        body["path"], body.get("body"), body.get("method", "GET")
                    )
            elif action == "connections-api":
                from torrentlinker.connections_panel import ConnectionsPanel

                path = body["path"]
                control = None
                if path == "irc" or path.startswith("indexers/"):
                    service = view.agent_service() if view.agent_service is not None else None
                    if service is not None:
                        control = service.feed_control

                def work():
                    return ConnectionsPanel(workspace.setup, control).request(
                        body["path"], body.get("body"), body.get("method", "GET")
                    )
            elif action == "features":
                work = workspace.setup.feature_settings
            elif action == "set-feature":

                def work():
                    workspace.setup.set_feature(body["name"], body["enabled"])
                    return workspace.setup.feature_settings()
            elif action == "snapshot":
                work = workspace.snapshot
            elif action == "file-access":
                if view.agent_service is None:
                    raise ValueError("File access is unavailable.")
                service = view.agent_service().torrents_workspace
                operation = body.get("action")
                if operation not in {"snapshot", "discover", "save", "check", "browse", "remove"}:
                    raise ValueError("Unknown file-access operation")
                path = (
                    "transfer-remote-browse"
                    if operation == "browse"
                    else "transfer-access-" + operation
                )
                values = {
                    **body.get("value", {}),
                    "client_id": workspace.setup.settings.active_client_id,
                }

                def work():
                    return service.request(path, values)
            elif action == "save":

                def work():
                    return workspace.save(body["group"], body["value"])
            elif action == "reveal":

                def work():
                    return {"value": workspace.reveal(body.get("secret", ""))}
            elif action == "test-connection":

                def work():
                    return workspace.test_connection(body["group"], body.get("value", {}))
            elif action == "storage":

                def work():
                    value = body.get("value", {})
                    # An explicit owner edit may introduce a desktop folder. The
                    # candidate lasts only for validation of this request.
                    with workspace.setup.lock:
                        setup = workspace.setup
                        if hasattr(setup, "_folder_candidate") and value.get("local"):
                            setup._folder_candidate = Path(value["local"]).expanduser().resolve()
                        try:
                            return workspace.storage(body["action"], value)
                        finally:
                            if hasattr(setup, "_folder_candidate"):
                                setup._folder_candidate = None
            elif action == "clients":

                def work():
                    if view.agent_approvals:
                        raise ValueError(
                            "Close Settings to finish the queued Agent approvals first."
                        )
                    return workspace.clients(body["action"], body["value"])
            else:
                raise ValueError("Unknown Settings operation.")
            run_in_background(work, done, failed, coordinate=action != "file-access")
        except Exception as error:
            failed(error)


class SettingsView(BundledView):
    changed = Signal()
    diagnostics_requested = Signal()

    def arr_importer(self):
        if self._arr_importer is None:
            raise ValueError("The import is unavailable.")
        return self._arr_importer()

    def __init__(
        self,
        workspace: SettingsWorkspace,
        *,
        section: str = "connections",
        assistant_service=None,
        companion_action=None,
        agent_service=None,
        arr_importer=None,
        community_service=None,
        agent_endpoint="",
        journal=None,
    ):
        self.journal = journal
        self.workspace = workspace
        self.pending = 0
        self._arr_importer = arr_importer
        self.assistant_service = assistant_service
        self.companion_action = companion_action
        self.agent_service = agent_service
        self.community_service = community_service
        self.agent_endpoint = agent_endpoint
        self.agent_approvals: list[str] = []
        self.section = section
        super().__init__(
            SettingsBridge(self),
            Path(__file__).parents[1] / "web" / "static" / "settings",
            "settings",
            workspace.setup.settings.language,
        )

    def queue_approval(self, identifier: str) -> dict:
        if identifier not in self.agent_approvals:
            self.agent_approvals.append(identifier)
        return {"queued": True}

    def refresh(self) -> None:
        self.language = pick_language(self.workspace.setup.settings.language)
        theme = self.workspace.setup.settings.theme
        if theme == "auto":
            theme = "dark" if self.palette().window().color().lightness() < 128 else "light"
        self.bridge.environment_value = json.dumps(
            {
                "mode": "desktop",
                "language": self.language,
                "theme": theme,
                "active": self.isVisible(),
                "client_id": self.workspace.setup.settings.active_client_id,
                "section": self.section,
                "agent_endpoint": self.agent_endpoint,
            }
        )
        self.bridge.ready()


class SettingsPage(QWidget):
    """Settings as a page of the main window, around the shared Settings document. A
    separate window stayed white on Wayland; the main window's pages draw reliably."""

    def __init__(self, owner, *, section="connections"):
        from torrentlinker.agent.desktop import DesktopSetup

        super().__init__()
        page = self
        self.setProperty("ownsScrolling", True)
        setup = DesktopSetup(owner.settings, owner.settings_path, owner.store)

        def service():
            assistant = owner.assistant_service()
            stack = getattr(owner, "_settings_stack", None)
            if stack is not None and not owner.agent_runtime.settings_edit_depth:
                stack.enter_context(owner.agent_runtime.editing_settings())
            if owner.agent_runtime.setup.settings != setup.settings:
                owner.agent_runtime.reset(setup.settings)
            if view.agent_endpoint != owner.agent_runtime.url:
                view.agent_endpoint = owner.agent_runtime.url
                view.refresh()
            return assistant

        def agents():
            service()
            return owner.agent_runtime.service

        def importer():
            service()
            # Follows validates profiles against the runtime settings. Keep the editor on that
            # same object so closing Settings preserves imported profiles and rollback changes.
            setup.settings = owner.agent_runtime.setup.settings
            return owner.agent_runtime.app.state.arr_import

        def community():
            from torrentlinker.community_site import community_site

            owner.assistant_service()
            return community_site(owner.agent_runtime.setup)

        def companion(body):
            action = body.get("action")
            tracker = body.get("tracker", "c411")
            if action == "pair":
                for each in body.get("trackers") or [tracker]:
                    owner.pair_companion(each)
            elif action == "cancel":
                owner.account_workspace.cancel_pairing(tracker)
            elif action == "disconnect":
                for each in [body["tracker"]] if "tracker" in body else ["c411"]:
                    owner.disconnect_companion(each)
            elif action == "extension":
                owner.save_companion_extension()
            elif action == "downloads":
                owner.account_workspace.set_session_downloads(bool(body["enabled"]))
            elif action != "state":
                raise ValueError("Unknown Companion operation.")
            return {
                **owner.account_workspace.state(),
                "companion_folder": owner.managed_companion.sync(),
            }

        view = SettingsView(
            SettingsWorkspace(setup),
            section=section,
            assistant_service=service,
            agent_service=agents,
            arr_importer=importer,
            community_service=community,
            companion_action=companion,
            journal=getattr(owner, "journal", None),
        )
        view.diagnostics_requested.connect(lambda: owner._export_diagnostics(page))
        self.view = view
        self.setup = setup
        self.agent_approvals = view.agent_approvals
        self.saved = False
        view.changed.connect(lambda: setattr(page, "saved", True))
        if hasattr(owner, "shell_host"):  # a switched-off page leaves the navigation
            view.changed.connect(owner.shell_host.refresh)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(view)

    def show_section(self, section: str) -> None:
        self.view.section = section
        self.view.refresh()
