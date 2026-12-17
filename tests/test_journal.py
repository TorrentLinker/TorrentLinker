"""The Journal, its one-hour detail switch, the report builder and a Member's report (ADR-0038)."""

import json
import logging
import time
from datetime import datetime
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient

from tests.test_web_jobs import Client, login
from torrentlinker import journal_logs
from torrentlinker.accounts import Permission
from torrentlinker.journal import ISSUES, VERBOSE_SECONDS, Journal
from torrentlinker.slow_watch import PREFIX
from torrentlinker.web.app import create_app

PASSKEY = "9f8e7d6c5b4a39281706f5e4d3c2b1a0"
RELEASE = "Invincible.2021.S03.MULTi.VF2.1080p.WEB.EAC3.5.1.H265-FW"


def stamp(at):
    return datetime.fromtimestamp(at).strftime("%Y-%m-%d %H:%M:%S,000")


def write_log(directory, lines):
    """Lines of (time, level, logger, message) in today's file."""
    directory.mkdir(parents=True, exist_ok=True)
    body = "".join(f"{stamp(at)} {level} {name}: {text}\n" for at, level, name, text in lines)
    path = directory / f"torrentlinker-{datetime.fromtimestamp(lines[0][0]).date()}.log"
    path.write_text(body, encoding="utf-8")


class Clock:
    def __init__(self, now):
        self.now = now

    def __call__(self):
        return self.now


@pytest.fixture(autouse=True)
def quiet_levels():
    yield
    logging.getLogger("torrentlinker").setLevel(logging.NOTSET)


def test_the_detail_switch_lasts_an_hour_survives_a_restart_and_switches_itself_off(tmp_path):
    clock = Clock(time.time())
    journal = Journal(tmp_path, clock=clock)
    assert journal.verbose_until() == 0
    until = journal.set_verbose(True)
    assert until == clock.now + VERBOSE_SECONDS == 3600 + clock.now
    assert logging.getLogger("torrentlinker").level == logging.DEBUG
    journal.close()

    clock.now += 1800  # a restart half an hour later: the state is on disk, server side
    restarted = Journal(tmp_path, clock=clock)
    assert restarted.verbose_until() == until
    assert logging.getLogger("torrentlinker").level == logging.DEBUG
    assert json.loads((tmp_path / "journal.json").read_text())["verbose_until"] == until

    clock.now = until + 1  # the hour is over, whoever asks
    assert restarted.verbose_until() == 0
    assert logging.getLogger("torrentlinker").level == logging.NOTSET
    assert restarted.listing()["verbose_until"] == 0
    restarted.set_verbose(True)
    restarted.set_verbose(False)
    assert restarted.verbose_until() == 0
    restarted.close()


def test_the_timer_switches_the_level_off_by_itself(tmp_path, monkeypatch):
    from torrentlinker import journal as module

    monkeypatch.setattr(module, "VERBOSE_SECONDS", 0.2)
    journal = Journal(tmp_path)
    journal.set_verbose(True)
    assert logging.getLogger("torrentlinker").level == logging.DEBUG
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline and logging.getLogger("torrentlinker").level == logging.DEBUG:
        time.sleep(0.05)
    assert logging.getLogger("torrentlinker").level == logging.NOTSET
    assert json.loads((tmp_path / "journal.json").read_text())["verbose_until"] == 0
    journal.close()


def test_the_list_groups_errors_pairs_slow_pages_with_their_snapshot_and_filters(tmp_path):
    now = time.time()
    snapshot = {
        "requests": [{"id": "ab12cd34", "method": "GET", "route": "/api/requests", "after": 2.0}],
        "threads": [
            {
                "thread": "torrentlinker-films",
                "frames": ["Films.sync", "Films._scan"],
                "file": "films.py",
                "waiting": False,
            }
        ],
    }
    write_log(
        tmp_path / "logs",
        [
            (now - 90, "INFO", "torrentlinker.web.app", "started"),
            (now - 80, "WARNING", "torrentlinker.web.app", "Sign-in locked for 10.0.0.9"),
            (now - 70, "WARNING", "torrentlinker.web.app", "Sign-in locked for 10.0.0.9"),
            (now - 60, "WARNING", "torrentlinker.slow", PREFIX + json.dumps(snapshot)),
            (
                now - 50,
                "WARNING",
                "torrentlinker.web.app",
                "GET /api/requests answered in 47.6 s [ab12cd34]",
            ),
            (now - 40, "WARNING", "torrentlinker.web.app", "GET /api/media answered in 2.4 s"),
            (now - 30, "ERROR", "torrentlinker.feeds", "feed failed"),
        ],
    )
    jobs = [
        {
            "id": "j1",
            "kind": "series-index",
            "status": "completed",
            "created": now - 20,
            "error": None,
        }
    ]
    journal = Journal(tmp_path, jobs=lambda: jobs)
    data = journal.listing()
    assert data["counts"] == {"all": 5, "error": 2, "slow": 2, "job": 1, "report": 0}
    kinds = [e["kind"] for e in data["entries"]]
    assert kinds == ["job", "error", "slow", "slow", "error"]  # newest first
    locked = next(e for e in data["entries"] if e["kind"] == "error" and e["count"] == 2)
    assert locked["text"] == "Sign-in locked for «IP retirée»" and locked["where"] == ["web.app"]
    slow = next(e for e in data["entries"] if e["kind"] == "slow" and e["seconds"] == 47.6)
    assert slow["threads"][0]["frames"] == ["Films.sync", "Films._scan"] and slow["snapshot"]
    other = next(e for e in data["entries"] if e["kind"] == "slow" and e["seconds"] == 2.4)
    assert other["threads"] == [] and not other["snapshot"]
    assert [e["kind"] for e in journal.listing("slow")["entries"]] == ["slow", "slow"]
    assert [e["route"] for e in journal.listing("", "media")["entries"]] == ["/api/media"]
    assert journal.listing("", "media")["counts"]["all"] == 1
    assert data["retention"] == {"days": 14, "max_mb": 50}


def test_clearing_deletes_the_files_and_hides_what_came_before(tmp_path):
    now = time.time()
    write_log(tmp_path / "logs", [(now - 50, "ERROR", "torrentlinker.a", "old error")])
    jobs = [{"id": "j1", "kind": "scan", "status": "completed", "created": now - 40, "error": None}]
    clock = Clock(now)
    journal = Journal(tmp_path, jobs=lambda: jobs, clock=clock)
    assert journal.listing()["counts"]["all"] == 2
    journal.clear()
    assert not journal_logs.log_files(tmp_path / "logs")
    assert journal.listing()["entries"] == []


def test_the_report_is_cleaned_on_the_server_and_its_lines_are_numbered_once(tmp_path):
    now = time.time()
    write_log(
        tmp_path / "logs",
        [
            (now - 100, "INFO", "torrentlinker.web.app", f"Release proposed: {RELEASE}"),
            (
                now - 90,
                "WARNING",
                "torrentlinker.indexers",
                f"announce https://t.c411.org/announce/{PASSKEY} failed",
            ),
            (
                now - 80,
                "WARNING",
                "torrentlinker.qbit",
                "Login refused for http://lea:pw99887766@192.168.1.5:8080",
            ),
            (
                now - 70,
                "INFO",
                "torrentlinker.media",
                "scan /home/alex/Films/Mashle/Mashle.S01E01.mkv",
            ),
            (now - 7200, "INFO", "torrentlinker.old", "two hours ago, outside the window"),
        ],
    )
    diagnostics = {
        "runtime": {"app_version": "0.99.0", "os": "Linux"},
        "preferences": {"language": "fr"},
        "clients": [{"alias": "client-1", "connection": {"scheme": "http", "scope": "local"}}],
        "recent_jobs": None,
    }
    journal = Journal(
        tmp_path,
        diagnostics=lambda: diagnostics,
        titles=lambda: ["Mashle"],
        secrets=lambda: ["pw99887766"],
    )
    report = journal.report("Le film bloque\nsur Mashle (2023)", "Qu’il démarre", now - 60)
    ids = [line["id"] for block in report["blocks"] for line in block["lines"]]
    assert ids == list(range(len(ids)))
    text = "\n".join(
        "".join(seg["v"] for seg in line["segs"])
        for block in report["blocks"]
        for line in block["lines"]
    )
    for secret in (PASSKEY, "pw99887766", "192.168.1.5", "alex", "lea:"):
        assert secret not in text, secret
    assert (
        "«passkey retiré»" in text
        and "«IP retirée»" in text
        and "«chemin raccourci»/Mashle.S01E01.mkv" in text
    )
    assert "outside the window" not in text
    assert "runtime: " in text and '"app_version":"0.99.0"' in text
    assert "Ce qui s’est passé : Le film bloque\nsur Mashle (2023)" in text
    assert "Ce qui était attendu : Qu’il démarre" in text
    titles = [
        s["v"]
        for b in report["blocks"]
        for line in b["lines"]
        for s in line["segs"]
        if s["t"] == "title"
    ]
    assert RELEASE in titles and "Mashle (2023)" in titles
    assert report["blocks"][1]["title"] == "Journal · 30 dernières minutes"
    assert report["file"].startswith("torrentlinker-rapport-") and report["file"].endswith(".txt")


def test_the_github_link_carries_the_description_and_never_a_log(tmp_path):
    now = time.time()
    write_log(
        tmp_path / "logs",
        [
            (
                now - 10,
                "WARNING",
                "torrentlinker.indexers",
                f"announce /announce/{PASSKEY} LOGLINE-MARKER",
            )
        ],
    )
    journal = Journal(
        tmp_path,
        titles=lambda: ["Mashle"],
        diagnostics=lambda: {"runtime": {"app_version": "1.2.3"}},
    )
    report = journal.report(
        f"Le téléchargement de Mashle reste bloqué. Mon e-mail est lea@example.com {PASSKEY}",
        "Qu’il démarre",
        now,
    )
    for flag in ("titles", "no_titles"):
        url = report["github"][flag]
        assert url.startswith(ISSUES + "?")
        query = parse_qs(urlsplit(url).query)
        assert set(query) == {"title", "body"}
        body = query["body"][0]
        assert "LOGLINE-MARKER" not in url and "LOGLINE-MARKER" not in body
        assert "announce" not in body and PASSKEY not in url and "lea@example.com" not in url
        assert "«e-mail retiré»" in body and "Version: " not in body  # French by default
        assert "Version : 1.2.3" in body and "Fichier joint : torrentlinker-rapport-" in body
        assert len(url) < 2000
        assert query["title"][0] == (
            "Le téléchargement de Mashle reste bloqué"
            if flag == "titles"
            else "Le téléchargement de «titre retiré» reste bloqué"
        )
    assert "Mashle" in report["github"]["titles"] and "Mashle" not in report["github"]["no_titles"]
    english = journal.report("It hangs", "", now, "en")
    body = parse_qs(urlsplit(english["github"]["titles"]).query)["body"][0]
    assert "Attached file: torrentlinker-rapport-" in body and "Expected" not in body


@pytest.fixture
def server(tmp_path):
    app = create_app(
        tmp_path,
        members_enabled=True,
        password="test-password-long",
        connector=lambda *args: Client(),
        monitor_verifications=False,
    )
    with TestClient(app) as browser:
        yield app, browser


def test_journal_routes_are_the_owner_s_alone_and_work_for_the_owner(server):
    app, browser = server
    login(browser)
    assert browser.get("/api/journal").json()["retention"]["days"] == 14
    assert (
        browser.post("/api/journal/verbose", json={"on": True}).json()["verbose_until"]
        > time.time()
    )
    assert browser.get("/api/journal").json()["verbose_until"] > 0
    browser.post("/api/journal/verbose", json={"on": False}).raise_for_status()
    assert browser.post("/api/journal/report", json={"what": " "}).status_code == 400
    report = browser.post(
        "/api/journal/report", json={"what": "Ça bloque", "language": "fr"}
    ).json()
    assert [b["title"] for b in report["blocks"]][0] == "Rapport"
    assert "text" in browser.get("/api/journal/download").json()

    member = app.state.accounts.create("Léa", "lea", {Permission.REQUEST})
    for method, path in (
        ("get", "/api/journal"),
        ("post", "/api/journal/verbose"),
        ("post", "/api/journal/clear"),
        ("get", "/api/journal/download"),
        ("post", "/api/journal/report"),
        ("post", "/api/journal/reports/x/done"),
    ):
        browser.cookies.clear()
        browser.cookies.set("tl_session", app.state.accounts.open_session(member))
        assert (
            getattr(browser, method)(path, **({"json": {}} if method == "post" else {})).status_code
            == 403
        ), path


def test_a_member_reports_to_the_owner_who_marks_it_handled_and_the_member_is_told(server):
    app, browser = server
    login(browser)
    app.state.accounts.db.execute("PRAGMA foreign_keys=ON")
    lea = app.state.accounts.create("Léa", "lea", {Permission.REQUEST})
    browser.cookies.clear()
    browser.cookies.set("tl_session", app.state.accounts.open_session(lea))

    assert browser.get("/api/reports/recent-actions").json() == {"actions": []}
    sent = browser.post(
        "/api/reports",
        json={
            "what": "Mon film ne démarre pas",
            "expected": "Qu’il démarre",
            "when": time.time() - 60,
            "language": "fr",
        },
    )
    assert sent.status_code == 200
    assert browser.post("/api/reports", json={"what": "  "}).status_code == 400
    # The Journal and every Journal route stay closed to the Member.
    assert browser.get("/api/journal").status_code == 403
    assert (
        browser.post(f"/api/journal/reports/{sent.json()['id']}/done", json={}).status_code == 403
    )
    assert app.state.notifications.listing(lea)["notices"] == []

    login_cookie = browser.cookies.get("tl_session")
    assert login_cookie
    browser.cookies.clear()
    login(browser)
    entries = browser.get("/api/journal?kind=report").json()
    assert entries["counts"]["report"] == 1
    entry = entries["entries"][0]
    assert (entry["from"], entry["what"], entry["expected"], entry["state"]) == (
        "Léa",
        "Mon film ne démarre pas",
        "Qu’il démarre",
        "new",
    )
    done = browser.post(f"/api/journal/reports/{entry['report']}/done", json={})
    assert done.status_code == 200
    assert browser.post(f"/api/journal/reports/{entry['report']}/done", json={}).status_code == 404
    assert browser.get("/api/journal?kind=report").json()["entries"][0]["state"] == "done"
    notices = app.state.notifications.listing(lea)["notices"]
    assert len(notices) == 1 and notices[0]["event"] == "report-handled"
    assert notices[0]["title"] == "Votre signalement : Mon film ne démarre pas"
    assert notices[0]["state"] == "handled"
    # Handled twice never notifies twice.
    assert len(app.state.notifications.listing(lea)["notices"]) == 1


def test_a_member_only_creates_their_own_report_and_the_owner_cannot_send_one(server):
    app, browser = server
    login(browser)
    assert browser.post("/api/reports", json={"what": "x"}).status_code == 403
    first = app.state.accounts.create("Léa", "lea", {Permission.WISH})
    second = app.state.accounts.create("Max", "max", {Permission.WISH})
    for account in (first, second):
        browser.cookies.clear()
        browser.cookies.set("tl_session", app.state.accounts.open_session(account))
        # The account is the signed-in one: a body field naming another is ignored.
        assert (
            browser.post(
                "/api/reports", json={"what": "from " + account, "account": first}
            ).status_code
            == 200
        )
    rows = app.state.member_reports.listing()
    assert sorted((r["from"], r["what"]) for r in rows) == [
        ("Léa", f"from {first}"),
        ("Max", f"from {second}"),
    ]
    # A viewer on a shared screen is not an account holder.
    tables = {r[0] for r in app.state.accounts.db.execute("SELECT name FROM sqlite_master")}
    assert "member_reports" in tables


def test_members_off_means_no_report_routes(tmp_path):
    app = create_app(tmp_path, password="test-password-long", monitor_verifications=False)
    with TestClient(app) as browser:
        login(browser)
        assert browser.post("/api/reports", json={"what": "x"}).status_code == 404
        assert browser.get("/api/journal").status_code == 200
