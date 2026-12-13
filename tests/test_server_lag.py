"""A short request must not wait for a long one (the owner's lag on a large library)."""

import threading
import time
from contextlib import contextmanager

import pytest
from fastapi.testclient import TestClient

from tests.test_members_signin import member, sign_in
from tests.test_web_jobs import login
from torrentlinker.accounts import Permission
from torrentlinker.config import Settings
from torrentlinker.domain import ContentKind, LibraryFolder
from torrentlinker.fair_lock import FairRLock
from torrentlinker.media import MediaLibrary
from torrentlinker.web.app import create_app

FILMS = 40


def test_a_fair_lock_passes_to_its_waiters_in_arrival_order():
    lock, order = FairRLock(), []
    lock.acquire()
    started = []

    def wait(name):
        started.append(name)
        with lock:
            order.append(name)

    threads = []
    for name in "abc":
        thread = threading.Thread(target=wait, args=(name,))
        thread.start()
        threads.append(thread)
        while name not in started or len(lock._waiting) < len(threads):
            time.sleep(0.001)
    lock.release()
    for thread in threads:
        thread.join(5)
    assert order == ["a", "b", "c"]


def test_a_fair_lock_is_reentrant_refuses_a_foreign_release_and_times_out():
    lock = FairRLock()
    with lock, lock:
        assert lock.owned()
        assert not _try_from_another_thread(lock)
    assert not lock.owned()
    assert _try_from_another_thread(lock)
    with pytest.raises(RuntimeError):
        lock.release()
    lock.acquire()
    outcome = []
    thread = threading.Thread(target=lambda: outcome.append(lock.acquire(timeout=0.05)))
    thread.start()
    thread.join(5)
    assert outcome == [False]
    lock.release()
    assert _try_from_another_thread(lock)  # a timed-out waiter left no ticket behind


def _try_from_another_thread(lock) -> bool:
    outcome = []

    def attempt():
        taken = lock.acquire(blocking=False)
        outcome.append(taken)
        if taken:
            lock.release()

    thread = threading.Thread(target=attempt)
    thread.start()
    thread.join(5)
    return outcome[0]


@pytest.fixture
def library(tmp_path):
    folder = tmp_path / "films"
    folder.mkdir()
    for number in range(FILMS):
        (folder / f"Film {number:02d} 2015 1080p.mkv").write_bytes(b"\0" * 64)
    config = tmp_path / "config"
    config.mkdir()
    settings = Settings()
    settings.library_folders = [LibraryFolder(folder, None, ContentKind.MOVIE)]
    settings.save(config / "settings.json")
    app = create_app(
        config,
        members_enabled=True,
        password="test-password-long",
        roots=(folder,),
        monitor_verifications=False,
    )
    media = app.state.agent_service.media
    media.scan("default", threading.Event(), lambda _p: None)
    ids = [r["id"] for r in media.listing("default", kind="video")["rows"]]
    assert len(ids) == FILMS
    with TestClient(app) as browser:
        browser.headers["X-TorrentLinker"] = "1"
        yield app, browser, media, ids


@contextmanager
def statements(media: MediaLibrary):
    """Every statement the library reads with, on whichever thread."""
    seen: list[str] = []
    original = MediaLibrary.reading.__wrapped__  # type: ignore[attr-defined]

    @contextmanager
    def traced(self):
        with contextmanager(original)(self) as db:
            db.set_trace_callback(seen.append)
            yield db

    MediaLibrary.reading = traced  # type: ignore[method-assign]
    try:
        yield seen
    finally:
        MediaLibrary.reading = contextmanager(original)  # type: ignore[method-assign]


def report(ids, current):
    return {"current_id": current, "queue": ids, "index": ids.index(current), "position": 5}


def test_a_members_player_report_reads_the_library_in_a_few_queries(library):
    app, browser, media, ids = library
    member(app, "lea", Permission.FILMS)
    sign_in(browser, "lea")
    session = browser.post("/api/media/sessions", json={}).json()
    body = {"token": session["token"], "report": report(ids, ids[7])}
    with statements(media) as seen:
        assert browser.post(f"/api/media/sessions/{session['id']}", json=body).status_code == 200
    reads = [s for s in seen if "media_items" in s or "media_ratings" in s]
    # Not one per queued film: the cost of a report must not grow with the queue.
    assert len(reads) <= 8, reads


def test_a_hidden_film_in_a_report_is_still_refused_and_an_unknown_one_too(library):
    app, browser, media, ids = library
    lea = member(app, "lea", Permission.FILMS)
    sign_in(browser, "lea")
    session = browser.post("/api/media/sessions", json={}).json()
    url = f"/api/media/sessions/{session['id']}"
    ghost = [*ids[:3], "no-such-film"]
    assert browser.post(url, json={"token": session["token"], "report": report(ghost, ids[0])})
    response = browser.post(url, json={"token": session["token"], "report": report(ghost, ids[0])})
    assert response.status_code == 404
    app.state.accounts.set_media_limits(lea, "12", None)  # nothing is rated: all hidden
    response = browser.post(
        url, json={"token": session["token"], "report": report(ids[:3], ids[0])}
    )
    assert response.status_code == 404


def test_the_players_session_lookup_does_not_wait_for_a_long_hold_of_the_library(library):
    app, browser, media, ids = library
    login(browser)
    session = browser.post("/api/media/sessions", json={}).json()
    held, release = threading.Event(), threading.Event()

    def hold():
        with media.lock:
            held.set()
            release.wait(10)

    thread = threading.Thread(target=hold)
    thread.start()
    held.wait(5)
    try:
        started = time.monotonic()
        assert media.session_record(session["id"], session["token"])["id"] == session["id"]
        assert media.records("default", ids)  # a whole queue, in one read
        assert media.holders(ids)
        assert time.monotonic() - started < 1
    finally:
        release.set()
        thread.join(5)
