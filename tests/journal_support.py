"""A served app with a believable Journal: logs, jobs, a Member and their requests."""

import socket
import sqlite3
import threading
import time
from contextlib import contextmanager
from datetime import datetime

from tests.shell_support import wait_for_server
from tests.test_web_plan_execution import prepared
from torrentlinker.accounts import Permission
from torrentlinker.member_requests import FilmAsk
from torrentlinker.slow_watch import PREFIX
from torrentlinker.web.app import create_app

PASSKEY = "9f8e7d6c5b4a39281706f5e4d3c2b1a0"
APIKEY = "0a1b2c3d4e5f60718293a4b5c6d7e8f9"
RELEASE = "Invincible.2021.S03.MULTi.VF2.1080p.WEB.EAC3.5.1.H265-FW"
TITLES = ["Doctor Who", "Invincible", "Mashle : Magic and Muscles"]
SNAPSHOT = {
    "requests": [{"id": "ab12cd34", "method": "GET", "route": "/api/requests", "after": 2.0}],
    "threads": [
        {
            "thread": "torrentlinker-films",
            "frames": ["Films.sync_index", "Films._scan_folder"],
            "file": "films.py",
            "waiting": False,
        },
        {
            "thread": "AnyIO worker thread",
            "frames": ["AgeRatings.age_rating", "FairRLock.acquire"],
            "file": "fair_lock.py",
            "waiting": True,
        },
    ],
}


def seed_logs(config, now):
    def line(ago, level, name, text):
        stamp = datetime.fromtimestamp(now - ago).strftime("%Y-%m-%d %H:%M:%S,000")
        return f"{stamp} {level} torrentlinker.{name}: {text}\n"

    logs = config / "logs"
    logs.mkdir(exist_ok=True)
    body = "".join(
        [
            line(600, "INFO", "web.app", f"Release proposed : {RELEASE}"),
            line(560, "INFO", "media", "Série ouverte : Doctor Who (1963) : 26 saisons"),
            line(540, "INFO", "media", "Chemin lu : /library/Series/Mashle/S01E01.mkv"),
            line(
                500, "INFO", "requests", "Demande reçue : Invincible · saison 3 (lea@example.com)"
            ),
            line(
                420,
                "WARNING",
                "indexers",
                f"announce https://tracker.c411.org/announce/{PASSKEY} failed (timeout)",
            ),
            line(
                400,
                "WARNING",
                "web.app",
                f"Mot de passe web : tentative refusée depuis 192.168.1.20 (password=hunter2xyz) "
                f"GET /api/torznab?apikey={APIKEY}",
            ),
            line(
                380,
                "WARNING",
                "web.app",
                "Mot de passe web : tentative refusée depuis 192.168.1.20",
            ),
            line(300, "WARNING", "slow", PREFIX + __import__("json").dumps(SNAPSHOT)),
            line(280, "WARNING", "web.app", "GET /api/requests answered in 47.6 s [ab12cd34]"),
            line(
                200, "WARNING", "web.app", "GET /api/media/tracker-series/landing answered in 9.2 s"
            ),
            line(100, "ERROR", "feeds", "Feed refresh failed: ConnectionError"),
        ]
    )
    (logs / f"torrentlinker-{datetime.fromtimestamp(now).date()}.log").write_text(body)


@contextmanager
def serve(tmp_path, *, members=True):
    import uvicorn

    config, setup, _, _ = prepared(tmp_path)
    app = create_app(
        config,
        members_enabled=members,
        password="test-password-long",
        service_override=setup,
        monitor_verifications=False,
    )
    now = time.time()
    seed_logs(config, now)
    app.state.journal.titles = lambda: TITLES
    with sqlite3.connect(config / "jobs.sqlite") as db:
        for number, (kind, status) in enumerate(
            [("series-index", "completed"), ("catalogue-sync", "completed"), ("scan", "running")]
        ):
            db.execute(
                "INSERT INTO jobs (id,kind,status,created,progress,result,error,client_id,lane,"
                "subject) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (
                    f"job{number}",
                    kind,
                    status,
                    now - 30 * (number + 1),
                    "{}",
                    "{}",
                    "",
                    "default",
                    "batch",
                    "{}",
                ),
            )
    if members:
        lea = app.state.accounts.create(
            "Léa",
            "lea",
            {Permission.FILMS, Permission.REQUEST, Permission.WISH},
            password="lea-password-long",
        )
        for number, (title, year) in enumerate(
            [("Mashle : Magic and Muscles", "2023"), ("Invincible", "2021"), ("Sick", "2022")]
        ):
            app.state.requests.ask_film(lea, FilmAsk(f"tmdb-{number}", title, year, 5 * 10**9))
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        server = uvicorn.Server(uvicorn.Config(app, log_level="warning"))
        worker = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        worker.start()
        try:
            wait_for_server(server, worker)
            yield app, f"http://127.0.0.1:{listener.getsockname()[1]}/"
        finally:
            server.should_exit = True
            worker.join(timeout=5)
