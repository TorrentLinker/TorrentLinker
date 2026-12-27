"""Authenticated HTTP adapter for the headless application."""

from __future__ import annotations

import logging
import os
import re
import threading
import time
from collections import Counter
from collections.abc import Callable
from contextlib import ExitStack, asynccontextmanager, contextmanager, nullcontext, suppress
from dataclasses import asdict, replace
from functools import partial
from html import escape
from ipaddress import IPv4Network, IPv6Network
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from torrentlinker import documentation, features
from torrentlinker.accounts import (
    OWNER,
    OWNER_ACTOR,
    PICKING,
    SCREEN_IDLE,
    SESSION_IDLE,
    WATCH,
    Accounts,
    Actor,
    Permission,
)
from torrentlinker.arr_sources import App as ArrApp
from torrentlinker.arr_sources import ArrConnections, SourceConnection
from torrentlinker.clients import connect
from torrentlinker.crossseed import STATES as CROSS_SEED_STATES
from torrentlinker.crossseed import CrossSeed, CrossSeedRunner
from torrentlinker.diagnostics import build_report, report_json
from torrentlinker.domain import Torrent
from torrentlinker.irc_announce import IrcEntry
from torrentlinker.login_guard import LoginRefused
from torrentlinker.media_server_watch import Kind as ServerKind
from torrentlinker.media_server_watch import MediaServers, MediaServersWatch, ServerConnection
from torrentlinker.member_requests import Requests
from torrentlinker.slow_watch import SlowWatch
from torrentlinker.torrent_management import peer_count_order, tracker_group
from torrentlinker.updates import check_for_update, installed_version
from torrentlinker.usenet_clients import UsenetClientEntry, UsenetClients
from torrentlinker.web.compression import TextGZip
from torrentlinker.web.confirmations import Confirmations
from torrentlinker.web.desktop import Host, desktop_routes
from torrentlinker.web.documentation import guide_page, render
from torrentlinker.web.jobs import Jobs
from torrentlinker.web.member_requests import request_routes
from torrentlinker.web.members import member_routes
from torrentlinker.web.operations import DownloadFolderRequired, JobRequest, Operations
from torrentlinker.web.permissions import Audience, allowed, needs, public
from torrentlinker.web.profiles import household_routes
from torrentlinker.web.security import (
    PROXY_USER_HEADER,
    ServerSecrets,
    Sessions,
    Throttle,
    TrustedProxies,
)
from torrentlinker.web.setup import (
    Connection,
    Connector,
    CrossSeedRules,
    FolderRemoval,
    FolderSetup,
    IndexerConnection,
    IndexerEntry,
    IndexerHubEntry,
    IndexerHubImport,
    PartialNamesRefused,
    Setup,
)
from torrentlinker.web.zen_preferences import ZenPreferences

# How long a browser may keep a bundled script, style or image before asking again. Their
# markup is never cached, so a new build is picked up on the next load; this only bounds how
# long that build's assets may lag behind it.
STATIC_MAX_AGE = 600
# How long Fichiers trusts the clients' list of what they seed before asking again (seconds).
SEEDING_FOR = 15.0
# Scripts and styles are kept for STATIC_MAX_AGE; the pages that load them are not, and name
# them with this start's token, so a new build is loaded at once, frames included.
ASSETS_TOKEN = format(time.time_ns(), "x")
ASSET_LINK = re.compile(r'(\b(?:src|href)=")(?![a-z]+:|/|#|\{\{)([^"?]+\.(?:js|css))(")')


def versioned(html: str) -> str:
    return ASSET_LINK.sub(rf"\1\2?v={ASSETS_TOKEN}\3", html)


class ReplacementSearch(BaseModel):
    """Torrents of a gone tracker to search a replacement for, on the Indexers picked (#53)."""

    client_id: str = ""
    hashes: list[str] = Field(min_length=1, max_length=500)
    indexer_ids: list[str] = Field(default_factory=list, max_length=50)


class VersionedStatic(StaticFiles):
    """The bundled files; a page names its scripts and styles with the start's token."""

    async def get_response(self, path: str, scope):  # type: ignore[no-untyped-def]
        response = await super().get_response(path, scope)
        if (
            path.endswith((".js", ".css"))
            and Request(scope).query_params.get("v") == ASSETS_TOKEN
            and response.status_code in {200, 304}
        ):
            response.headers["Cache-Control"] = "private, max-age=31536000, immutable"
        if not path.endswith((".html", ".htm")) or response.status_code != 200:
            return response
        full, _ = self.lookup_path(path)
        return HTMLResponse(versioned(Path(full).read_text(encoding="utf-8")))


# A request that takes at least this long is logged by route and duration. Long enough
# that ordinary work stays quiet, short enough to catch a page that feels slow.
SLOW_REQUEST = 2.0  # seconds

logger = logging.getLogger(__name__)


class ImportRequest(BaseModel):
    # The Owner's one optional confirmation: disable the Source's download clients now.
    confirm_disable_clients: bool = False
    # Readarr only (#270): its root folders by hand, or its config folder, when it no longer runs.
    roots: list[str] = Field(default_factory=list, max_length=50)
    config: str = Field(default="", max_length=4096)


class ClientSelection(BaseModel):
    client_id: str = ""


class ReseedFolder(ClientSelection):
    path: str = Field(default="", max_length=4096)
    layout: Literal["auto", "client", "links"] | None = None


class Announce(BaseModel):
    value: str = Field(max_length=4096)


class Enabled(BaseModel):
    enabled: bool


class Login(BaseModel):
    provider: Literal["local", "jellyfin"] = "local"
    password: str = Field(max_length=1024)
    login: str = Field(default="", max_length=100)  # empty: the Owner's startup password
    screen: str = Field(default="", max_length=60)  # "Cet écran est partagé": its name


def create_app(
    directory: Path,
    *,
    password: str | None,
    trusted_proxies: tuple[IPv4Network | IPv6Network, ...] = (),
    roots: tuple[Path, ...] = (),
    connector: Connector = connect,
    secret_files: dict[str, Path] | None = None,
    secure_cookie: bool = False,
    service_override: Setup | None = None,
    operation_factory=Operations,
    monitor_verifications: bool = True,
    follow_replacements: bool = False,
    assistant_transport=None,
    members_enabled: bool = False,
    companion_dir: Path | None = None,
    public_url: str | None = None,
    companion_host_dir: str | None = None,
    host: Host | None = None,
) -> FastAPI:
    """`host`: the desktop window these pages are shown in, when there is one."""
    app_version = escape(installed_version())
    directory.mkdir(parents=True, exist_ok=True)
    # Exactly one owner check: the Web UI password, or the reverse proxy's networks.
    if (password is None) == (not trusted_proxies):
        raise ValueError("Set a Web UI password or trusted proxies, not both.")
    sessions = None if password is None else Sessions(password, directory / "owner-sessions.json")
    accounts = Accounts(directory)
    if not members_enabled:
        accounts.revoke_member_access()
    throttle = Throttle()
    if sessions is None:
        proxies = TrustedProxies(trusted_proxies)

        def actor_of(request: Request) -> Actor | None:
            # Only the proxy's own address counts. Without a user header, or before any
            # account has a proxy name, it is the Owner; an unknown name is refused (ADR-0022).
            if not proxies.allows(request.client.host if request.client else None):
                return None
            if not members_enabled:
                return OWNER_ACTOR
            name = request.headers.get(PROXY_USER_HEADER, "").strip()
            if not name or not accounts.proxy_users():
                return OWNER_ACTOR
            account = accounts.by_proxy_user(name)
            return accounts.actor(account) if account else None

    else:

        def actor_of(request: Request) -> Actor | None:
            token = request.cookies.get("tl_session", "")
            if account := sessions.account(token):
                return accounts.actor(account)
            if not members_enabled:
                return None
            member = accounts.session(token)
            if member is not None:
                if member[1]:
                    request.state.renew_session = (token, SESSION_IDLE)
                return accounts.actor(member[0])
            # A Shared Screen: whoever was chosen watches, until the picker asks again.
            shared = accounts.screen(token)
            if shared is None:
                return None
            if shared[1]:
                request.state.renew_session = (token, SCREEN_IDLE)
            return shared[0]

    def sign_in_required(request: Request) -> JSONResponse:
        if sessions is None:
            if request.headers.get(PROXY_USER_HEADER, "").strip():
                return JSONResponse(
                    {"detail": "Your reverse proxy's user is not a Member of this server."},
                    status_code=403,
                )
            return JSONResponse(
                {"detail": "Open TorrentLinker through its reverse proxy."}, status_code=403
            )
        return JSONResponse({"detail": "Sign in to TorrentLinker."}, status_code=401)

    def session_cookie(response: JSONResponse, token: str, max_age: int) -> None:
        response.set_cookie(
            "tl_session",
            token,
            httponly=True,
            samesite="strict",
            max_age=max_age,
            secure=secure_cookie,
        )

    service = service_override or Setup(
        directory, roots, ServerSecrets(directory, secret_files), connector
    )

    if service_override is None:
        from torrentlinker.network import Network

        service.network = Network(service, directory / "network")

    from torrentlinker import builtin_host

    builtin = builtin_host.Host(service, directory / "client", installed_version())
    builtin_host.serve(builtin)
    service.builtin = builtin
    if host is not None:
        builtin.tray = host.tray
    if service.network is not None:
        service.network.on_routes = builtin.changed

    forced_off = frozenset(
        item.strip().lower() for item in os.getenv("TL_WEB_FEATURES_OFF", "").split(",")
    ).intersection(features.FEATURES)

    def feature_on(name: str) -> bool:
        return features.enabled(service.settings, name, forced_off)

    activities = {name: features.Activity(partial(feature_on, name)) for name in features.ACTING}

    def error_message(error: Exception) -> str:
        if isinstance(error, ValueError):
            return service.secrets.redact(str(error))
        if isinstance(error, LoginRefused):
            # One clear sentence, never "Operation failed": the client was not even asked.
            return error.text(service.settings.language)
        kind = type(error).__name__.lower()
        if "timeout" in kind or "connection" in kind or "connect" in kind:
            return (
                "Cannot reach the service from this server. Check its address, "
                "port, network and proxy settings."
            )
        if any(word in kind for word in ("login", "forbidden", "unauthorized", "keyrefused")):
            return (
                "The service refused authentication. Check the username, password "
                "or API key permissions."
            )
        return (
            "Operation failed. Check the connection, folder permissions and "
            "available space before retrying."
        )

    jobs = Jobs(directory, error_message)
    # One snapshot of what each thread does when a page passes SLOW_REQUEST, while it runs.
    slow_watch = SlowWatch(SLOW_REQUEST)
    operations = operation_factory(service)
    confirmations = Confirmations(service)
    client_operations: dict[str, Operations] = {}
    client_confirmations: dict[str, Confirmations] = {}

    def for_client(identifier: str = "") -> Operations:
        identifier = identifier or service.settings.default_client_id
        service.settings.profile(identifier)
        if identifier == service.settings.active_client_id:
            target = operations
        else:
            if identifier not in client_operations:
                client_operations[identifier] = operation_factory(service.for_client(identifier))
            target = client_operations[identifier]
            target.setup.settings = service.settings.for_client(identifier)
        # Search results of a known film or series score with its original language.
        target.title_language = lambda kind, title, year: agent_service.media.original_language(
            kind, "", title, year
        )
        return target

    def consent(identifier: str) -> Confirmations:
        target = for_client(identifier)
        if target is operations:
            return confirmations
        if identifier not in client_confirmations:
            client_confirmations[identifier] = Confirmations(target.setup)
        return client_confirmations[identifier]

    def reset_clients() -> None:
        nonlocal operations, confirmations
        operations = operation_factory(service)
        confirmations = Confirmations(service)
        client_operations.clear()
        client_confirmations.clear()

    shutdown = threading.Event()
    verification_cursor = 0
    cross_seeds: dict[str, tuple[Any, CrossSeed]] = {}

    from torrentlinker.webhooks import Webhooks

    webhooks = Webhooks(directory, service.secrets, replacement_store=service.store)

    def owner_notice(event: str, title: str, state: str, note: str, dedup: str) -> None:
        """A Cross-seed event as the Owner's notice; without Members it goes to the webhooks
        alone, with them `Notifications.emit` hands it on."""
        if notices := getattr(app.state, "notifications", None):
            notices.emit(OWNER, event, title, state, note=note, dedup=dedup)
        else:
            webhooks.notice(event, title, state, note)

    def c411_ending(ends: float) -> None:
        """The day before c411 ends the session the app holds."""
        owner_notice("c411-session", "c411", "", "", f"c411-session:{int(ends)}")

    def cross_seed(identifier: str = "") -> CrossSeed:
        """The Cross-seed engine of a Torrent Client profile, rebuilt with its Operations."""
        target = for_client(identifier)
        key = target.setup.settings.active_client_id
        held = cross_seeds.get(key)
        if held is None or held[0] is not target:
            held = (target, CrossSeed(target.setup, target.library, service, owner_notice))
            cross_seeds[key] = held
        return held[1]

    def cross_seed_engines() -> list[CrossSeed]:
        if not feature_on("cross-seed") or not service.configured:
            return []
        return [cross_seed(p.id) for p in service.settings.client_profiles if p.enabled]

    def verify_loop() -> None:
        nonlocal verification_cursor
        while not shutdown.wait(10):
            if not service.configured or jobs.active():
                continue
            # Reading which clients wait for verification takes the catalogue's lock, which a
            # catalogue write can hold for seconds: do it before taking the Jobs lock, which
            # every request that lists jobs waits for.
            profiles = service.settings.client_profiles
            start = verification_cursor % len(profiles)
            position = next(
                (
                    chosen
                    for offset in range(len(profiles))
                    if profiles[chosen := (start + offset) % len(profiles)].enabled
                    and service.store.for_client(profiles[chosen].id).verification_hashes()
                ),
                None,
            )
            if position is None:
                continue
            with jobs.lock:
                if jobs.active():
                    continue
                profile = profiles[position]
                target = for_client(profile.id)
                jobs.submit(
                    "verify",
                    lambda stop, progress, target=target: target.run(  # type: ignore[misc]
                        JobRequest(
                            kind="verify",
                            client_id=target.setup.settings.active_client_id,
                        ),
                        stop,
                        progress,
                    ),
                    client_id=profile.id,
                )
                verification_cursor = position + 1

    def history_loop() -> None:
        """Refresh the profile hourly so Profile history has a row on days nobody opens it."""
        from torrentlinker.profile import ProfileError

        while not shutdown.wait(60):
            key = service.secrets.get("indexer-api-key")
            if not service.configured or not key:
                continue
            workspace = service.profile_workspace()
            if time.time() >= workspace.state()["refresh_after"] + 3480:  # an hour since
                try:
                    workspace.refresh(service.settings.indexer.url, key)
                except ProfileError:
                    pass  # recorded in the history as the day's failure

    def catalogue_loop() -> None:
        """Every few hours, the newest torrents of every category, as on the desktop."""
        from torrentlinker.catalogue_sync import refresh_catalogue, refresh_due

        while not shutdown.wait(600):
            if not service.configured or not service.secrets.get("indexer-api-key"):
                continue
            with jobs.lock:
                if jobs.active() or not refresh_due(service.store):
                    continue
                jobs.submit(
                    "catalogue",
                    lambda stop, progress: refresh_catalogue(
                        service.indexer(),
                        service.store,
                        service.settings.indexer_categories,
                        stop=stop.is_set,
                        progress=lambda p: progress({"phase": "fetching", **asdict(p)}),
                    ),
                    # This refresh only fetches new releases; a manual Catalogue
                    # job also fetches history and must remain separate.
                    parameters={"refresh_newest": True},
                )

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        from torrentlinker.catalogue_sync import inventory_enabled, keep_whole_list

        monitor = threading.Thread(target=verify_loop, daemon=True, name="verification-monitor")
        if monitor_verifications:
            monitor.start()
        threading.Thread(target=history_loop, daemon=True, name="profile-history").start()

        def activity_loop() -> None:
            """Count what Activité cannot read back later (watched titles, free space) hourly."""
            while not shutdown.wait(3600):
                app.state.activity_sample()

        threading.Thread(target=activity_loop, daemon=True, name="activity-daily").start()

        def artwork_loop() -> None:
            """Re-encode the posters still stored as PNG, once, after an update.

            Posters became WebP and readers take either suffix, so this catches up what is
            already stored instead of leaving it to be run by hand. It is safe to interrupt
            and it waits a little first, so an update is not spent on it before the
            application answers.
            """
            if shutdown.wait(30):
                return
            try:
                agent_service.media.convert_png_masters(shutdown)
            except Exception:  # noqa: BLE001 - a store that cannot be converted still reads
                logger.warning("Stored posters could not be re-encoded; they still read.")

        threading.Thread(target=artwork_loop, daemon=True, name="artwork-webp").start()

        def trash_loop() -> None:
            """Purge what stayed in a Corbeille past its retention, once a day."""
            while not shutdown.wait(30):
                try:
                    with activities["files"].operation() as allowed:
                        if allowed:
                            file_storage.purge_expired()
                except Exception:  # noqa: BLE001 - a purge that fails is tried again tomorrow
                    logger.warning("The trash could not be purged.", exc_info=True)
                if shutdown.wait(86400):
                    return

        def replace_loop() -> None:
            """Evaluate the cleanup rules every half hour."""
            last_cleanup = 0.0
            while not shutdown.wait(60):
                with activities["files"].operation() as allowed:
                    if not allowed:
                        continue
                    if cleanup.rules() and time.monotonic() - last_cleanup >= 1800:
                        last_cleanup = time.monotonic()
                        try:
                            cleanup.evaluate(cleanup_client)
                        except Exception:  # noqa: BLE001 - tried again later
                            logger.warning(
                                "The cleanup rules could not be evaluated.", exc_info=True
                            )

        def follow_loop() -> None:
            """Follow the better releases being downloaded, to replace library films and c411
            torrents. The desktop app runs this same loop (#329)."""
            from torrentlinker.agent.coordination import coordinator
            from torrentlinker.agent.desktop import DesktopSetup
            from torrentlinker.library_replace import FOLLOW_SECONDS

            while not shutdown.wait(FOLLOW_SECONDS):
                if not replacements.active():
                    continue  # nothing to follow: the desktop's workers are not held up
                # The desktop's own workers and the swap never touch the files at once.
                access = (
                    coordinator.agent(shutdown)
                    if isinstance(service, DesktopSetup)
                    else nullcontext()
                )
                try:
                    with activities["files"].operation() as allowed, access:
                        if allowed:
                            replacements.follow(
                                lambda client_id: for_client(client_id).setup.client()
                            )
                except Exception:  # noqa: BLE001 - tried again a minute later
                    logger.warning("The replacements could not be followed.", exc_info=True)

        def auto_tidy_loop() -> None:
            """Range the downloads that finished in a provenance with Auto on."""
            # Inventory existing archives at startup so a download in the first minute is seen.
            delay = 0 if feature_on("ranger") and file_storage.unpack_on_completion() else 60
            while not shutdown.wait(delay):
                initial_inventory = delay == 0
                delay = 60
                try:
                    with activities["ranger"].operation() as allowed:
                        if not allowed:
                            auto_tidy.retain_archive_polls(set())
                            continue
                        roots = board.auto_roots()
                        profiles = [
                            p for p in service.settings.client_profiles if p.enabled and roots
                        ]
                        auto_tidy.retain_archive_polls({p.id for p in profiles})
                        for profile in profiles:
                            try:
                                from torrentlinker.paths import MappedQbit, PathMapper

                                setup = for_client(profile.id).setup
                                client = MappedQbit(
                                    setup.client(), PathMapper(setup.settings.path_mappings)
                                )
                                auto_tidy.poll(profile.id, client, roots)
                            except Exception:
                                logger.warning(
                                    "Auto could not check client %s.", profile.id, exc_info=True
                                )
                        if not initial_inventory:
                            ranger.reconcile()
                except Exception:  # noqa: BLE001 - tried again a minute later
                    logger.warning("Auto could not run.", exc_info=True)

        def recover_media_metadata() -> None:
            from torrentlinker.library_registration import reconcile

            if shutdown.wait(10):
                return
            media = agent_service.media
            while not shutdown.is_set():
                for profile in service.settings.client_profiles:
                    if shutdown.is_set() or not profile.enabled:
                        continue
                    key = "migration-registered-media-v2:" + profile.id
                    with media.lock:
                        generation = media.db.execute(
                            "SELECT body FROM media_options WHERE key=?",
                            ("registered-media-move-generation",),
                        ).fetchone()
                        epoch = generation[0] if generation else "0"
                        if media.db.execute(
                            "SELECT 1 FROM media_options WHERE key=? AND body=?", (key, epoch)
                        ).fetchone():
                            continue
                        if not media.db.execute(
                            "SELECT 1 FROM media_items WHERE client=? LIMIT 1", (profile.id,)
                        ).fetchone():
                            continue
                    try:
                        setup = media.setup(profile.id)
                        observed = (
                            setup.client().torrents(with_files=False) if setup.configured else []
                        )
                        changed = reconcile(media, profile.id, setup, observed, shutdown)
                        if not shutdown.is_set():
                            with media.lock, media.db:
                                media.db.execute(
                                    "INSERT OR REPLACE INTO media_options VALUES (?, ?)",
                                    (key, epoch),
                                )
                        logger.info(
                            "Reconciled registered Media Center files for %s: %d updated.",
                            profile.id,
                            changed,
                        )
                    except Exception:
                        logger.warning(
                            "Existing media metadata could not be reconciled for %s.",
                            profile.id,
                            exc_info=True,
                        )
                if shutdown.wait(300):
                    return

        storage_workers = []
        if monitor_verifications:
            for target, name in (
                (auto_tidy_loop, "auto-tidy"),
                (trash_loop, "trash-purge"),
                (replace_loop, "cleanup-rules"),
                (recover_media_metadata, "media-registrations"),
            ):
                worker = threading.Thread(target=target, name=name, daemon=True)
                worker.start()
                storage_workers.append(worker)
        if monitor_verifications or follow_replacements:
            worker = threading.Thread(target=follow_loop, name="replacements", daemon=True)
            worker.start()
            storage_workers.append(worker)
        if monitor_verifications:
            threading.Thread(target=catalogue_loop, daemon=True, name="catalogue-refresh").start()
            threading.Thread(
                target=app.state.music.run, args=(shutdown,), daemon=True, name="music-lookup"
            ).start()
            CrossSeedRunner(
                cross_seed_engines, shutdown, activity=activities["cross-seed"].operation
            ).start()
        whole_list = None
        if monitor_verifications and inventory_enabled():
            whole_list = threading.Thread(
                target=keep_whole_list,
                args=(service, shutdown),
                daemon=True,
                name="catalogue-whole-list",
            )
            whole_list.start()
        backfill = None
        if monitor_verifications and os.environ.get("TL_C411_MEDIA_BACKFILL") == "1":
            from torrentlinker.media_backfill import run as backfill_media

            backfill = threading.Thread(
                target=backfill_media,
                args=(service, agent_service.media, shutdown),
                daemon=True,
                name="c411-media-backfill",
            )
            backfill.start()
        if members_enabled:
            app.state.notifications.start()
        webhooks.start()
        builtin.start()
        agent_service.torrents_workspace.moves.resume()
        assistant.start_scheduler()
        c411_session = service.profile_workspace().session
        if c411_session is not None:
            c411_session.on_ending = c411_ending
        if monitor_verifications and c411_session is not None:
            c411_session.start()
        agent_service.feed_control.start()
        from torrentlinker.achievement_sync import achievement_sync
        from torrentlinker.community_site import community_site

        achievement_worker = achievement_sync(community_site(service))
        achievement_worker.start(agent_service)
        try:
            async with mcp_server.session_manager.run():
                yield
        finally:
            shutdown.set()
            builtin.close()  # before the network: nothing may look for another way out
            if service.network is not None:
                service.network.close()
            app.state.music.wake.set()
            if whole_list is not None:
                whole_list.join(timeout=10)
            if backfill is not None:
                backfill.join()
            if monitor_verifications:
                monitor.join(timeout=2)
            agent_service.feed_control.close()
            achievement_worker.close()
            if members_enabled:
                app.state.notifications.close()
            webhooks.close()
            c411_window.close()
            if c411_session is not None:
                c411_session.close()
            assistant.close()
            jobs.close()
            for worker in storage_workers:
                worker.join()
            app.state.file_tasks.wait_for_workers()
            board.wait_for_scan()
            auto_tidy.close()
            ranger.close()
            replacements.close()
            cleanup.close()
            file_storage.close()
            app.state.media_conversions.close()
            agent_service.media.close()
            agent_service.torrents_workspace.close()
            accounts.close()
            slow_watch.close()
            app.state.journal.close()
            app.state.activity_records.close()

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    from torrentlinker.web.webhooks import webhook_routes

    webhook_routes(app, webhooks)
    from torrentlinker.file_storage import FileStorage
    from torrentlinker.web.files import file_routes

    file_storage = FileStorage(directory, service.roots)

    def shared_enough(hash: str) -> None:
        if (profile := builtin_host.holder(service.settings)) is not None:
            builtin_host.to_trash(builtin, file_storage, profile.id, hash)

    def damaged(hash: str, name: str) -> None:
        """A torrent moved to the built-in client has a file that is not the torrent's."""
        note = "Un fichier est abîmé. Le torrent est arrêté, le fichier n’a pas été modifié."
        dedup = f"torrent-damaged:{hash}:{int(time.time())}"
        owner_notice("torrent-damaged", name, "", note, dedup)

    builtin.on_shared = shared_enough
    builtin.on_damaged = damaged
    app.state.feature_activities = activities
    if feature_on("files"):
        file_storage.reconcile()

    def storage_folders() -> tuple[list[Path], list[Path]]:
        library = [Path(f.path) for f in service.settings.library_folders]
        downloads = service.settings.download_folders
        chosen = [downloads.default, *downloads.by_category.values()]
        return library, [Path(p) for p in dict.fromkeys(chosen) if p]

    def follow(old: Path, new: Path) -> None:
        from torrentlinker.path_follow import follow_move

        if Path(new).is_dir():
            follow_move(service, accounts, old, new)
        agent_service.media.follow(old, new)

    seeding_cache: dict[str, Any] = {"at": 0.0, "seeds": []}

    def storage_client(client_id: str):
        from torrentlinker.paths import MappedStorageClient, PathMapper

        target = service.for_client(client_id)
        return MappedStorageClient(
            target.client(), PathMapper(target.settings.path_mappings), target.store.cached_torrent
        )

    class TorrentLeft(Exception):
        """A torrent left its client between the list and the reading of its files."""

    def seeding(selected: Path | None = None) -> list[tuple[Path, dict[str, Any]]]:
        """What each torrent puts on disk, read from the clients themselves every few seconds.
        Fichiers moves a seeded file through its client and copies a free one: a client that
        cannot answer stops the move rather than have its files taken for free."""
        from torrentlinker.file_storage import StorageError

        if selected is None and time.monotonic() - seeding_cache["at"] < SEEDING_FOR:
            return seeding_cache["seeds"]
        # One that left may be in another client by now, already read: all are read again.
        for _ in range(5):
            with suppress(TorrentLeft):
                seeds = read_seeds(selected)
                seeding_cache.update(at=time.monotonic(), seeds=seeds)
                return seeds
        raise StorageError(
            "Des torrents quittent leur client en ce moment : rien n'est déplacé avant la fin."
        )

    def read_seeds(selected: Path | None) -> list[tuple[Path, dict[str, Any]]]:
        from collections import Counter

        from torrentlinker.file_annotations import link_sources, seeds_of
        from torrentlinker.file_storage import StorageError
        from torrentlinker.paths import MappedQbit, PathMapper

        def own_files(mapped: MappedQbit, torrent: Torrent) -> dict[str, int]:
            try:
                return mapped.files(torrent.hash)
            except Exception as error:
                if any(t.hash == torrent.hash for t in mapped.torrents(with_files=False)):
                    raise
                raise TorrentLeft from error

        names = {p.id: p.name for p in service.settings.client_profiles if p.enabled}
        rows = []
        originals = []
        for client_id, name in names.items():
            try:
                target = service.for_client(client_id)
                if not target.configured:
                    continue  # no client set up: nothing seeds
                mapped = MappedQbit(target.client(), PathMapper(target.settings.path_mappings))
                live = mapped.torrents(with_files=False)
                link_root = target.settings.profile(client_id).reseed_link_root
                # A torrent whose files sit in several folders says its save folder is its
                # content: only its file list tells which folders are its own.
                # Several torrents in one folder (a series' seasons) each say that folder too.
                shared = Counter(t.content_path for t in live if t.content_path)
                live = [
                    replace(torrent, files=own_files(mapped, torrent))
                    if not torrent.files
                    and (
                        (link_root and torrent.save_path.is_relative_to(link_root))
                        or (selected is not None and torrent.content_path in selected.parents)
                        or torrent.content_path == torrent.save_path
                        or (torrent.content_path is not None and shared[torrent.content_path] > 1)
                    )
                    else torrent
                    for torrent in live
                ]
                if link_root:
                    for torrent in live:
                        if torrent.save_path.is_relative_to(link_root):
                            originals.extend(
                                link_sources(
                                    client_id,
                                    name,
                                    torrent,
                                    PathMapper(target.settings.path_mappings),
                                )
                            )
            except TorrentLeft:
                raise
            except Exception as error:  # noqa: BLE001 - any client failure stops the moves
                raise StorageError(
                    f"{name} ne répond pas : rien n'est déplacé tant qu'on ne sait pas "
                    "quels fichiers il partage."
                ) from error
            rows += [(client_id, name, torrent) for torrent in live]
        return seeds_of(rows) + originals

    def annotate_entries(folder: Path, entries: list[dict[str, Any]]) -> None:
        """Explorateur's rows know their film and the torrent that seeds them."""
        from torrentlinker.file_annotations import annotate, media_films

        client_id = service.settings.default_client_id
        annotate(folder, entries, media_films(agent_service.media, client_id, folder), seeding())

    def used_files() -> list[Path]:
        """Every file and content folder of every torrent of every enabled client (#263)."""
        from torrentlinker.file_storage import StorageError
        from torrentlinker.paths import MappedQbit, PathMapper

        used: list[Path] = []
        for profile in service.settings.client_profiles:
            if not profile.enabled:
                continue
            try:
                target = service.for_client(profile.id)
                if not target.configured:
                    continue
                mapped = MappedQbit(target.client(), PathMapper(target.settings.path_mappings))
                for torrent in mapped.torrents(with_files=True):
                    if not torrent.files and torrent.content_path:
                        used.append(Path(torrent.content_path))
                    elif not torrent.files:
                        used.append(Path(torrent.save_path) / torrent.name)
                    used += [Path(torrent.save_path) / name for name in torrent.files]
            except Exception as error:  # noqa: BLE001 - an unanswered client lists nothing
                raise StorageError(
                    f"{profile.name} ne répond pas : impossible de savoir quels fichiers "
                    "il utilise."
                ) from error
        return used

    def seeds_of_path(path: Path) -> list[tuple[Path, dict[str, Any]]]:
        from torrentlinker.file_annotations import seeds_under

        return seeds_under(path, seeding(selected=path))

    def read_client_files() -> Callable[[Path], list[dict[str, Any]]]:
        """Read every enabled client once; the result says who uses any path. A client that
        does not answer raises."""
        from torrentlinker.file_annotations import link_sources
        from torrentlinker.file_annotations import torrents_using as using
        from torrentlinker.file_storage import StorageError
        from torrentlinker.paths import MappedQbit, PathMapper

        rows: list[tuple[str, str, Any]] = []
        originals: list[tuple[Path, dict[str, Any]]] = []
        for profile in service.settings.client_profiles:
            if not profile.enabled:
                continue
            try:
                target = service.for_client(profile.id)
                if not target.configured:
                    continue
                mapper = PathMapper(target.settings.path_mappings)
                held = MappedQbit(target.client(), mapper).torrents(with_files=True)
                link_root = target.settings.profile(profile.id).reseed_link_root
                for torrent in held:
                    rows.append((profile.id, profile.name, torrent))
                    if link_root and torrent.save_path.is_relative_to(link_root):
                        originals += link_sources(profile.id, profile.name, torrent, mapper)
            except Exception as error:  # noqa: BLE001 - an unanswered client refuses the trash
                raise StorageError(
                    f"{profile.name} ne répond pas : impossible de savoir quels fichiers "
                    "il utilise."
                ) from error
        return lambda path: using(path, rows, originals)

    def torrents_using(path: Path) -> list[dict[str, Any]]:
        """Who still uses a path, asked of every enabled client; one that does not answer raises."""
        return read_client_files()(path)

    file_storage.torrents_using = torrents_using
    file_storage.client_reader = read_client_files

    def rebalancing(cards: list[dict[str, Any]]) -> dict[str, Any]:
        from torrentlinker.file_annotations import media_films
        from torrentlinker.rebalance import proposal

        client_id = service.settings.default_client_id
        return proposal(
            cards,
            storage_folders()[0],
            lambda folder: media_films(agent_service.media, client_id, folder),
            seeding(),
        )

    file_routes(
        app,
        file_storage,
        storage_folders,
        notice=lambda *a: owner_notice(*a),
        followed=follow,
        annotate=lambda folder, entries: annotate_entries(folder, entries),
        seeds=lambda path: seeds_of_path(path),
        rebalance=lambda cards: rebalancing(cards),
        client_of=storage_client,
        link_root_of=lambda client_id: service.settings.profile(client_id).reseed_link_root,
        used_files=used_files,
    )
    from torrentlinker.library_replace import Replacements
    from torrentlinker.paths import PathMapper
    from torrentlinker.web.replace import replace_routes

    replacements = Replacements(directory, file_storage)
    replacements.local_path = lambda client, path: Path(
        PathMapper(for_client(client).setup.settings.path_mappings).to_local(str(path))
    )

    def other_file_indexes(selected: str):
        from torrentlinker.library_replace_links import TorrentFileIndex

        for profile in service.settings.client_profiles:
            if profile.enabled and profile.id != (selected or service.settings.default_client_id):
                target = service.for_client(profile.id)
                if target.configured:
                    yield TorrentFileIndex(
                        target.client(), PathMapper(target.settings.path_mappings)
                    )

    replacements.other_file_indexes = other_file_indexes
    replacements.library_roots = lambda client: (
        folder.path for folder in for_client(client).setup.settings.library_folders
    )
    replace_routes(app, replacements, lambda client_id: for_client(client_id).setup.client())

    def crash_response(request: Request, error: Exception) -> dict[str, Any]:
        return {"detail": error_message(error), "kind": type(error).__name__}

    from torrentlinker.agent.access import Access
    from torrentlinker.agent.routes import owner_routes

    agent_access = Access(directory)
    from torrentlinker.agent.server import make_server
    from torrentlinker.agent.service import AgentService

    agent_service = AgentService(
        agent_access, service, jobs, for_client, members_enabled=members_enabled
    )
    mcp_server, mcp_app = make_server(agent_service)

    from torrentlinker.accounts import OWNER as owner_account
    from torrentlinker.cleanup_rules import CleanupRules
    from torrentlinker.web.cleanup import cleanup_routes

    def cleanup_client(client_id: str) -> Any:
        from torrentlinker.paths import MappedQbit, PathMapper

        setup = for_client(client_id).setup
        return MappedQbit(setup.client(), PathMapper(setup.settings.path_mappings))

    cleanup = CleanupRules(
        directory,
        file_storage,
        agent_service.media,
        lambda: [
            owner_account,
            *(m["id"] for m in accounts.members() if not m["disabled"] and not m["invited"]),
        ],
    )
    cleanup_routes(app, cleanup, cleanup_client)

    media_servers = MediaServers(service)
    cleanup.sources.append(MediaServersWatch(media_servers))

    @app.get("/api/media-servers")
    def media_servers_state() -> dict:
        return media_servers.state()

    @app.post("/api/media-servers/{kind}/test")
    def test_media_server(kind: ServerKind, body: ServerConnection) -> dict:
        return media_servers.connect(kind, body, save=False)

    @app.post("/api/media-servers/{kind}/connect")
    def connect_media_server(kind: ServerKind, body: ServerConnection) -> dict:
        return media_servers.connect(kind, body, save=True)

    @app.post("/api/media-servers/{kind}/disconnect")
    def disconnect_media_server(kind: ServerKind) -> dict:
        return media_servers.disconnect(kind)

    def replaced(client: Any, run: dict[str, Any]) -> None:
        """The better release is complete: the film's watch state moves to its file."""
        from torrentlinker.media import identity
        from torrentlinker.media_replace import follow_replacement, follow_series_replacement

        if run["series_files"]:
            follow_series_replacement(agent_service.media, run)
        else:
            old_ids = run["old_items"]
            if run["new_library_file"]:
                files = [Path(run["new_library_file"])]
                # Earlier versions stored progress on the download during seeding.
                old_ids = [*old_ids, identity(run["download_file"])]
            else:
                new = client.torrent(run["new_hash"], with_files=True)
                if new is None:
                    return
                base = replacements.local_path(run["client"], new.save_path)
                files = [
                    base / name for name in sorted(new.files, key=lambda name: -new.files[name])
                ]
            follow_replacement(agent_service.media, run["client"], old_ids, files)
        target = run["client"]
        jobs.submit(
            "media-scan",
            lambda stop, progress: agent_service.media.scan(target, stop, progress),
            client_id=target,
        )

    from torrentlinker.auto_tidy import AutoTidy
    from torrentlinker.organisation import Organisation
    from torrentlinker.web.organisation import organisation_routes

    organisation = Organisation(file_storage)

    def read_again(client_id: str) -> None:
        from torrentlinker.web.operations import JobRequest, Operations

        Operations.run(
            for_client(client_id),
            JobRequest(kind="refresh", client_id=client_id),
            threading.Event(),
            lambda _: None,
        )

    from torrentlinker.path_follow import register_library, replace_library
    from torrentlinker.ranger import Board, RangerQueue

    def release_media(client_id: str, key: str) -> dict:
        return (
            for_client(client_id).setup.store.catalogue_metadata([key]).get(key, {}).get("media")
            or {}
        )

    board = Board(
        file_storage,
        organisation,
        agent_service.media,
        lambda: service.settings.library_folders,
        lambda: storage_folders()[1],
        seeding,
        storage_client,
        lambda: service.settings.default_client_id,
        lambda client_id: service.settings.profile(client_id).reseed_link_root,
        lambda path, kind: register_library(service, path, kind),
        lambda old, new: replace_library(service, accounts, old, new),
        release_media=release_media,
        replacement_holds=replacements.holds_for_library,
        current_seeds=seeding,
    )
    ranger = RangerQueue(directory, board, lambda: app.state.file_tasks)
    app.state.file_tasks.shutdown_requested = shutdown.is_set
    app.state.file_tasks.enabled = feature_on
    app.state.file_tasks.planner = ranger.planner

    def read_clients(ids: list[str]) -> None:
        for client_id in ids:
            read_again(client_id)

    app.state.file_tasks.refresh = read_clients
    from torrentlinker.arr_guard import ArrGuard

    arr_guard = ArrGuard(service)
    file_storage.owner_of = arr_guard.owner
    agent_service.feed_control.follows.libraries = board.libraries
    auto_tidy = app.state.auto_tidy = AutoTidy(
        directory,
        ranger.enqueue,
        enabled=lambda: feature_on("ranger"),
        activity=activities["ranger"].operation,
        release_media=release_media,
        owner_of=lambda path: file_storage.owner_of(path),
        kept_library=agent_service.feed_control.follows.kept_library,
        unpack_on_completion=file_storage.unpack_on_completion,
        completed=lambda name, state, detail: webhooks.notify(
            "failures" if state == "failed" else "downloads",
            f"{'Échec du rangement' if state == 'failed' else 'Téléchargement terminé'} : {name}",
            detail,
        ),
    )
    ranger.followed_library = auto_tidy.followed_library
    organisation_routes(app, file_storage, board, ranger)
    if feature_on("ranger"):
        ranger.resume()
    replacements.on_complete = replaced

    def upgrade_film(client_id: str, keys: list[str], cutoff: int, send, **limits) -> str:
        from torrentlinker.library_replace import FinRule
        from torrentlinker.media_replace import auto_upgrade

        with activities["files"].operation() as allowed:
            if not allowed:
                return ""
            return auto_upgrade(
                agent_service.media,
                replacements,
                client_id,
                keys,
                cutoff,
                FinRule(),
                send,
                **limits,
            )

    agent_service.feed_control.follows.upgrader = upgrade_film
    series = agent_service.feed_control.follows.series
    series.replacements = replacements
    replacements.unsafe_media_reason = service.store.unsafe_media_reason
    replacements.recover_series = series.recover_episode_plan
    replacements.series_root_allowed = series.series_root_allowed
    # Médias lists neither the old releases a replacement leaves seeding nor what the trash
    # holds where it lay on a full disk.
    agent_service.media.hidden_paths = lambda client_id: [
        *replacements.hidden_paths(client_id),
        *file_storage.trashed_in_place(),
    ]
    agent_service.torrents_workspace.ending = replacements.ending
    # "Remplacer" on a c411 replacement swaps the files through the same runner (#324).
    from torrentlinker.media_replace import old_item_ids

    agent_service.torrents_workspace.swaps = replacements
    agent_service.torrents_workspace.swap_items = lambda client_id, paths: old_item_ids(
        agent_service.media, client_id, paths
    )
    agent_service.torrents_workspace.swap_access = activities["files"].operation
    app.mount("/mcp", mcp_app)
    owner_routes(app, agent_access, service, agent_service)
    from torrentlinker.assistant.routes import routes as assistant_routes
    from torrentlinker.assistant.service import Assistant

    assistant = Assistant(directory, agent_service, mcp_server, assistant_transport)
    assistant_routes(app, assistant)
    app.state.assistant = assistant
    app.state.secure_cookie = secure_cookie
    from torrentlinker.companion_folder import ManagedCompanion

    app.state.managed_companion = ManagedCompanion(
        companion_dir,
        origin_file=directory / "companion-origin.json",
        public_url=public_url,
        needs_origin=True,
        shown_path=companion_host_dir,
    )
    if companion_dir:
        app.state.managed_companion.sync()  # keeps the folder current after an upgrade
    app.state.agent_service = agent_service
    from torrentlinker.web.feeds import feed_routes

    feed_routes(app, agent_service)
    from torrentlinker.web.reading_room import reading_room_routes

    reading_room_routes(app, service)

    from torrentlinker.web.follows import follow_routes

    follow_routes(app, agent_service)
    from torrentlinker.web.media import media_routes

    media_routes(app, agent_service, assistant)
    from torrentlinker.web.media_remote import remote_player_routes

    remote_player_routes(app, agent_service.media)
    from torrentlinker.web.subtitles import subtitle_routes

    app.state.subtitles = subtitle_routes(app, agent_service.media)
    from torrentlinker.web.music import music_routes

    app.state.music = music_routes(app, agent_service.media)
    agent_service.feed_control.follows.music.lookup = app.state.music

    def signed_in(account: str) -> JSONResponse:
        response = JSONResponse({"ok": True})
        session_cookie(response, accounts.open_session(account), SESSION_IDLE)
        return response

    from torrentlinker.jellyfin_members import JellyfinMembers
    from torrentlinker.web.jellyfin_members import jellyfin_routes

    jellyfin = (
        JellyfinMembers(accounts, media_servers)
        if members_enabled and sessions is not None
        else None
    )
    if jellyfin is not None:
        app.state.jellyfin_members = jellyfin
        jellyfin_routes(app, jellyfin)

    requests = Requests(accounts)
    if members_enabled:
        requests.recover_sends()
        member_routes(
            app,
            accounts,
            agent_service.media,
            proxy=sessions is None,
            signed_in=signed_in,
            requests=requests,
        )
        from torrentlinker.household_asks import HouseholdAsks

        household_asks = app.state.household_asks = HouseholdAsks(accounts, requests)
        from torrentlinker.series_follows import SeriesFollows

        follows = app.state.series_follows = SeriesFollows(requests, agent_service.media)
        agent_service.media.series_followed = follows.tick
        from torrentlinker.web.request_storage import request_storage_routes

        request_storage_routes(app, service, agent_service.torrents_workspace)
        request_routes(app, requests, agent_service.media, household_asks)
        from torrentlinker.web.seerr import seerr_routes

        seerr_routes(app, directory, accounts, app.state.title_requests)
        from torrentlinker.member_follows import MemberFollows
        from torrentlinker.web.member_follows import member_follow_routes

        app.state.member_follows = MemberFollows(
            requests, agent_service.feed_control.follows.series, accounts
        )
        member_follow_routes(app, app.state.member_follows)
        from torrentlinker import series_airing

        def tracker_airing(tmdb: str) -> bool:
            media = agent_service.media
            entry = next((e for e in media.series_index() if str(e["tmdb"] or "") == tmdb), None)
            return entry is not None and series_airing.entry_airing(
                media, media.agent.setup.settings.default_client_id, entry
            )

        app.state.member_follows.tracker_airing = tracker_airing
        from torrentlinker.web.member_workspace import member_workspace_routes

        member_workspace_routes(app, requests, app.state.request_approval, agent_service.media)
        from torrentlinker.web.member_assistant import member_assistant_routes

        member_assistant_routes(app, accounts, assistant, app.state.member_workspace)
        from torrentlinker.web.member_notifications import notification_routes

        notification_routes(app, accounts, service.secrets, requests, app.state.request_approval)
        app.state.notifications.owner_hook = webhooks.notice
        from torrentlinker.member_reports import MemberReports
        from torrentlinker.web.journal import member_report_routes

        member_reports = app.state.member_reports = MemberReports(accounts, app.state.notifications)

        def recent_actions(account: str) -> list[dict]:
            return [
                {
                    "title": row["title"],
                    "year": row["year"] or "",
                    "state": "available" if row["state"] == "available" else "waiting",
                    "created": row["created"],
                }
                for row in requests.mine(account)[:5]
            ]

        member_report_routes(app, member_reports, recent_actions)
        household_routes(
            app,
            accounts,
            agent_service.media,
            proxy=sessions is None,
            owner_password=lambda password: sessions is not None and sessions.verify(password),
            signed_in=signed_in,
        )
    from torrentlinker.journal import Journal
    from torrentlinker.web.journal import journal_routes

    def diagnostic_report() -> dict:
        with service.lock:
            return build_report(service.settings, service.store, jobs)

    def library_titles() -> list[str]:
        try:
            with agent_service.media.reading() as db:
                rows = db.execute(
                    "SELECT DISTINCT json_extract(body,'$.title') FROM media_items LIMIT 5000"
                ).fetchall()
        except Exception:  # noqa: BLE001 - titles only highlight; the report goes on without
            return []
        return [r[0] for r in rows if r[0]]

    journal = app.state.journal = Journal(
        directory,
        diagnostics=diagnostic_report,
        jobs=jobs.journal_rows,
        titles=library_titles,
        secrets=service.secrets.known_values,
        reports=getattr(app.state, "member_reports", None),
    )
    journal_routes(app, journal)
    app.state.requests = requests
    app.state.reset_clients = reset_clients
    app.state.accounts = accounts
    app.state.sessions = sessions
    from torrentlinker.profile_workspace import COMPANION_ROUTES
    from torrentlinker.web.profile import companion_request, profile_routes

    def client_torrents(identifier: str) -> list[Torrent]:
        return for_client(identifier).setup.client().torrents(with_files=False)

    profile_routes(
        app,
        service,
        lambda: [
            (p.name, partial(client_torrents, p.id))
            for p in service.settings.client_profiles
            if p.enabled
        ],
    )
    from torrentlinker.web.c411_session import c411_session_routes

    c411_window = c411_session_routes(app, service, host)
    if host is not None:
        owner_sessions = sessions
        assert owner_sessions is not None  # the window's own password, made at each start
        app.state.owner_session = lambda: owner_sessions.open(OWNER)
        desktop_routes(app, service, agent_service.media, host)

    from torrentlinker.web.activity import activity_routes

    app.state.activity_sample = activity_routes(
        app,
        service,
        agent_service.media,
        accounts,
        requests,
        cleanup,
        jobs,
        lambda: [
            (p.name, partial(client_torrents, p.id))
            for p in service.settings.client_profiles
            if p.enabled
        ],
        directory,
    )

    def idle() -> None:
        if jobs.active():
            raise HTTPException(409, "Wait for active jobs before changing settings.")

    @contextmanager
    def library_follows_default():
        """Médias is filed under the default client: it goes with the one chosen here."""
        agent_service.media.settled()
        before = service.settings.default_client_id
        yield
        if (now := service.settings.default_client_id) != before:
            agent_service.media.hand_over(before, now)

    # The longest matching prefix names the feature a route belongs to.
    gated_routes = {
        "/api/files": "files",
        "/api/files/disks": "disks",
        "/api/files/rebalance": "disks",
        "/api/files/organisation": "organisation",
        "/api/files/organisation/ranger": "ranger",
        "/api/media/cleanup": "files",
        "/api/media/replacements": "files",
        "/api/cross-seed": "cross-seed",
    }

    @app.middleware("http")
    async def protect(request: Request, call_next):  # type: ignore[no-untyped-def]
        # ASGI root_path may prefix the URL behind a reverse proxy.
        route = request.scope.get("path", request.url.path)
        prefix = request.scope.get("root_path", "")
        if prefix and route.startswith(prefix + "/"):
            route = route[len(prefix) :]
        feature = next(
            (
                name
                for path, name in sorted(gated_routes.items(), key=lambda item: -len(item[0]))
                if route == path or route.startswith(path + "/")
            ),
            None,
        )
        if route == "/api/cross-seed/settings":
            feature = None  # The route that turns Cross-seed on; its handler honours a server lock.
        if feature and not feature_on(feature):
            return JSONResponse({"detail": "Not found."}, status_code=404)
        if not members_enabled and (
            route in {"/join", "/notifications-worker.js"}
            or any(
                route == p or route.startswith(p + "/")
                for p in (
                    "/api/members",
                    "/api/account",
                    "/api/screen",
                    "/api/links",
                    "/api/requests",
                    "/api/wishes",
                    "/api/member-workspace",
                    "/api/member-assistant",
                    "/api/notifications",
                    "/api/reports",
                )
            )
        ):
            return JSONResponse({"detail": "Not found."}, status_code=404)
        if route in COMPANION_ROUTES:
            return await companion_request(request, route, service)
        if route.startswith(("/api/", "/documentation/")):
            if route.startswith("/api/"):
                length = request.headers.get("content-length", "0")
                # A Torrents action names every selected torrent: 11,000 are about 770 kB.
                limit = (
                    12_000_000
                    if route
                    in {
                        "/api/jobs",
                        "/api/torrents/workspace",
                        "/api/zen/plan/review",
                        "/api/prerolls/studio-save",
                        "/api/prerolls/studio-preview",
                    }
                    else 256_000
                )
                if not length.isdigit() or int(length) > limit:
                    return JSONResponse({"detail": "Request too large."}, status_code=413)
                if request.method != "GET" and request.headers.get("X-TorrentLinker") != "1":
                    return JSONResponse(
                        {"detail": "Browser request header required."}, status_code=403
                    )
            if not public(app.router.routes, request.scope):
                actor = actor_of(request)
                if actor is None:
                    return sign_in_required(request)
                if not allowed(app.router.routes, request.scope, actor):
                    return JSONResponse(
                        {"detail": "Your account does not have the Permission for this."},
                        status_code=403,
                    )
                request.state.actor = actor
        started = time.monotonic()
        watch_id = slow_watch.begin(request.method, route)
        try:
            # Updating the legacy Cross-seed rules takes the exclusive side in the handler.
            gate = activities[feature] if feature else None
            with gate.operation() if gate else nullcontext(True) as allowed_feature:
                if not allowed_feature:
                    return JSONResponse({"detail": "Not found."}, status_code=404)
                response = await call_next(request)
        except Exception as error:
            # Do not let ASGI log a raw HTTP exception containing private URLs.
            response = JSONResponse(crash_response(request, error), status_code=502)
        except BaseException:
            slow_watch.end(watch_id)
            raise
        # Uvicorn's own access log stays off, because a Torznab URL carries the API key. This
        # names the route and how long it took and nothing else — no query, no body — so a
        # page that waits says which request it waited for.
        elapsed = time.monotonic() - started
        snapshotted = slow_watch.end(watch_id)
        if elapsed >= SLOW_REQUEST:
            logger.warning(
                "%s %s answered in %.1f s%s",
                request.method,
                route,
                elapsed,
                f" [{watch_id}]" if snapshotted else "",
            )
        else:  # only in the detailed Journal; the route again, never the query
            logger.debug("%s %s %s %.2f s", request.method, route, response.status_code, elapsed)
        renewed = getattr(request.state, "renew_session", None)
        if renewed and route != "/api/logout":
            # A Member's session lasts 30 days of disuse, a Shared Screen 90: each use
            # restarts the cookie's too.
            session_cookie(response, *renewed)
        if "cache-control" not in response.headers:
            # The rest is private and never stored. Bundled files may be kept: a panel pulls a
            # dozen of them and "no-cache" made the browser revalidate every one on every page
            # load. That costs nothing over localhost and about 75 ms each over a tunnel, so a
            # remote shell spent seconds asking whether files it already held had changed.
            # Their markup still revalidates, so a new build is picked up on the next load and
            # only its scripts and styles can lag, for at most STATIC_MAX_AGE.
            response.headers["Cache-Control"] = (
                ("no-cache" if route.endswith((".html", ".htm")) else f"max-age={STATIC_MAX_AGE}")
                if route.startswith("/static/")
                else "no-store"
            )
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'self' https://www.youtube.com https://s.ytimg.com; "
            "style-src 'self'; frame-src 'self' https://www.youtube-nocookie.com; "
            "media-src 'self' blob:; img-src 'self' data:; frame-ancestors 'none'; "
            "base-uri 'self'; form-action 'self'"
        )
        if route in {
            "/static/community/view.html",
            "/static/reseed/view.html",
            "/static/upload/view.html",
            "/static/profile/view.html",
            "/static/search/view.html",
            "/static/feeds/view.html",
            "/static/torrents/view.html",
            "/static/files/view.html",
            "/static/assistant/view.html",
            "/static/media/view.html",
            "/static/documentation/view.html",
            "/static/catalogue/view.html",
            "/static/plan/view.html",
            "/static/seeding/view.html",
            "/static/settings/view.html",
            "/static/player/view.html",
            "/static/player-details/view.html",
            "/static/shell/view.html",
        }:
            # This bundled component may be embedded only by our own Web UI.
            # Other pages remain unframeable; the component has no network access.
            response.headers["Content-Security-Policy"] = (
                "default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
                + (
                    "img-src 'self' data:; "  # Médias loads its posters from the artwork URL
                    if route == "/static/media/view.html"
                    else "img-src data:; "
                    if route
                    in {
                        "/static/profile/view.html",
                        "/static/upload/view.html",
                        "/static/search/view.html",
                        "/static/assistant/view.html",
                        "/static/player-details/view.html",
                    }
                    else "img-src 'self'; "
                )
                + "frame-ancestors 'self'; base-uri 'none'; form-action 'none'"
            )
        return response

    # Outermost, so the security headers above are already on what it compresses.
    app.add_middleware(TextGZip)

    @app.exception_handler(RequestValidationError)
    async def invalid(request: Request, error: RequestValidationError) -> JSONResponse:
        # Pydantic's default response echoes inputs, including passwords.
        return JSONResponse(
            {"detail": "Invalid input. Check the required fields and their values."},
            status_code=422,
        )

    @app.post("/api/login")
    @needs(Audience.PUBLIC)
    def login(body: Login, request: Request) -> JSONResponse:
        if sessions is None:
            return JSONResponse({"detail": "The reverse proxy signs users in."}, status_code=404)
        if not members_enabled and (body.login.strip() or body.screen.strip()):
            return JSONResponse({"detail": "Not found."}, status_code=404)
        name = body.login.strip()
        keys = (
            f"address:{request.client.host if request.client else ''}",
            f"account:{name.casefold() if name else OWNER}",
        )
        if wait := throttle.wait(*keys):
            minutes = max(1, round(wait / 60))
            return JSONResponse(
                {"detail": f"Too many attempts. Try again in {minutes} min."}, status_code=429
            )
        if body.provider == "jellyfin":
            if jellyfin is None or not jellyfin.enabled_server():
                raise HTTPException(404, "Jellyfin sign-in is unavailable.")
            if not name or not body.password or body.screen:
                raise HTTPException(400, "Enter your Jellyfin sign-in name and password.")
            try:
                linked = jellyfin.sign_in(name, body.password)
            except PermissionError:
                linked = ""
            except LookupError:
                raise HTTPException(404, "Jellyfin sign-in is unavailable.") from None
            except ValueError as exc:
                raise HTTPException(502, str(exc)) from exc
            if linked is None:
                throttle.succeeded(*keys)
                return JSONResponse({"pending": True}, status_code=202)
            account = linked
        elif name:
            account = accounts.verify(name, body.password) or ""
        else:
            account = OWNER if sessions.verify(body.password) else ""
        if not account:
            if throttle.failed(*keys):
                # The Owner receives a notice when Members are enabled.
                logger.warning("Sign-in locked after repeated failures: %s", " ".join(keys))
                if members_enabled:
                    app.state.notifications.owner("locked", name or "Owner", "Sign-in locked")
            detail = "Incorrect sign-in name or password." if name else "Incorrect password."
            return JSONResponse({"detail": detail}, status_code=401)
        throttle.succeeded(*keys)
        response = JSONResponse({"ok": True})
        if body.screen.strip():
            # "Cet écran est partagé": it asks who watches and lasts 90 days of disuse.
            try:
                token = accounts.open_screen(account, body.screen)
                app.state.notifications.owner("screen", body.screen, "New Shared Screen")
            except ValueError as error:
                return JSONResponse({"detail": str(error)}, status_code=400)
            session_cookie(response, token, SCREEN_IDLE)
        elif name:
            session_cookie(response, accounts.open_session(account), SESSION_IDLE)
        else:
            session_cookie(response, sessions.open(OWNER), 43200)
        return response

    @app.post("/api/logout")
    @needs(Audience.SIGNED_IN)
    def logout(request: Request) -> JSONResponse:
        if sessions is not None:
            sessions.logout(request.cookies.get("tl_session", ""))
            accounts.end_session(request.cookies.get("tl_session", ""))
            accounts.end_screen(request.cookies.get("tl_session", ""))
        response = JSONResponse({"ok": True})
        response.delete_cookie("tl_session")
        return response

    @app.get("/api/documentation")
    @needs(Audience.SIGNED_IN)
    def documentation_index(language: str = "en") -> list[dict[str, str]]:
        return documentation.guides(language)

    @app.get("/documentation/{name:path}", response_class=HTMLResponse)
    @needs(Audience.SIGNED_IN)
    def documentation_reference(name: str, request: Request) -> HTMLResponse:
        if name not in {
            g["path"] for language in ("en", "fr") for g in documentation.guides(language)
        }:
            raise HTTPException(404, "Guide unavailable.")
        try:
            html = render(name, standalone=True, root_path=request.scope.get("root_path", ""))
        except (ValueError, OSError) as error:
            raise HTTPException(404, "Guide unavailable.") from error
        return HTMLResponse(
            '<!doctype html><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width">'
            f"<title>TorrentLinker {app_version} documentation</title><main>" + html + "</main>"
        )

    @app.get("/api/documentation/page/{name:path}")
    @needs(Audience.SIGNED_IN)
    def documentation_page(name: str) -> dict[str, str]:
        try:
            return guide_page(name)
        except (ValueError, OSError) as error:
            raise HTTPException(404, "Guide unavailable.") from error

    @app.get("/api/documentation/file/{name:path}")
    @needs(Audience.SIGNED_IN)
    def documentation_file(name: str) -> FileResponse:
        try:
            path = documentation.document_path(name)
            if path.suffix.lower() not in {".png", ".jpg", ".jpeg"}:
                raise ValueError("Not an image.")
            return FileResponse(path)
        except (ValueError, OSError) as error:
            raise HTTPException(404, "Image unavailable.") from error

    @app.get("/api/setup")
    def setup(client_id: str = "") -> dict:
        snapshot = for_client(client_id).setup.snapshot()
        return {
            **snapshot,
            "web_auth": "password" if sessions is not None else "proxy",
            "members_enabled": members_enabled,
        }

    @app.get("/api/settings/features")
    def feature_settings() -> dict:
        return service.feature_settings(forced_off)

    @app.post("/api/settings/features/{name}")
    def change_feature(name: str, body: Enabled) -> dict:
        if name not in features.FEATURES:
            raise HTTPException(404, "Unknown feature.")
        if features.locked(name, forced_off):
            raise HTTPException(403, "This feature is disabled by the server configuration.")
        before = {held: feature_on(held) for held in ("files", "ranger")}
        with ExitStack() as stack:
            # Wait for what runs in this feature and in those that build on it.
            for held in (name, *features.descendants(name)):
                if held in activities:
                    stack.enter_context(activities[held].change())
            with (
                (
                    file_storage.mutations
                    if name in activities and name != "cross-seed"
                    else nullcontext()
                ),
                service.lock,
            ):
                service.set_feature(name, body.enabled)
        if feature_on("files") and not before["files"]:
            file_storage.reconcile()
        if feature_on("ranger") and not before["ranger"]:
            ranger.resume()
        return feature_settings()

    @app.get("/api/settings")
    def settings_snapshot(client_id: str = "") -> dict:
        from torrentlinker.settings_workspace import SettingsWorkspace

        return SettingsWorkspace(for_client(client_id).setup).snapshot()

    # One saved secret for the Owner's eye button; declared before `{group}`.
    @app.post("/api/settings/reveal")
    def settings_reveal(body: dict, response: Response) -> dict:
        from torrentlinker.settings_workspace import SettingsWorkspace

        response.headers["Cache-Control"] = "no-store"
        target = for_client(body.get("client_id", "")).setup
        return {"value": SettingsWorkspace(target).reveal(body.get("secret", ""))}

    @app.post("/api/settings/{group}")
    def settings_save(group: str, body: dict) -> dict:
        from torrentlinker.settings_workspace import SettingsWorkspace

        with jobs.lock:
            idle()
            target = for_client(body.get("client_id", "")).setup
            result = SettingsWorkspace(target).save(group, body.get("value", {}))
            reset_clients()
            return result

    @app.post("/api/settings/test/{group}")
    def settings_test(group: str, body: dict) -> dict:
        from torrentlinker.settings_workspace import SettingsWorkspace

        return SettingsWorkspace(for_client(body.get("client_id", "")).setup).test_connection(
            group, body.get("value", {})
        )

    @app.get("/api/network")
    def network_snapshot() -> dict:
        if service.network is None:
            raise HTTPException(404)
        return service.network.snapshot()

    @app.post("/api/network/{action}")
    def network_action(action: Literal["save", "remove", "choose", "test"], body: dict) -> dict:
        """Undeclared: only the Owner sees or changes how the app reaches the internet."""
        network = service.network
        if network is None:
            raise HTTPException(404)
        if action == "test":
            return network.test(body)
        with jobs.lock:
            idle()
            if action == "save":
                result = network.save(body)
            elif action == "remove":
                result = network.remove(str(body.get("id", "")))
            else:
                result = network.choose(body)
            reset_clients()
            return result

    @app.post("/api/settings/file-access/{action}")
    def settings_file_access(action: str, body: dict) -> dict:
        if action not in {"snapshot", "discover", "save", "check", "browse", "remove"}:
            raise ValueError("Unknown file-access operation")
        identifier = for_client(body.get("client_id", "")).setup.settings.active_client_id
        if not isinstance(body.get("value", {}), dict):
            raise ValueError("File-access values must be an object")
        operation = "transfer-remote-browse" if action == "browse" else "transfer-access-" + action
        return agent_service.torrents_workspace.request(
            operation, {**body.get("value", {}), "client_id": identifier}
        )

    @app.post("/api/settings/storage/{action}")
    def settings_storage(action: str, body: dict) -> dict:
        from torrentlinker.settings_workspace import SettingsWorkspace

        with jobs.lock:
            idle()
            target = for_client(body.get("client_id", "")).setup
            result = SettingsWorkspace(target).storage(action, body.get("value", {}))
            if action in {"save", "download", "remove"}:
                valid = {f.path for f in service.settings.library_folders}
                for operation in [operations, *client_operations.values()]:
                    operation.library.entries[:] = [
                        e for e in operation.library.entries if e.folder.path in valid
                    ]
            return result

    @app.post("/api/settings/clients/{action}")
    def settings_clients(action: str, body: dict) -> dict:
        from torrentlinker.settings_workspace import SettingsWorkspace

        with jobs.lock:
            idle()
            target = for_client(body.get("owner_client_id", "")).setup
            with library_follows_default():
                result = SettingsWorkspace(target).clients(action, body)
            reset_clients()
            return result

    @app.get("/api/diagnostics")
    def diagnostics() -> Response:
        with service.lock:
            report = build_report(service.settings, service.store, jobs)
        return Response(
            report_json(report),
            media_type="application/json",
            headers={
                "Content-Disposition": 'attachment; filename="torrentlinker-diagnostics.json"',
            },
        )

    @app.exception_handler(PartialNamesRefused)
    async def partial_names(request: Request, error: PartialNamesRefused) -> JSONResponse:
        # The form offers to turn the option off and try again.
        return JSONResponse({"detail": str(error), "action": error.action}, status_code=409)

    @app.exception_handler(ValueError)
    async def bad_input(request: Request, error: ValueError) -> JSONResponse:
        return JSONResponse({"detail": error_message(error)}, status_code=400)

    @app.exception_handler(DownloadFolderRequired)
    async def plan_folder_required(request: Request, error: DownloadFolderRequired) -> JSONResponse:
        return JSONResponse(
            {
                "detail": str(error),
                "action": {
                    "kind": "plan-folder",
                    "client_id": error.client_id,
                    "category": error.category,
                },
            },
            status_code=400,
        )

    @app.exception_handler(Exception)
    async def failed(request: Request, error: Exception) -> JSONResponse:
        # Adapter exceptions can contain private URLs and passwords.
        return JSONResponse(
            crash_response(request, error),
            status_code=502,
        )

    @app.post("/api/setup/test-client")
    def test_client(body: Connection) -> dict:
        return for_client(body.client_id).setup.test_client(body)

    @app.post("/api/setup/client")
    def save_client(body: Connection) -> dict:
        nonlocal operations
        with jobs.lock:
            idle()
            target = for_client(body.client_id)
            old = target.setup.snapshot()
            saved = target.setup.test_client(body, save=True)
            if old["client"] != body.client or old["host"] != body.host:
                target.rows.clear()
                target.library.entries.clear()
            return saved

    @app.post("/api/clients")
    def add_client(body: Connection) -> dict:
        with jobs.lock:
            idle()
            if not body.name.strip():
                raise ValueError("Enter a name for this Torrent Client.")
            profile = service.settings.add_client(body.name, body.client)
            try:
                target = service.for_client(profile.id)
                result = target.test_client(body, save=True)
                service.configured = True
            except Exception:
                service.settings.client_profiles.remove(profile)
                raise
            return {**result, "client_id": profile.id}

    @app.post("/api/clients/default")
    def default_client(body: ClientSelection) -> dict:
        with jobs.lock:
            idle()
            service.settings.profile(body.client_id)
            with library_follows_default():
                service.settings.default_client_id = body.client_id
                service.save()
        return {"ok": True}

    @app.post("/api/clients/remove")
    def remove_client(body: ClientSelection) -> dict:
        from torrentlinker.client_profiles import pending_work, require_no_file_access

        with jobs.lock, service.lock:
            idle()
            profile = service.settings.profile(body.client_id)
            if len(service.settings.client_profiles) == 1 or pending_work(
                service.settings, service.store, profile.id
            ):
                raise ValueError("This client has pending work or is the only configured client.")
            require_no_file_access(service, profile.id)
            service.refuse_forgetting(profile)
            remaining = [p for p in service.settings.client_profiles if p.id != profile.id]
            if service.settings.active_client_id == profile.id:
                service.settings.select_client(remaining[0].id)
                service.store = service.store.for_client(remaining[0].id)
                service._client = None
            with library_follows_default():
                service.settings.client_profiles = remaining
                if service.settings.default_client_id == profile.id:
                    service.settings.default_client_id = remaining[0].id
                service.save()
            reset_clients()
        return {"ok": True}

    @app.post("/api/setup/test-indexer")
    def test_indexer(body: IndexerConnection) -> dict:
        return service.test_indexer(body)

    @app.post("/api/setup/indexer")
    def save_indexer(body: IndexerConnection) -> dict:
        with jobs.lock:
            idle()
            result = service.test_indexer(body, save=True)
            reset_clients()
            return result

    arr_connections = ArrConnections(service)

    @app.get("/api/arr")
    def arr_state() -> dict:
        return arr_connections.visible()

    @app.post("/api/arr/{source}/test")
    def test_arr(source: ArrApp, body: SourceConnection) -> dict:
        return arr_connections.connect(source, body, save=False)

    @app.post("/api/arr/{source}/connect")
    def connect_arr(source: ArrApp, body: SourceConnection) -> dict:
        return arr_connections.connect(source, body, save=True)

    @app.post("/api/arr/{source}/preview")
    def preview_arr(source: ArrApp) -> dict:
        return arr_connections.preview(source)

    from torrentlinker.arr_import import ArrImport

    arr_import = app.state.arr_import = ArrImport(
        service,
        agent_service.feed_control.follows,
        file_storage,
        range_one=auto_tidy.range_one,
    )
    agent_service.feed_control.watchers.append(arr_import.watch)
    from torrentlinker.web.daily_plan import daily_plan_routes

    daily_plan = daily_plan_routes(app, directory, jobs, for_client)
    agent_service.feed_control.watchers.append(daily_plan.tick)

    @app.post("/api/arr/{source}/import")
    def import_arr(source: ArrApp, body: ImportRequest | None = None) -> dict:
        confirm = body.confirm_disable_clients if body else False
        return arr_import.run(
            source,
            confirm_disable_clients=confirm,
            roots=body.roots if body else None,
            config=body.config if body else "",
        )

    @app.get("/api/arr/{source}/import")
    def import_arr_status(source: ArrApp) -> dict:
        return arr_import.status(source)

    @app.get("/api/arr/{source}/download-clients")
    def arr_download_clients(source: ArrApp) -> list:
        return arr_import.download_clients(source)

    @app.get("/api/arr/{source}/import/{run_id}")
    def import_arr_run(source: ArrApp, run_id: str) -> dict:
        return arr_import.status(source, run_id)

    @app.post("/api/arr/{source}/import/{run_id}/rollback")
    def rollback_arr_import(source: ArrApp, run_id: str) -> dict:
        return arr_import.rollback(source, run_id)

    @app.post("/api/arr/{source}/disconnect")
    def disconnect_arr(source: ArrApp) -> dict:
        return arr_connections.disconnect(source)

    # The Indexers Cross-seed searches. No declaration: the Owner's alone (ADR-0022, 0024).
    @app.get("/api/indexers")
    def list_indexers() -> dict:
        return {
            "indexers": service.indexer_rows(),
            "cross_seed": asdict(service.settings.cross_seed),
        }

    # Prowlarr or Jackett as a source of Indexers; declared before `{identifier}` routes.
    @app.get("/api/indexers/hub")
    def indexer_hub_state() -> dict:
        return service.hub_state()

    @app.get("/api/indexers/hub/available")
    def indexer_hub_available() -> dict:
        return service.hub_available()

    @app.post("/api/indexers/hub")
    def connect_indexer_hub(body: IndexerHubEntry) -> dict:
        with jobs.lock:
            idle()
            return service.connect_hub(body)

    @app.post("/api/indexers/hub/import")
    def import_indexer_hub(body: IndexerHubImport) -> dict:
        with jobs.lock:
            idle()
            return service.import_hub(body)

    @app.post("/api/indexers/hub/sync")
    def sync_indexer_hub() -> dict:
        with jobs.lock:
            idle()
            return service.sync_hub()

    @app.post("/api/indexers/hub/disconnect")
    def disconnect_indexer_hub() -> dict:
        with jobs.lock:
            idle()
            service.disconnect_hub()
            return {"ok": True}

    @app.post("/api/indexers/probe")
    def probe_new_indexer(body: IndexerEntry) -> dict:
        return service.probe_indexer(body)

    @app.post("/api/indexers")
    def add_indexer(body: IndexerEntry) -> dict:
        with jobs.lock:
            idle()
            return service.add_indexer(body)

    @app.post("/api/indexers/{identifier}")
    def update_indexer(identifier: str, body: IndexerEntry) -> dict:
        with jobs.lock:
            idle()
            return service.update_indexer(identifier, body)

    @app.post("/api/indexers/{identifier}/probe")
    def probe_indexer(identifier: str, body: IndexerEntry) -> dict:
        return service.probe_indexer(body, identifier)

    @app.post("/api/indexers/{identifier}/test")
    def test_indexer_entry(identifier: str) -> dict:
        return service.test_indexer_entry(identifier)

    @app.post("/api/indexers/{identifier}/remove")
    def remove_indexer(identifier: str) -> dict:
        with jobs.lock:
            idle()
            service.remove_indexer(identifier)
            return {"ok": True}

    # IRC announce channels (#291). No declaration: the Owner's alone.
    @app.get("/api/irc")
    def irc_announces() -> dict:
        return {"indexers": agent_service.feed_control.irc.views()}

    @app.get("/api/indexers/{identifier}/irc")
    def indexer_irc(identifier: str) -> dict:
        return agent_service.feed_control.irc.view(identifier)

    @app.post("/api/indexers/{identifier}/irc")
    def save_indexer_irc(identifier: str, body: IrcEntry) -> dict:
        return agent_service.feed_control.irc.save(identifier, body.model_dump(exclude_none=True))

    # SABnzbd and NZBGet (#289). No declaration: the Owner's alone. Not Torrent Clients.
    usenet = UsenetClients(service)

    @app.get("/api/usenet-clients")
    def list_usenet_clients() -> dict:
        return {"clients": usenet.rows()}

    @app.post("/api/usenet-clients/probe")
    def probe_usenet_client(body: UsenetClientEntry) -> dict:
        return usenet.probe(body)

    @app.post("/api/usenet-clients")
    def add_usenet_client(body: UsenetClientEntry) -> dict:
        with jobs.lock:
            idle()
            return usenet.add(body)

    @app.post("/api/usenet-clients/{identifier}")
    def update_usenet_client(identifier: str, body: UsenetClientEntry) -> dict:
        with jobs.lock:
            idle()
            return usenet.update(identifier, body)

    @app.post("/api/usenet-clients/{identifier}/probe")
    def probe_saved_usenet_client(identifier: str, body: UsenetClientEntry) -> dict:
        return usenet.probe(body, identifier)

    @app.post("/api/usenet-clients/{identifier}/test")
    def test_usenet_client(identifier: str) -> dict:
        return usenet.test(identifier)

    @app.post("/api/usenet-clients/{identifier}/remove")
    def remove_usenet_client(identifier: str) -> dict:
        with jobs.lock:
            idle()
            usenet.remove(identifier)
            return {"ok": True}

    # Cross-seed activity, review and rules, for the Reseed board's tab (ADR-0024). The
    # Owner's alone: it acts on the Owner's tracker accounts.
    @app.get("/api/cross-seed")
    def cross_seed_activity(
        client_id: str = "", state: str = "", limit: int = Query(500, ge=1, le=2000)
    ) -> dict:
        if state and state not in CROSS_SEED_STATES:
            raise HTTPException(400, "Unknown Cross-seed state.")
        return cross_seed(client_id).activity(state or None, limit)

    @app.post("/api/cross-seed/settings")
    def cross_seed_settings(body: CrossSeedRules) -> dict:
        with activities["cross-seed"].change(), jobs.lock:
            # Turning Cross-seed on goes through these rules, so only a server lock refuses them.
            if features.locked("cross-seed", forced_off):
                raise HTTPException(404, "Not found.")
            idle()
            return service.set_cross_seed(body)

    @app.post("/api/cross-seed/pause")
    def cross_seed_pause() -> dict:
        return service.set_cross_seed(CrossSeedRules(paused=True))

    @app.post("/api/cross-seed/resume")
    def cross_seed_resume() -> dict:
        return service.set_cross_seed(CrossSeedRules(paused=False))

    @app.get("/api/cross-seed/replacements")
    def replacement_indexers(client_id: str = "") -> dict:
        """The Indexers a replacement can be searched on, and the owner's last pick (#53)."""
        engine = cross_seed(client_id)
        last = engine.store.torrents_setting("gone_replacement_indexers", "")
        return {
            "indexers": [{"id": i.id, "name": i.name} for i in engine.targets()],
            "last": [i for i in last.split(",") if i],
        }

    @app.post("/api/cross-seed/replacements")
    def search_replacements(body: ReplacementSearch) -> dict:
        """Search a replacement for torrents whose tracker is gone (#53), in the background.
        Matches wait in the Cross-seed review; nothing is added here."""
        engine = cross_seed(body.client_id)
        known = {i.id for i in engine.targets()}
        if not body.indexer_ids or not set(body.indexer_ids) <= known:
            raise HTTPException(400, "Choose Indexers from the list.")
        if not all(re.fullmatch(r"[0-9a-fA-F]{40}", h) for h in body.hashes):
            raise HTTPException(400, "Choose torrents from the list.")
        engine.store.save_torrents_setting("gone_replacement_indexers", ",".join(body.indexer_ids))
        hashes = list(dict.fromkeys(h.lower() for h in body.hashes))
        identifier = jobs.submit(
            "gone-replacement",
            lambda stop, progress: engine.find_replacements(hashes, body.indexer_ids, stop),
            client_id=body.client_id or service.settings.default_client_id,
            parameters={"hashes": hashes, "indexers": body.indexer_ids},
        )
        return {"id": identifier}

    @app.post("/api/cross-seed/{identifier}/{action}")
    def cross_seed_act(identifier: str, action: str, client_id: str = "") -> dict:
        engine = cross_seed(client_id)
        if action == "reject":
            engine.reject(identifier)
        elif action in ("accept", "retry", "remove"):
            with jobs.lock:
                idle()
                getattr(engine, action)(identifier)
        else:
            raise HTTPException(404, "Unknown Cross-seed action.")
        return {"ok": True}

    @app.get("/api/folders")
    def folders(path: str = "") -> dict:
        return service.browse(path)

    @app.post("/api/setup/reseed-folder")
    def save_reseed_folder(body: ReseedFolder) -> dict:
        with jobs.lock:
            idle()
            setup = for_client(body.client_id).setup
            profile = setup.settings.profile()
            layout = body.layout if body.layout is not None else profile.reseed_layout
            value = body.path.strip()
            setup.owner_chose(value)
            path = str(setup.path_under_root(value)) if value else ""
            profile.reseed_link_root = path
            profile.reseed_layout = layout
            setup.save()
            return {
                "reseed_link_root": path,
                "reseed_layout": setup.settings.profile().reseed_layout,
            }

    @app.post("/api/setup/preview-folder")
    def preview_folder(body: FolderSetup) -> dict:
        service.owner_chose(body.local)
        return for_client(body.client_id).setup.preview_folder(body)

    @app.post("/api/setup/test-folder")
    def test_folder(body: FolderSetup) -> dict:
        return for_client(body.client_id).setup.folder(body, probe=True)

    @app.post("/api/setup/folder")
    def save_folder(body: FolderSetup) -> dict:
        service.owner_chose(body.local)
        with jobs.lock:
            idle()
            target = for_client(body.client_id)
            result = target.setup.folder(body, save=True)
            # Adding a folder keeps the successful scans of all other folders.
            for operation in [operations, *client_operations.values()]:
                valid = {f.path for f in service.settings.library_folders}
                operation.library.entries[:] = [
                    e for e in operation.library.entries if e.folder.path in valid
                ]
            return result

    @app.post("/api/setup/remove-folder")
    def remove_folder(body: FolderRemoval) -> dict:
        with jobs.lock:
            idle()
            target = for_client(body.client_id)
            if target.setup.store.verification_hashes():
                raise HTTPException(
                    409, "Finish pending Reseed Verifications before removing folders."
                )
            target.setup.remove_folder(body)
            if body.purpose == "library":
                for operation in [operations, *client_operations.values()]:
                    operation.library.entries[:] = [
                        e for e in operation.library.entries if str(e.folder.path) != body.local
                    ]
        return {"ok": True}

    @app.post("/api/setup/suggest-mappings")
    def suggest_mappings(body: ClientSelection) -> dict:
        with jobs.lock:
            idle()
            return for_client(body.client_id).setup.suggest_mappings()

    @app.post("/api/setup/sequential-video")
    def save_sequential_video(body: Enabled) -> dict:
        with jobs.lock:
            service.set_sequential_video(body.enabled)
            return {"ok": True}

    @app.post("/api/setup/adult-content")
    def save_adult_content(body: Enabled) -> dict:
        with jobs.lock:
            service.set_adult_content(body.enabled)
            return {"ok": True}

    @app.post("/api/setup/announce")
    def save_announce(body: Announce) -> dict:
        parsed = urlsplit(body.value)
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.hostname
            or parsed.username
            or parsed.password
        ):
            raise HTTPException(400, "Use the private Announce URL supplied by c411.")
        with jobs.lock:
            idle()
            service.secrets.update({"announce-url": body.value})
        return {"ok": True}

    @app.post("/api/search/workspace/{action}")
    def search_workspace(action: str, body: dict, client_id: str = ""):
        from torrentlinker.search_workspace import SearchWorkspace

        try:
            if action == "forecast":
                from torrentlinker.request_approval import account_margin
                from torrentlinker.web.request_storage import RequestStorage

                storage = RequestStorage(service, agent_service.torrents_workspace)
                return {
                    "storage": storage.snapshot(client_id),
                    "margin": account_margin(service.profile_workspace().state()),
                    "reservations": [],
                }
            return SearchWorkspace(for_client(client_id), jobs).request(
                action, body, send_nzb=agent_service.feed_control.follows.send_nzb
            )
        except (ValueError, KeyError) as error:
            raise HTTPException(400, str(error)) from error

    @app.post("/api/upload/workspace/{action}")
    def upload_workspace(action: str, body: dict, client_id: str = "") -> dict | list:
        from torrentlinker.upload_workspace import UploadWorkspace

        try:
            workspace = UploadWorkspace(for_client(client_id).uploads)
            if action.startswith("tool-"):
                from torrentlinker.upload_tool_jobs import tool_job

                return tool_job(
                    jobs, workspace, workspace.setup.settings.active_client_id, action, body
                )
            return workspace.request(action, body)
        except (ValueError, KeyError) as error:
            raise HTTPException(400, str(error)) from error

    @app.get("/api/upload/categories")
    def upload_categories() -> list:
        from torrentlinker.upload import PROFILES, category_name

        return [{"id": cid, "name": category_name(cid)} for cid in PROFILES]

    @app.get("/api/upload/drafts")
    def upload_drafts(client_id: str = "") -> list:
        return for_client(client_id).setup.indexer().drafts()

    @app.get("/api/upload/queue")
    def upload_queue(client_id: str = "") -> list:
        return for_client(client_id).setup.store.local_drafts()

    @app.get("/api/upload/queue/{identifier}/preview")
    def upload_queue_preview(
        identifier: str, revision: int = Query(ge=1), client_id: str = ""
    ) -> dict:
        from torrentlinker.agent.upload_presentations import draft_item

        store = for_client(client_id).setup.store
        try:
            draft = store.local_draft(identifier)
        except ValueError as error:
            raise HTTPException(404, str(error)) from error
        if draft["revision"] != revision:
            raise HTTPException(409, "Draft changed. Refresh the queue and preview it again.")
        return draft_item(draft, "0", store)

    @app.get("/api/library")
    def library(
        client_id: str = "",
        q: str = "",
        folder: str = "",
        state: str = "",
        offset: int = Query(0, ge=0),
        limit: int = Query(100, ge=1, le=200),
    ) -> dict:
        rows = [
            r
            for r in for_client(client_id).library.rows()
            if q.casefold() in r["name"].casefold()
            and (not folder or r["folder"] == folder)
            and (not state or r["state"] == state)
        ]
        from collections import Counter

        library = for_client(client_id).library
        counts = Counter(str(entry.folder.path) for entry in library.entries)
        return {
            "rows": rows[offset : offset + limit],
            "total": len(rows),
            "folder_counts": counts,
            "folder_errors": [str(error.path) for error in library.folder_errors],
        }

    @app.get("/api/reseed-workspace")
    def reseed_workspace(client_id: str = "") -> dict:
        target = for_client(client_id)
        return {
            "rows": target.reseed_workspace.rows(),
            "repair_sources": {r["id"]: r["source"] for r in target.library.repairs().rows()},
            "folder_errors": [str(e.path) for e in target.library.folder_errors],
            "folder_scans": target.setup.store.folder_scans(),
            "scanning_folders": list(target.library.scanning_folders),
            "link_root": target.setup.settings.profile().reseed_link_root,
            "paused_paths": sorted(target.reseed_workspace.paused_paths()),
        }

    @app.post("/api/reseed-workspace/control")
    def control_reseed(body: dict, client_id: str = "") -> dict:
        target = for_client(client_id).reseed_workspace
        paths = body.get("paths", [])
        if not isinstance(paths, list) or not all(isinstance(p, str) for p in paths):
            raise ValueError("Select Local Items first.")
        if body.get("action") == "enqueue":
            target.enqueue(paths, body.get("key", ""))
        elif body.get("action") == "scan":
            target.request_scan(body.get("folders"))
        elif body.get("action") == "pause-item":
            target.control(paths, paused=bool(body.get("paused")))
        else:
            raise ValueError("Unknown reseed operation.")
        return {"paused_paths": sorted(target.paused_paths())}

    from torrentlinker.poster_cache import shared_poster_cache, valid_poster_url

    posters = shared_poster_cache(directory / "posters")

    @app.get("/api/poster")
    def poster(url: str = Query("", max_length=300)) -> Response:
        # The browser may not load TMDB images itself (the page's CSP, and TMDB would see the
        # visitor's address). The server fetches only TMDB poster URLs, bounded and cached.
        if not valid_poster_url(url):
            raise HTTPException(404, "No poster.")
        data = posters.fetch(url)
        if data is None:
            raise HTTPException(404, "No poster.")
        kind = (
            "image/png"
            if data[:4] == b"\x89PNG"
            else "image/webp"
            if data[8:12] == b"WEBP"
            else "image/jpeg"
        )
        return Response(data, media_type=kind)

    @app.get("/api/queue")
    def queue(client_id: str = "") -> list:
        if client_id == "all":
            return [
                row for p in service.settings.client_profiles for row in for_client(p.id).queue()
            ]
        return for_client(client_id).queue()

    @app.post("/api/queue/retry")
    def retry_queue(keys: list[str]) -> dict:
        from torrentlinker.download_queue import entries

        with jobs.lock:
            idle()
            selected = set(keys[:1000])
            for entry in entries(service.store, all_clients=True):
                if entry.key in selected and (
                    entry.status == "refused" or (entry.status == "failed" and entry.retry_safe)
                ):
                    service.store.download_outcome(entry.key, "queued")
        return {"ok": True}

    @app.post("/api/queue/remove")
    def remove_queue(keys: list[str]) -> dict:
        with jobs.lock:
            idle()
            service.store.remove_downloads(keys[:1000])
        return {"ok": True}

    @app.get("/api/shell")
    @needs(Audience.SIGNED_IN)
    def shell_state(request: Request) -> dict:
        actor: Actor = request.state.actor
        # On a Shared Screen, "Qui regarde ?" comes first; then whoever was chosen.
        screen = (
            {"name": accounts.screen_name(actor.screen), "picking": actor.viewer == PICKING}
            if actor.screen
            else None
        )
        if not actor.owner:
            # A Member's or a Viewer's shell: Médias without the Owner's tools, the guides,
            # and for an account holder their settings ("Mon compte", Utilisateurs for a
            # manager). The setup snapshot is the Owner's; the shell reads these values instead.
            holder = not actor.viewer
            pages = [
                *(["media"] if any(actor.holds(p) for p in WATCH) else []),
                "documentation",
                *(["notifications"] if holder else []),
                *(["requests"] if actor.holds(Permission.APPROVE) else []),
                *(["member-assistant"] if actor.holds(Permission.ASSISTANT) else []),
                *(["member-search"] if actor.holds(Permission.FILMS) else []),
                *(["member-queue"] if actor.holds(Permission.QUEUE) else []),
                *(["member-torrents"] if actor.holds(Permission.TORRENTS) else []),
                *(["files"] if actor.holds(Permission.MANAGE_FILES) else []),
                *(["setup"] if holder else []),
            ]
            viewer = actor.viewer not in ("", PICKING)
            return {
                "version": app_version,
                "release": None,
                "actor": {
                    "owner": False,
                    "viewer": bool(actor.viewer),
                    "name": accounts.viewer(actor.account, actor.viewer)["name"]
                    if viewer
                    else accounts.display_name(actor.account),
                    "permissions": sorted(actor.permissions),
                    "screen": screen,
                    "asks": actor.asks,
                },
                "pages": []
                if actor.viewer == PICKING
                else features.pages(service.settings, pages, forced_off),
                "sections": [
                    "account",
                    "notifications",
                    *(["users"] if actor.holds(Permission.MANAGE_MEMBERS) else []),
                ]
                if holder
                else [],
                "setup": {
                    "configured": True,
                    "members_enabled": members_enabled,
                    "adult_content": service.settings.adult_content
                    and actor.holds(Permission.ADULT),
                    "client_id": service.settings.default_client_id,
                    "default_client_id": service.settings.default_client_id,
                    "web_auth": "password" if sessions is not None else "proxy",
                    "clients": [],
                    "capabilities": {},
                },
            }
        release = check_for_update(directory / "release-check.json", current=app_version)
        return {
            "version": app_version,
            "release": {"tag": release.tag, "url": release.url} if release else None,
            "pages": features.pages(
                service.settings,
                [
                    "zen",
                    "library",
                    "upload",
                    "search",
                    "feeds",
                    "torrents",
                    "assistant",
                    "media",
                    "reading",
                    "files",
                    *(["requests", "notifications"] if members_enabled else []),
                    "jobs",
                    "documentation",
                    "setup",
                ],
                forced_off,
            ),
            # Zen's Community and Profile tabs are not menu pages: they follow these.
            "features": {name: feature_on(name) for name in features.PAGES},
            "setup": setup(),
            "actor": {
                "owner": True,
                "viewer": False,
                "name": "",
                "permissions": sorted(Permission),
                "screen": screen,
            },
        }

    @app.get("/api/zen/catalogue")
    def zen_catalogue() -> dict:
        from torrentlinker.web.planning import catalogue_status

        return catalogue_status(service)

    @app.get("/api/zen/plan")
    def zen_plan(client_id: str = "") -> dict:
        with jobs.lock:
            from torrentlinker.queue_zen import projected_gain
            from torrentlinker.seeding import seeding

            ops = for_client(client_id)
            result = ops.planner.read()
            settings = ops.setup.settings
            observed = ops.observed
            cached = {
                r.infohash: r for r in ops.setup.store.catalogue([t.hash.lower() for t in observed])
            }
            seeded = seeding(settings.zen, observed, settings.indexer.url, catalogue=cached)
            result["projection"] = projected_gain(
                settings, ops.setup.store, seeded, ops.planner.current
            )
            return result

    @app.get("/api/zen/preferences")
    def zen_preferences() -> dict:
        from torrentlinker.web.zen_preferences import snapshot

        return snapshot(service.settings)

    @app.post("/api/zen/plan/review")
    def review_zen_plan(body: JobRequest) -> dict:
        with jobs.lock:
            idle()
            return for_client(body.client_id).planner.review(
                body.plan_id,
                body.plan_selection or body.hashes,
            )

    @app.post("/api/zen/preferences")
    def save_zen_preferences(body: ZenPreferences) -> dict:
        with jobs.lock:
            idle()
            body.apply(service.settings)
            service.save()
            if body.model_fields_set - {"uploads", "download_speed"}:
                for profile in service.settings.client_profiles:
                    for_client(profile.id).planner.clear()
            return zen_preferences()

    @app.get("/api/zen/seeding")
    def zen_seeding(
        client_id: str = "",
        q: str = "",
        state: str = "",
        tracker: str = "",
        tag: str = "",
        size_min: float | None = Query(None, ge=0, allow_inf_nan=False),
        size_max: float | None = Query(None, ge=0, allow_inf_nan=False),
        note_min: float | None = Query(None, ge=0, allow_inf_nan=False),
        zen_min: float | None = Query(None, ge=0, allow_inf_nan=False),
        weight_min: float | None = Query(None, ge=0, allow_inf_nan=False),
        seed_max: float | None = Query(None, ge=0, allow_inf_nan=False),
        days_min: float | None = Query(None, ge=0, allow_inf_nan=False),
        group: str = "",
        descendants: bool = False,
        sort: Literal[
            "name", "size", "seeders", "seed_days", "zen", "note", "ratio", "weight"
        ] = "zen",
        descending: bool = True,
        offset: int = Query(0, ge=0),
        limit: int = Query(100, ge=1, le=200),
    ) -> dict:
        from torrentlinker.seeding import combined_seeding
        from torrentlinker.web.seeding import SeedingFilters, seeding_page

        targets = (
            [for_client(p.id) for p in service.settings.client_profiles if p.enabled]
            if client_id == "all"
            else [for_client(client_id)]
        )
        observed = [t for target in targets for t in target.observed]
        settings = service.settings
        view = combined_seeding(
            settings.zen,
            observed,
            settings.indexer.url,
            settings.uploads,
            catalogue={
                r.infohash: r for r in service.store.catalogue([t.hash.lower() for t in observed])
            },
            categories=settings.indexer_categories,
        )
        result = seeding_page(
            view,
            settings.zen,
            settings.uploads,
            query=q,
            filters=SeedingFilters(
                state=state,
                tracker=tracker,
                tag=tag,
                size_min=size_min,
                size_max=size_max,
                note_min=note_min,
                zen_min=zen_min,
                weight_min=weight_min,
                seed_max=seed_max,
                days_min=days_min,
            ),
            group=group,
            descendants=descendants,
            sort=sort,
            descending=descending,
            offset=offset,
            limit=limit,
        )
        result["client_errors"] = [
            {"name": target.setup.settings.profile().name, "message": target.connection_error}
            for target in targets
            if target.connection_error
        ]
        return result

    @app.post("/api/torrents/workspace")
    def torrent_workspace(body: dict) -> dict:
        return agent_service.torrents_workspace.request(body["action"], body.get("body"))

    @app.get("/api/torrents")
    def torrents(
        client_id: str = "",
        q: str = "",
        sort: str = "name",
        descending: bool = False,
        offset: int = Query(0, ge=0),
        limit: int = Query(100, ge=1, le=200),
        tracker: str = "",
        state: str = "",
        category: str = "",
        tag: str = "",
    ) -> dict:
        targets = (
            [for_client(p.id) for p in service.settings.client_profiles if p.enabled]
            if client_id == "all"
            else [for_client(client_id)]
        )
        from torrentlinker.seeding import combined_seeding

        observed = [t for target in targets for t in target.observed]
        combined = combined_seeding(
            service.settings.zen,
            observed,
            service.settings.indexer.url,
            catalogue={
                r.infohash: r for r in service.store.catalogue([t.hash.lower() for t in observed])
            },
        )
        combined_zen = {
            "count": combined.count,
            "daily": combined.day.total,
            "paid": combined.day.paid,
        }
        all_rows = [r for target in targets for r in target.rows]
        rows = [
            r
            for r in all_rows
            if q.casefold() in r["name"].casefold()
            and (
                not tracker
                or any(tracker_group(tracker) == tracker_group(host) for host in r["trackers"])
            )
            and (not state or r["status"] == state)
            and (not category or any(category == " / ".join(c) for c in r["categories"]))
            and (not tag or tag in r["tags"])
        ]
        if sort not in {
            "name",
            "client_name",
            "status",
            "size",
            "progress",
            "download",
            "upload",
            "ratio",
            "seeds",
            "peers",
            "zen",
            "note",
        }:
            raise HTTPException(400, "Unknown sort column.")

        def sort_value(row):
            if sort in {"seeds", "peers"}:
                return peer_count_order(row[sort], row.get("total_" + sort, -1))
            return row[sort]

        rows.sort(
            key=lambda r: (
                sort_value(r) is None,
                sort_value(r).casefold() if isinstance(sort_value(r), str) else sort_value(r) or 0,
            ),
            reverse=descending,
        )
        return {
            "rows": rows[offset : offset + limit],
            "total": len(rows),
            "zen": combined_zen,
            "client_errors": [
                {"name": t.setup.settings.profile().name, "message": t.connection_error}
                for t in targets
                if t.connection_error
            ],
            "trackers": sorted({tracker_group(h) for r in all_rows for h in r["trackers"] if h}),
            "categories": sorted({" / ".join(c) for r in all_rows for c in r["categories"] if c}),
            "tags": sorted({t for r in all_rows for t in r["tags"]}),
            "counts": {
                "status": dict(Counter(r["status"] for r in all_rows)),
                "tags": dict(Counter(t for r in all_rows for t in r["tags"])),
                "trackers": dict(
                    Counter(
                        g for r in all_rows for g in {tracker_group(h) for h in r["trackers"] if h}
                    )
                ),
                "categories": dict(
                    Counter(" / ".join(c) for r in all_rows for c in r["categories"] if c)
                ),
                "all": len(all_rows),
            },
        }

    unregistered_cache: dict[str, tuple[float, dict]] = {}

    @app.get("/api/torrents/unregistered")
    def unregistered_torrents(client_id: str = "all", refresh: bool = False) -> dict:
        """The torrents a tracker calls unregistered (#264); only a list, nothing is removed."""
        from torrentlinker.unregistered import CACHE_SECONDS as UNREGISTERED_CACHE_SECONDS
        from torrentlinker.unregistered import unregistered

        profiles = [
            p for p in service.settings.client_profiles if p.enabled and client_id in {"all", p.id}
        ]
        if not profiles:
            raise HTTPException(404, "Unknown client.")
        clients, down = [], []
        for p in profiles:
            try:
                clients.append((p.id, p.name, for_client(p.id).setup.client()))
            except Exception as error:  # noqa: BLE001 - one client not set up hides no other
                down.append({"client_id": p.id, "name": p.name, "message": str(error)})
        now = time.monotonic()
        merged: dict = {"torrents": [], "unsupported": [], "errors": list(down)}
        for entry in clients:
            hit = unregistered_cache.get(entry[0])
            if hit is None or refresh or now - hit[0] > UNREGISTERED_CACHE_SECONDS:
                hit = (now, unregistered([entry]))
                unregistered_cache[entry[0]] = hit
            for key in merged:
                merged[key] += hit[1][key]
        merged["torrents"].sort(key=lambda r: (r["client"].casefold(), r["name"].casefold()))
        merged["count"] = len(merged["torrents"])
        return merged

    @app.get("/api/torrents/{infohash}/files")
    def torrent_files(infohash: str, client_id: str = "") -> list:
        """The file list of one torrent, for the Files tab under the Torrents table."""
        if len(infohash) != 40 or any(c not in "0123456789abcdefABCDEF" for c in infohash):
            raise HTTPException(400, "Invalid torrent hash.")
        found = for_client(client_id).setup.client().file_listing(infohash.lower())
        return [
            {"index": f.index, "name": f.name, "size": f.size, "wanted": f.wanted} for f in found
        ]

    @app.post("/api/jobs", status_code=202)
    def start_job(body: JobRequest) -> dict:
        with jobs.lock:
            if body.client_id == "all":
                if body.kind != "refresh":
                    raise ValueError("Choose a target client before making changes.")
                targets = [for_client(p.id) for p in service.settings.client_profiles if p.enabled]

                def refresh_all(stop, progress):
                    results = []
                    for target in targets:
                        try:
                            result = target.run(body, stop, progress)
                        except Exception as error:
                            target.connection_error = error_message(error)
                            result = {"error": target.connection_error}
                        results.append(
                            {"client_id": target.setup.settings.active_client_id, **result}
                        )
                    return results

                return {"id": jobs.submit("refresh", refresh_all, client_id="all")}
            body = body.model_copy(
                update={"client_id": body.client_id or service.settings.default_client_id}
            )
            target = for_client(body.client_id)
            parameters = body.model_dump(
                mode="json", exclude_defaults=True, exclude={"kind", "client_id"}
            )
            existing = jobs.check_capacity(body.kind, body.client_id, parameters=parameters)
            if existing is not None:
                return {"id": existing}
            if body.kind == "catalogue" and any(
                row["kind"] == "catalogue" and row["status"] in {"queued", "running"}
                for row in jobs.list()
            ):
                raise ValueError(
                    "A Catalogue fetch is already running. Pause it or wait for it to finish."
                )
            target.validate(body)
            if (
                body.kind == "manage"
                and body.action in {"delete", "remove"}
                and not consent(body.client_id).consume(body)
            ):
                raise HTTPException(409, "Review and confirm the selected torrents first.")

            def execute(stop, progress):
                try:
                    return target.run(body, stop, progress)
                except Exception as error:
                    if body.kind == "refresh":
                        target.connection_error = error_message(error)
                    raise

            identifier = jobs.submit(
                body.kind,
                execute,
                client_id=body.client_id,
                parameters=parameters,
            )
        return {"id": identifier}

    @app.post("/api/confirm")
    def confirm(body: JobRequest) -> dict:
        with jobs.lock:
            body = body.model_copy(
                update={"client_id": body.client_id or service.settings.default_client_id}
            )
            return consent(body.client_id).preview(body)

    @app.get("/api/jobs")
    def list_jobs() -> list:
        return jobs.list()

    @app.get("/api/jobs/{identifier}")
    def read_job(identifier: str) -> dict:
        try:
            return jobs.get(identifier)
        except KeyError:
            raise HTTPException(404, "Job not found.") from None

    @app.post("/api/jobs/{identifier}/cancel")
    def cancel_job(identifier: str) -> dict:
        try:
            jobs.cancel(identifier)
        except KeyError:
            raise HTTPException(404, "Job not found.") from None
        return {"ok": True}

    @app.post("/api/jobs/{identifier}/plan-now")
    def plan_from_cache(identifier: str) -> dict:
        try:
            jobs.plan_now(identifier)
        except KeyError:
            raise HTTPException(404, "Job not found.") from None
        return {"ok": True}

    @app.post("/api/jobs/{identifier}/pause-reseed")
    def pause_reseed(identifier: str, paused: bool = True) -> dict:
        try:
            jobs.pause_reseed(identifier, paused)
        except KeyError:
            raise HTTPException(404, "Job not found.") from None
        return {"ok": True}

    from torrentlinker.web.community_site import community_site_routes

    community_site_routes(app, service)

    assets = Path(__file__).parent / "static"
    app.mount("/static", VersionedStatic(directory=assets), name="static")

    @app.get("/notifications-worker.js")
    @needs(Audience.PUBLIC)
    def notifications_worker() -> FileResponse:
        return FileResponse(assets / "notifications-worker.js", media_type="text/javascript")

    @app.get("/healthz")
    @needs(Audience.PUBLIC)
    def health() -> dict:
        return {"status": "ok"}

    @app.get("/join")
    @needs(Audience.PUBLIC)
    def join() -> HTMLResponse:
        # An invitation or password link, outside the app; its token stays in the fragment.
        html = (assets / "join.html").read_text(encoding="utf-8")
        return HTMLResponse(
            html.replace("{{ app_version }}", app_version).replace(
                "{{ members_enabled }}", str(members_enabled).lower()
            )
        )

    @app.get("/")
    @needs(Audience.PUBLIC)
    def shell() -> HTMLResponse:
        html = (assets / "index.html").read_text(encoding="utf-8")
        if host is not None:
            chosen = service.settings
            language = chosen.language if chosen.language in ("en", "fr") else ""
            theme = chosen.theme if chosen.theme in ("light", "dark") else ""
            html = html.replace(
                "</head>",
                f'<script src="static/desktop.js" data-language="{language}" '
                f'data-theme="{theme}"></script></head>',
            )
        return HTMLResponse(
            versioned(html)
            .replace(
                "{{ jellyfin_enabled }}", str(bool(jellyfin and jellyfin.enabled_server())).lower()
            )
            .replace("{{ app_version }}", app_version)
            .replace("{{ members_enabled }}", str(members_enabled).lower())
        )

    return app
