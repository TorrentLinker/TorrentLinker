"""Desktop host for the same guided Library workspace as the Web UI."""

from __future__ import annotations

import json
from pathlib import Path

from PySide6.QtCore import QTimer, Signal, Slot
from PySide6.QtWidgets import QApplication, QFileDialog

from torrentlinker.agent.desktop import DesktopSetup
from torrentlinker.domain import LibraryFolder
from torrentlinker.gui.community_view import BundledView, ViewBridge
from torrentlinker.gui.tasks import run_in_background, run_with_progress
from torrentlinker.reseed_workspace import ReseedWorkspace
from torrentlinker.web.jobs import JobStop
from torrentlinker.web.library import Library
from torrentlinker.web.setup import Connection, FolderSetup

ASSETS = Path(__file__).parents[1] / "web" / "static" / "reseed"
CROSS_SEED_ACTIONS = {
    "cross-seed",
    "cross-seed-accept",
    "cross-seed-reject",
    "cross-seed-retry",
    "cross-seed-remove",
}


class ReseedBridge(ViewBridge):
    response = Signal(int, str)

    def __init__(self, board):
        super().__init__()
        self.board = board
        self.environment_value = "{}"

    @Slot(int, str, str)
    def requestAsync(self, identifier: int, action: str, payload: str) -> None:
        def done(value):
            self.response.emit(identifier, json.dumps({"data": value}, ensure_ascii=False))

        def failed(error):
            self.response.emit(identifier, json.dumps({"error": str(error)}))

        try:
            body = json.loads(payload)
            if not isinstance(body, dict):
                raise ValueError("Invalid reseed request.")
            if (
                body.get("_client", self.board.owner.settings.active_client_id)
                != self.board.owner.settings.active_client_id
            ):
                raise ValueError("The target client changed. Reopen the Library.")
            body.pop("_client", None)
            if action == "preview-folder":
                setup = self.board.service().setup
                # Desktop paths are chosen by the local owner, not server roots.
                setup._folder_candidate = Path(body["local"]).expanduser().resolve()
                run_in_background(lambda: setup.preview_folder(FolderSetup(**body)), done, failed)
            elif action == "inspect":
                board = self.board
                library = board.service().library
                run_in_background(
                    lambda: library.inspector(
                        body["path"],
                        body["action"],
                        JobStop(),
                        key=body.get("key", ""),
                        torrent_data=body.get("torrent_data", ""),
                    ),
                    done,
                    failed,
                )
            elif action == "combine":
                board = self.board
                if board.running or board.scanning or board.configuring:
                    raise ValueError("Wait for the current Library operation to finish.")
                service = board.service()
                client = board.owner.settings.active_client_id
                board.configuring = True

                def combined(value):
                    board.configuring = False
                    if client == board.owner.settings.active_client_id:
                        board.refresh_rows()
                    done(value)

                def combine_failed(error):
                    board.configuring = False
                    failed(error)

                run_in_background(
                    lambda: service.library.combine(body["paths"], JobStop(), body.get("name", "")),
                    combined,
                    combine_failed,
                )
            elif action in CROSS_SEED_ACTIONS:
                run_in_background(lambda: self.board.cross_seed(action, body), done, failed)
            elif action == "add-client":
                self.board.add_client(body, done, failed)
            else:
                done(self.board.request(action, body))
        except Exception as error:
            failed(error)


class ReseedBoard(BundledView):
    def __init__(self, window):
        self.owner = window
        self.rows: list[dict] = []
        self.selected_paths: list[str] = []
        self.selection_client = window.settings.active_client_id
        self.selections_by_client: dict[str, tuple[dict, dict]] = {}
        self.running = False
        self.stop = JobStop()
        self.link_root = window.settings.profile().reseed_link_root
        self.progress_value: dict = {}
        self.error = ""
        self.current_service: ReseedWorkspace | None = None
        self.configuring = False
        self.activity: list[dict] = []
        self.scan_errors: list[str] = []
        self.requested_tab = "reseed"
        self.folder_dialog_request = 0
        self.focus_request = 0
        self.scanning = False
        self.recovery_jobs = None
        self.recovery_request = None
        super().__init__(ReseedBridge(self), ASSETS, "reseed", window.settings.language)
        self.setMinimumHeight(620)
        window.library_model.modelReset.connect(self.refresh_rows)
        app = QApplication.instance()
        if app:
            app.aboutToQuit.connect(self.stop_run)
            app.aboutToQuit.connect(self.close_recovery)
        self.refresh_rows()

    def service(self):
        setup = DesktopSetup(
            self.owner.settings,
            self.owner.settings_path,
            self.owner.store.for_client(self.owner.settings.active_client_id),
        )
        if self.link_root:
            setup._folder_candidate = Path(self.link_root)
        library = Library(setup)
        library.entries = list(self.owner.library_model.entries)
        library.selections, library.selection_rows = self.selections_by_client.setdefault(
            self.owner.settings.active_client_id, ({}, {})
        )
        return ReseedWorkspace(library)

    def cross_seed(self, action, body):
        """The Cross-seed tab's data and decisions, on the client being shown. The searches
        themselves run on a server; this reads and settles what they left in the Store."""
        from torrentlinker.crossseed import CrossSeed

        service = self.service()
        if not service.setup.settings.cross_seed.enabled:
            raise ValueError("Cross-seed is turned off in Settings.")
        engine = CrossSeed(service.setup, service.library)
        if action == "cross-seed":
            return engine.activity(body.get("state") or None)
        if action == "cross-seed-reject":
            engine.reject(body["id"])
        else:
            getattr(engine, action.removeprefix("cross-seed-"))(body["id"])
        return {"ok": True}

    def refresh_rows(self):
        client = self.owner.settings.active_client_id
        if client != self.selection_client:
            self.selected_paths = []
            self.selection_client = client
        if self.running and self.current_service:
            self.current_service.library.entries = list(self.owner.library_model.entries)
            self.rows = self.current_service.rows()
        else:
            self.link_root = self.owner.settings.profile().reseed_link_root
            self.rows = self.service().rows()
        self.refresh()

    def _renderer_message(self) -> str:
        message = super()._renderer_message()
        if self.running and self.stop.paused.is_set():
            status = self.tr("The reseed workflow is paused.")
        elif self.running or self.scanning:
            status = self.tr("The library operation is running in the background.")
        elif self.error:
            status = self.error
        else:
            status = self.tr("No library scan or reseed workflow is running.")
        return message + "\n" + status

    def refresh(self):
        if getattr(self, "_renderer_stopped", False):
            self._error_message.setText(self._renderer_message())
            return
        self.bridge.environment_value = json.dumps(
            {
                "mode": "desktop",
                "language": self.language,
                "theme": "dark" if self.palette().window().color().lightness() < 128 else "light",
                "active": self.isVisible(),
                "client": self.owner.settings.active_client_id,
                "tab": self.requested_tab,
                "folder_dialog_request": self.folder_dialog_request,
                "focus_request": self.focus_request,
                "recovery_request": self.recovery_request,
            }
        )
        self.bridge.ready()

    def focus_search(self):
        self.focus_request += 1
        self.refresh()

    def request(self, action, body):
        if action == "selection":
            self.selected_paths = body.get("paths", [])
            return {}

        if action == "state":
            setup = self.service().setup.snapshot()
            return {
                "rows": self.rows,
                "activity": self.activity
                + (
                    [
                        {
                            "at": row["created"],
                            "kind": row["kind"],
                            "status": row["status"],
                            "message": row["error"],
                        }
                        for row in self.recovery_jobs.jobs.list()
                        if row["client_id"] == self.owner.settings.active_client_id
                        and row["kind"] not in {"refresh-unpack", "refresh-repair"}
                    ]
                    if self.recovery_jobs
                    else []
                ),
                "folder_errors": self.scan_errors,
                "folder_scans": self.owner.store.folder_scans(),
                "scanning_folders": list(self.current_service.library.scanning_folders)
                if self.current_service
                else [],
                "setup": setup,
                "running": self.running,
                "paused": self.stop.paused.is_set(),
                "progress": self.progress_value,
                "error": self.error,
                "scanning": self.scanning or "" in self.progress_value.get("active", {}),
            }
        if action == "tab":
            self.requested_tab = body["tab"]
        elif action == "run":
            self.start(body.get("paths", []), "all", body.get("key", ""))
        elif action == "enqueue":
            if not self.current_service:
                raise ValueError("Start the reseed workflow first.")
            self.current_service.enqueue(body["paths"], body.get("key", ""))
        elif action == "pause-item":
            if not self.current_service:
                raise ValueError("Start the reseed workflow first.")
            self.current_service.control(body["paths"], paused=bool(body["paused"]))
            self.progress_value["paused_paths"] = sorted(self.current_service.paused_paths())
        elif action == "pause":
            self.stop.paused.set() if body["paused"] else self.stop.paused.clear()
        elif action == "stop":
            self.stop_run()
        elif action == "scan":
            if self.running and self.current_service:
                self.current_service.request_scan(body.get("folders"))
            else:
                if self.scanning:
                    raise ValueError("A folder scan is already running.")
                service = self.service()
                self.current_service = service
                self.scanning = True
                self.stop = JobStop()
                run_with_progress(
                    lambda report: service.library.scan(self.stop, report, body.get("folders")),
                    lambda value: None,
                    self.scan_finished,
                    self.failed,
                )
        elif action == "browse":
            return {
                "selected": QFileDialog.getExistingDirectory(
                    self, self.tr("Choose folder"), body.get("path", "")
                )
            }
        elif action == "manage-folders":
            self.owner.library_workspace.open_folders()
        elif action == "open-link":
            from PySide6.QtCore import QUrl
            from PySide6.QtGui import QDesktopServices

            url = QUrl(body["url"])
            if url.scheme() not in {"http", "https"} or not url.host() or url.userInfo():
                raise ValueError("Invalid public link.")
            QDesktopServices.openUrl(url)
        elif action in {"recovery-start", "recovery-job", "recovery-cancel"}:
            from torrentlinker.gui.recovery_jobs import RecoveryJobs

            if self.recovery_jobs is None:
                self.recovery_jobs = RecoveryJobs(self)
            return self.recovery_jobs.request(action, body)
        elif action in {"settings", "add-folder", "remove-folder", "save-root"}:
            if self.running or self.scanning or self.configuring:
                raise ValueError("Stop the current operation before changing settings.")
            if action == "settings":
                self.owner.open_settings()
            elif action == "remove-folder":
                if self.owner.store.for_client(
                    self.owner.settings.active_client_id
                ).verification_hashes():
                    raise ValueError("Finish pending Reseed Verifications before removing folders.")
                folders = [
                    f for f in self.owner.settings.library_folders if str(f.path) != body["local"]
                ]
                if not self.owner.save_library_folders(folders, scan=False):
                    raise ValueError("Wait for the current Library operation to finish.")
            elif action == "add-folder":
                path = Path(body["local"]).expanduser().resolve()
                if not path.is_dir():
                    raise ValueError("Folder is unavailable.")
                values = FolderSetup(**body)
                original = body.get("original_local", "")
                if (
                    original
                    and Path(original) != path
                    and self.owner.store.for_client(
                        self.owner.settings.active_client_id
                    ).verification_hashes()
                ):
                    raise ValueError(
                        "Finish pending Reseed Verifications before changing folder paths."
                    )
                if original and not any(
                    str(f.path) == original for f in self.owner.settings.library_folders
                ):
                    raise ValueError("The Library Folder no longer exists. Reopen the dialog.")
                folders = [
                    f
                    for f in self.owner.settings.library_folders
                    if f.path != path and str(f.path) != original
                ]
                folders.append(LibraryFolder(path, values.depth, values.kind))
                if not self.owner.save_library_folders(folders, scan=False):
                    raise ValueError(
                        "The folder could not be saved. Wait for the current operation."
                    )
            else:
                value = body.get("path", "").strip()
                path = Path(value).expanduser().resolve() if value else None
                from torrentlinker.reseed_layout import DISK_RENAME_CLIENTS

                profile = self.owner.settings.profile()
                choice = body.get("layout", profile.reseed_layout)
                links = choice == "links" or profile.client in DISK_RENAME_CLIENTS
                if links and path is not None and not path.is_dir():
                    raise ValueError("Folder is unavailable.")
                root = str(path) if path is not None else ""
                if not self.owner.save_reseed_folder(root, body.get("layout")):
                    raise ValueError("Wait for the current settings operation to finish.")
                self.link_root = root
            self.refresh_rows()
            if action == "add-folder":
                return {"ok": True, "local": str(path)}
        else:
            raise ValueError("Unknown reseed operation.")
        return {"ok": True}

    def open_recovery(self, view, path, key):
        import time

        self.owner.tabs.setCurrentWidget(self.owner.library_workspace)
        self.owner.library_workspace.sections.setCurrentWidget(self)
        self.recovery_request = {"id": time.monotonic_ns(), "view": view, "path": path, "key": key}
        self.refresh()

    def close_recovery(self):
        if self.recovery_jobs is not None:
            self.recovery_jobs.close()
            self.recovery_jobs = None

    def add_client(self, body, done, failed):
        if self.running or self.scanning or self.configuring:
            raise ValueError("Stop the current operation before changing clients.")
        connection = Connection(**body)
        if not connection.name.strip():
            raise ValueError("Enter a name for this Torrent Client.")
        setup = self.service().setup
        profile = setup.settings.add_client(connection.name, connection.client)
        self.configuring = True

        def work():
            return setup.for_client(profile.id).test_client(connection, save=False)

        def finished(result):
            self.configuring = False
            from torrentlinker.web.setup import CLIENT_SETTINGS

            name = CLIENT_SETTINGS[connection.client]
            profile.host = connection.host
            profile.username = connection.username
            target = setup.for_client(profile.id)
            values = {}
            if connection.password is not None:
                values[target.settings.secret_name(name + "-password")] = connection.password
            if connection.api_key is not None and name == "qbit":
                values[target.settings.secret_name("qbit-api-key")] = connection.api_key
            try:
                if not self.owner.save_new_client_profile(profile, target.secrets, values):
                    raise ValueError("Wait for the current settings operation to finish.")
            except Exception as error:
                failed(error)
                return
            done({**result, "client_id": profile.id})
            QTimer.singleShot(
                0,
                lambda: self.owner.shell_host.command("client", {"client_id": profile.id}),
            )

        def failure(error):
            self.configuring = False
            failed(error)

        run_in_background(work, finished, failure)

    def scan_finished(self, result):
        self.scanning = False
        if self.current_service:
            library = self.current_service.library
            self.scan_errors = [str(e.path) for e in library.folder_errors]
            self.owner.library_model.set_entries(list(library.entries))

    def start(self, paths, action, key=""):
        if self.scanning or self.configuring:
            raise ValueError("Wait for the current setup or initial scan to finish.")
        if self.running:
            raise ValueError("A reseed workflow is already active.")
        service = self.service()
        if action != "refresh":
            service.setup._indexer = self.owner.indexer()
        self.current_service = service
        self.stop = JobStop()
        self.running, self.error = True, ""
        self.progress_value = {}
        run_with_progress(
            lambda report: service.run(paths, action, self.link_root, self.stop, report, key),
            self.progress,
            self.finished,
            self.failed,
        )

    def progress(self, value):
        if value.get("scan_complete") and self.current_service:
            self.owner.library_model.set_entries(list(self.current_service.library.entries))
        self.progress_value = {key: data for key, data in value.items() if key != "rows"}
        # Item decisions and failures live on their rows. Replacing the global error
        # with the cumulative list makes the panel create a new sticky toast at every
        # step of a large run, each one containing all earlier errors again.
        if "rows" in value:
            self.rows = value["rows"]

    def stop_run(self):
        self.stop.set()

    def finished(self, result):
        self.running = False
        self.rows = result["rows"]
        self.progress_value = {"active": {}, "paused_paths": []}
        self.refresh()

    def failed(self, error):
        self.scanning = False
        self.running = False
        self.error = str(error)
        self.refresh_rows()
