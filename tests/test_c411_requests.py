"""c411 release requests (#187): reading, matching, ignoring, drafts, tracking and the one fill.

c411 and the browser companion are stubbed: nothing here reaches a real c411, tracker or client."""

import threading
import time

import httpx
import pytest
from fastapi.testclient import TestClient

from tests.test_web_jobs import login
from torrentlinker import c411_requests as cr
from torrentlinker.catalogue_sync import _native_row, _save_native_rows
from torrentlinker.companion_downloads import SessionFetchError
from torrentlinker.domain import ContentKind, ItemState, LibraryFolder
from torrentlinker.library import LibraryEntry
from torrentlinker.scan import scan_item
from torrentlinker.store import Store
from torrentlinker.web.app import create_app
from torrentlinker.web.uploads import UploadForm

HASH = "a" * 40
NOW = 1_800_000_000.0


def row(identifier, title, **extra):
    base = {
        "id": identifier,
        "title": title,
        "status": "open",
        "categoryName": "Films",
        "upvotes": 3,
        "totalStaked": 40,
        "createdAt": "2026-12-01T10:00:00Z",
        "criteria": {},
    }
    return {**base, **extra}


def work(tmdb=None, year=None, kind="movie"):
    if tmdb is None:
        return {"releaseYear": year}
    return {
        "tmdbId": tmdb,
        "releaseYear": year,
        "workProvider": "tmdb",
        "workUrl": f"https://www.themoviedb.org/{kind}/{tmdb}",
    }


class Session:
    """The browser companion, as ProfileWorkspace presents it: pages and proposals are scripted."""

    def __init__(self, pages=None, details=None, paired=True):
        self.pages = pages if pages is not None else {}
        self.details = details or {}
        self.paired = paired
        self.reads: list[str] = []
        self.fills: list[tuple[int, str]] = []
        self.fill_answer = {"outcome": "proposed", "deadline": time.time() + 3 * 86400 - 60}
        self.fail: Exception | None = None

    def community_account(self):
        return "42"

    def read_json(self, path):
        self.reads.append(path)
        if self.fail:
            raise self.fail
        if path.startswith("/api/requests/"):
            return self.details[int(path.rsplit("/", 1)[1])]
        status, page = path.split("status=")[1].split("&")[0], int(path.rsplit("page=", 1)[1])
        listed = self.pages.get(status, [[]])
        rows = listed[page - 1]
        return {
            "requests": rows,
            "pagination": {
                "page": page,
                "limit": 100,
                "total": sum(len(p) for p in listed),
                "totalPages": len(listed),
            },
        }

    def fill_request(self, request_id, infohash):
        self.fills.append((request_id, infohash))
        return self.fill_answer


class Indexer:
    def __init__(self, published=()):
        self.published = set(published)
        self.calls: list[str] = []

    def torrent_json(self, infohash):
        self.calls.append(infohash)
        if infohash not in self.published:
            request = httpx.Request("GET", "https://c411.org/api/torrents/" + infohash)
            raise httpx.HTTPStatusError(
                "404", request=request, response=httpx.Response(404, request=request)
            )
        return {"infoHash": infohash}


def source(name, tmdb="", title=None, year=None, kind="movie", files=()):
    facts = cr.release_facts(name, files)
    return cr.Source(
        path="/lib/" + name,
        name=name,
        size=10,
        category=1,
        title=title or name,
        year=year,
        tmdb=tmdb,
        tmdb_type=kind,
        facts=facts,
    )


# Matching -------------------------------------------------------------------------------------


def trimmed(**kwargs):
    found = cr.trim(row(**kwargs))
    assert found
    return found


def test_the_same_tmdb_id_and_every_criterion_met_is_a_strong_match():
    request = trimmed(
        identifier=1,
        title="Dune",
        **work(693134, 2024),
        criteria={"resolution": ["2160p"], "language": ["MULTI"], "source": ["WEB-DL"]},
    )
    item = source("Dune.Part.Two.2024.2160p.MULTI.WEB-DL.x265-LIB", tmdb="693134", title="Dune")
    strength, found, chips = cr.Matcher([item]).find(request)
    assert (strength, found) == ("strong", item)
    assert [(c["k"], c["ok"]) for c in chips] == [
        ("resolution", True),
        ("language", True),
        ("source", True),
    ]


def test_an_unmet_criterion_makes_the_same_work_a_partial_match_with_a_cross():
    request = trimmed(
        identifier=2,
        title="Furiosa",
        **work(786892, 2024),
        criteria={"resolution": ["1080p"], "language": ["VFF"], "source": ["BluRay"]},
    )
    item = source("Furiosa.2024.1080p.VOSTFR.BluRay.x264-LIB", tmdb="786892")
    strength, _, chips = cr.Matcher([item]).find(request)
    assert strength == "partial"
    assert {c["k"]: c["ok"] for c in chips} == {
        "resolution": True,
        "language": False,
        "source": True,
    }


def test_a_criterion_the_name_does_not_say_is_unknown_and_keeps_the_match_partial():
    request = trimmed(identifier=3, title="X", **work(5, 2020), criteria={"source": ["WEB-DL"]})
    item = source("X.2020.1080p.WEB.x264-LIB", tmdb="5")
    strength, _, chips = cr.Matcher([item]).find(request)
    assert strength == "partial"
    assert chips[0]["ok"] is None


def test_a_season_is_checked_against_the_season_the_item_holds():
    request = trimmed(
        identifier=4,
        title="Severance",
        **work(95396, 2025, "tv"),
        criteria={"season": ["2"]},
    )
    seasons = [
        source("Severance.S01.1080p.MULTI.WEB-DL-LIB", tmdb="95396", kind="tv"),
        source("Severance.S02.1080p.MULTI.WEB-DL-LIB", tmdb="95396", kind="tv"),
    ]
    strength, found, chips = cr.Matcher(seasons).find(request)
    assert (strength, found.name) == ("strong", seasons[1].name)
    assert chips == [{"k": "season", "label": "S02", "ok": True}]


def test_a_film_id_never_matches_a_series_with_the_same_number():
    request = trimmed(identifier=5, title="Alien", **work(1000, 1979, "movie"))
    series = source("Show.S01.1080p", tmdb="1000", kind="tv", title="Show", year=2020)
    assert cr.Matcher([series]).find(request) is None


def test_title_and_year_only_is_a_weak_match_to_check():
    request = trimmed(identifier=6, title="Le Fabuleux Destin d’Amélie Poulain", **work(None, 2001))
    item = source(
        "Amelie.2001.1080p.VFF.BluRay-LIB", title="Fabuleux destin d'Amélie Poulain", year=2001
    )
    strength, found, _ = cr.Matcher([item]).find(request)
    assert (strength, found) == ("weak", item)


def test_a_title_without_a_year_is_never_matched():
    request = trimmed(identifier=7, title="Germinal", **work(None, None))
    assert (
        cr.Matcher([source("Germinal.1993.1080p", title="Germinal", year=1993)]).find(request)
        is None
    )
    dated = trimmed(identifier=8, title="Germinal", **work(None, 1993))
    assert cr.Matcher([source("Germinal.1080p", title="Germinal", year=None)]).find(dated) is None


def test_a_title_and_year_do_not_match_when_the_tmdb_ids_differ():
    request = trimmed(identifier=9, title="Dune", **work(841, 1984))
    other = source("Dune.1984.1080p", tmdb="999999", title="Dune", year=1984)
    assert cr.Matcher([other]).find(request) is None


def test_a_request_without_a_work_and_year_matches_nothing_by_title_alone():
    request = trimmed(identifier=10, title="Dune")
    assert cr.Matcher([source("Dune.2021.1080p", title="Dune", year=2021)]).find(request) is None


def test_rows_it_cannot_read_stop_the_read_instead_of_being_guessed_at():
    assert cr.trim({"id": "x", "title": "T", "status": "open"}) is None
    assert cr.trim(row(1, "T", status="weird")) is None
    assert cr.trim(row(1, "T", posterUrl="https://evil.example/p.jpg"))["poster"] == ""


def test_a_release_the_catalogue_already_has_covers_the_request():
    request = trimmed(
        identifier=11,
        title="Anatomie",
        **work(915935, 2023),
        criteria={"resolution": ["1080p"], "language": ["MULTI"]},
    )
    assert cr.covered(request, [("movie", "Anatomie.d.une.chute.2023.1080p.MULTI.BluRay.x264-X")])
    assert not cr.covered(request, [("movie", "Anatomie.d.une.chute.2023.720p.MULTI.BluRay-X")])
    assert not cr.covered(request, [("tv", "Anatomie.2023.1080p.MULTI")])
    assert cr.covered(trimmed(identifier=12, title="B", **work(7, 2020)), [("movie", "B.2020")])


# Reading --------------------------------------------------------------------------------------


def test_every_page_of_open_and_pending_requests_is_read_through_fixed_routes():
    session = Session(
        {
            "open": [[row(1, "A")], [row(2, "B")]],
            "pending": [[row(3, "C", status="pending")]],
        }
    )
    snapshot = cr.read_all(session, clock=lambda: NOW)
    assert [r["id"] for r in snapshot["rows"]] == [1, 2, 3]
    assert snapshot["open_total"] == 2 and snapshot["read_at"] == NOW
    assert session.reads == [
        "/api/requests?status=open&sort=newest&limit=100&page=1",
        "/api/requests?status=open&sort=newest&limit=100&page=2",
        "/api/requests?status=pending&sort=newest&limit=100&page=1",
    ]


def test_a_failed_page_keeps_the_earlier_reading_and_stores_nothing(tmp_path):
    store = Store(tmp_path / "s.db")
    session = Session({"open": [[row(1, "A")]]})
    requests = cr.Requests(store, session, lambda: Indexer(), clock=lambda: NOW)
    requests.read("42")
    session.fail = SessionFetchError("c411 requested a wait.", 429, 60)
    with pytest.raises(ValueError, match="wait"):
        requests.read("42")
    assert [r["id"] for r in store.c411_requests("42")["rows"]] == [1]


def test_a_changed_c411_format_stops_the_read():
    class Odd(Session):
        def read_json(self, path):
            return {"requests": [{"id": "nope"}], "pagination": {}}

    with pytest.raises(SessionFetchError, match="format"):
        cr.read_all(Odd())


# The tab, end to end --------------------------------------------------------------------------


def library(tmp_path, names):
    root = tmp_path / "media"
    root.mkdir(exist_ok=True)
    entries = []
    for name in names:
        path = root / name
        path.write_text("x" * 100)
        entries.append(
            LibraryEntry(
                LibraryFolder(root, 1, ContentKind.MOVIE), scan_item(path), ItemState.ORPHAN
            )
        )
    return root, entries


@pytest.fixture
def web(tmp_path):
    root, entries = library(
        tmp_path,
        [
            "Dune.Part.Two.2024.2160p.MULTI.WEB-DL.x265-LIB {tmdb-693134}.mkv",
            "Furiosa.2024.1080p.VOSTFR.BluRay.x264-LIB {tmdb-786892}.mkv",
            "Le.Fabuleux.Destin.d.Amelie.Poulain.2001.1080p.VFF.BluRay.x264-LIB.mkv",
        ],
    )
    app = create_app(tmp_path / "config", password="test-password-long", roots=(root,))
    pages = {
        "open": [
            [
                row(
                    4821,
                    "Dune : Deuxième partie",
                    **work(693134, 2024),
                    totalStaked=150,
                    criteria={"resolution": ["2160p"], "language": ["MULTI"], "source": ["WEB-DL"]},
                ),
                row(
                    4790,
                    "Furiosa",
                    **work(786892, 2024),
                    totalStaked=250,
                    criteria={"language": ["VFF"], "resolution": ["1080p"]},
                ),
                row(4811, "Le Fabuleux Destin d’Amélie Poulain", **work(None, 2001), totalStaked=0),
                row(4755, "Oppenheimer", **work(872585, 2023), totalStaked=100),
                row(
                    4798,
                    "Anatomie d’une chute",
                    **work(915935, 2023),
                    criteria={"resolution": ["1080p"]},
                ),
            ]
        ],
        "pending": [[row(4780, "Mickey 17", **work(696506, 2025), status="pending")]],
    }
    with TestClient(app) as browser:
        login(browser)
        uploads = app.state.agent_service.for_client("").uploads
        uploads.library.entries.extend(entries)
        uploads.setup.settings.library_folders.append(LibraryFolder(root, 1, ContentKind.MOVIE))
        uploads.session = Session(pages)
        uploads.setup.indexer = lambda: Indexer({HASH})  # type: ignore[method-assign]
        yield browser, uploads, root


def call(browser, action, **body):
    return browser.post("/api/upload/workspace/" + action, json=body)


def test_the_tab_lists_what_the_library_can_fill_with_its_reasons(web):
    browser, uploads, _ = web
    first = call(browser, "c411-requests").json()
    assert first == {"companion": True, "read_at": 0, "open_total": 0, "requests": []}
    state = call(browser, "c411-requests", refresh=True).json()
    assert state["open_total"] == 5
    rows = {r["id"]: r for r in state["requests"]}
    assert rows[4821]["match"]["strength"] == "strong"
    assert rows[4821]["bounty"] == 150
    assert rows[4790]["match"]["strength"] == "partial"
    assert {c["label"]: c["ok"] for c in rows[4790]["criteria"]} == {"VFF": False, "1080p": True}
    assert rows[4811]["match"]["strength"] == "weak"
    assert rows[4755]["match"] is None and rows[4755]["criteria"] == []
    assert rows[4780]["status"] == "pending"
    # What the last reading holds is shown again without reading c411.
    assert (
        uploads.session.reads.count("/api/requests?status=open&sort=newest&limit=100&page=1") == 1
    )
    again = call(browser, "c411-requests")
    assert again.is_success, again.text
    again = again.json()
    assert {r["id"] for r in again["requests"]} == set(rows)
    assert len(uploads.session.reads) == 2


def test_the_catalogue_marks_a_request_it_already_answers(web):
    browser, uploads, _ = web
    item = {
        "infoHash": "b" * 40,
        "name": "Anatomie.d.une.chute.2023.1080p.MULTI.BluRay-X",
        "size": 5,
        "seeders": 3,
        "category": {"id": 1},
        "media": {"tmdbId": 915935, "tmdbType": "movie"},
    }
    _save_native_rows(uploads.setup.store, [_native_row(item, NOW)], [item])
    state = call(browser, "c411-requests", refresh=True).json()
    covered = {r["id"]: r["onC411"] for r in state["requests"]}
    assert covered[4798] is True and covered[4821] is False


def test_an_ignored_request_stays_ignored_until_restored(web):
    browser, _, _ = web
    call(browser, "c411-requests", refresh=True)
    assert call(browser, "c411-ignore", id=4821).json() == {"ok": True}
    after = {r["id"]: r for r in call(browser, "c411-requests").json()["requests"]}
    assert after[4821]["ignored"] is True and after[4790]["ignored"] is False
    call(browser, "c411-ignore", undo=True)
    assert not any(r["ignored"] for r in call(browser, "c411-requests").json()["requests"])
    assert call(browser, "c411-ignore", id="4821; drop").status_code == 400


def test_without_the_companion_the_tab_asks_to_connect_it(web):
    browser, uploads, _ = web
    uploads.session.paired = False
    assert call(browser, "c411-requests", refresh=True).json() == {"companion": False}
    assert uploads.session.reads == []


def test_the_companion_missing_when_reading_is_reported_not_swallowed(web):
    browser, uploads, _ = web
    uploads.session.fail = SessionFetchError(cr.NO_SESSION)
    answer = call(browser, "c411-requests", refresh=True)
    assert answer.status_code == 400 and "Sign in to c411" in answer.json()["detail"]


def test_prepare_creates_the_ordinary_local_draft_with_the_request_stored_on_it(web):
    browser, uploads, root = web
    call(browser, "c411-requests", refresh=True)
    path = str(next(root.glob("Dune*")))
    saved = call(
        browser,
        "save",
        path=path,
        form={
            "category": 1,
            # What the page sends is only a hint: c411's last reading decides.
            "c411_request": {
                "id": 4821,
                "title": "Forged",
                "bounty": 99999,
                "url": "https://x.example/",
            },
        },
    )
    assert saved.is_success, saved.text
    link = saved.json()["form"]["c411_request"]
    assert link == {
        "id": 4821,
        "title": "Dune : Deuxième partie",
        "bounty": 150,
        "url": "https://c411.org/requests/4821",
    }
    assert saved.json()["status"] == "queued"
    # An edit keeps the link, and the answered request leaves the list.
    again = call(
        browser,
        "save",
        path=path,
        id=saved.json()["id"],
        revision=1,
        form={"category": 1, "title": "Dune.2024"},
    )
    assert again.is_success, again.text
    again = again.json()
    assert again["form"]["c411_request"]["id"] == 4821
    assert 4821 not in {r["id"] for r in call(browser, "c411-requests").json()["requests"]}


def test_a_request_c411_did_not_list_cannot_be_attached(web):
    browser, _, root = web
    call(browser, "c411-requests", refresh=True)
    refused = call(
        browser,
        "save",
        path=str(next(root.glob("Dune*"))),
        form={"category": 1, "c411_request": {"id": 99999}},
    )
    assert refused.status_code == 400 and "last reading" in refused.json()["detail"]


def sent_draft(uploads, root, infohash=HASH, request_id=4821, proposal=None):
    """A Local Draft that answers request 4821 and was already sent to c411 as a draft."""
    store = uploads.setup.store
    path = str(next(root.glob("Dune*")))
    form = UploadForm(category=1, c411_request={"id": request_id, "title": "Dune", "bounty": 150})
    saved = store.save_local_draft(
        {"path": path, "form": form.model_dump(), "files": [], "history": [], "review": {}}
    )
    store.claim_local_draft(saved["id"], saved["revision"])
    result = {"hash": infohash, "title": "Dune", "draft_id": 7}
    if proposal:
        result["proposal"] = proposal
    store.local_draft_outcome(saved["id"], "sent", result)
    return store.local_draft(saved["id"])


def test_suivi_waits_for_publication_before_offering_the_proposal(web):
    browser, uploads, root = web
    indexer = Indexer()
    uploads.setup.indexer = lambda: indexer  # type: ignore[method-assign]
    draft = sent_draft(uploads, root)
    shown = call(browser, "state").json()["drafts"][0]
    assert shown["result"]["proposal"] == {"state": "draft"}
    assert call(browser, "c411-track").json() == {"changed": 0, "problem": ""}
    assert indexer.calls == [HASH]
    assert uploads.setup.store.local_draft(draft["id"])["result"].get("proposal") is None
    # The Owner publishes on c411; the next look finds the torrent by its hash.
    indexer.published.add(HASH)
    assert call(browser, "c411-track").json()["changed"] == 1
    assert call(browser, "state").json()["drafts"][0]["result"]["proposal"]["state"] == "published"


def test_proposing_before_publication_is_refused_and_sends_nothing(web):
    browser, uploads, root = web
    draft = sent_draft(uploads, root)
    refused = call(
        browser, "c411-propose", id=draft["id"], revision=draft["revision"], confirmed=True
    )
    assert refused.status_code == 400
    assert uploads.session.fills == []
    # Published according to the draft but c411 no longer lists it: checked again, refused again.
    published = sent_draft(uploads, root, "c" * 40, proposal={"state": "published"})
    refused = call(
        browser, "c411-propose", id=published["id"], revision=published["revision"], confirmed=True
    )
    assert refused.status_code == 400 and "not published" in refused.json()["detail"]
    assert uploads.session.fills == []


def test_a_fill_is_sent_only_after_the_owner_confirmed_and_only_once(web):
    browser, uploads, root = web
    draft = sent_draft(uploads, root, proposal={"state": "published"})
    unconfirmed = call(browser, "c411-propose", id=draft["id"], revision=draft["revision"])
    assert unconfirmed.status_code == 400
    assert (
        call(
            browser, "c411-propose", id=draft["id"], revision=draft["revision"], confirmed=False
        ).status_code
        == 400
    )
    assert uploads.session.fills == []
    sent = call(browser, "c411-propose", id=draft["id"], revision=draft["revision"], confirmed=True)
    assert sent.json() == {"ok": True, "days": 3}  # c411's own deadline, three days out
    assert uploads.session.fills == [(4821, HASH)]
    # A second click, or a replay, finds the proposal already made and sends nothing.
    again = call(
        browser, "c411-propose", id=draft["id"], revision=draft["revision"], confirmed=True
    )
    assert again.status_code == 400
    assert uploads.session.fills == [(4821, HASH)]
    proposal = call(browser, "state").json()["drafts"][0]["result"]["proposal"]
    assert proposal["state"] == "waiting" and proposal["days"] == 3


def test_a_refused_fill_is_shown_with_c411s_reason_and_not_retried(web):
    browser, uploads, root = web
    draft = sent_draft(uploads, root, proposal={"state": "published"})
    uploads.session.fill_answer = {
        "outcome": "refused",
        "reason": "closed",
        "message": "Already filled",
    }
    refused = call(
        browser, "c411-propose", id=draft["id"], revision=draft["revision"], confirmed=True
    )
    assert refused.status_code == 400
    assert (
        "no longer open" in refused.json()["detail"]
        and "Already filled" in refused.json()["detail"]
    )
    assert uploads.session.fills == [(4821, HASH)]
    proposal = call(browser, "state").json()["drafts"][0]["result"]["proposal"]
    assert proposal["state"] == "published" and "Already filled" in proposal["error"]


def test_a_fill_with_no_answer_is_uncertain_and_never_sent_again(web):
    browser, uploads, root = web
    draft = sent_draft(uploads, root, proposal={"state": "published"})
    uploads.session.fill_answer = {"outcome": "uncertain", "reason": "network"}
    refused = call(
        browser, "c411-propose", id=draft["id"], revision=draft["revision"], confirmed=True
    )
    assert refused.status_code == 400 and "Nothing was sent again" in refused.json()["detail"]
    assert call(browser, "state").json()["drafts"][0]["result"]["proposal"]["state"] == "uncertain"
    again = call(
        browser, "c411-propose", id=draft["id"], revision=draft["revision"], confirmed=True
    )
    assert again.status_code == 400
    assert uploads.session.fills == [(4821, HASH)]


def test_a_missing_companion_when_proposing_sends_nothing_and_keeps_the_proposal_possible(web):
    browser, uploads, root = web
    draft = sent_draft(uploads, root, proposal={"state": "published"})

    def missing(request_id, infohash):
        raise SessionFetchError(cr.NO_SESSION)

    uploads.session.fill_request = missing
    refused = call(
        browser, "c411-propose", id=draft["id"], revision=draft["revision"], confirmed=True
    )
    assert refused.status_code == 400 and "Sign in to c411" in refused.json()["detail"]
    assert call(browser, "state").json()["drafts"][0]["result"]["proposal"]["state"] == "published"


def test_following_a_proposal_reads_the_authors_answer_from_c411(web):
    browser, uploads, root = web
    sent_draft(uploads, root, proposal={"state": "waiting", "deadline": time.time() + 2 * 86400})

    def read(state, **proposal):
        uploads.session.details[4821] = {
            "request": {
                "id": 4821,
                "status": state,
                "totalStaked": 150,
                "filledByTorrentHash": HASH,
            },
            "proposal": {"torrentHash": HASH, **proposal} if proposal else None,
        }

    read("pending", status="pending", validationDeadline="2030-01-01T00:00:00Z")
    call(browser, "c411-track")
    assert call(browser, "state").json()["drafts"][0]["result"]["proposal"]["state"] == "waiting"
    read("open", status="rejected", rejectReason="Wrong audio language.")
    call(browser, "c411-track")
    refused = call(browser, "state").json()["drafts"][0]["result"]["proposal"]
    assert refused == {"state": "refused", "reason": "Wrong audio language."}
    # A refused proposal is final here: nothing offers a second one on its own.
    assert call(browser, "c411-track").json()["changed"] == 0
    accepted = sent_draft(uploads, root, "d" * 40, proposal={"state": "waiting", "deadline": NOW})
    uploads.session.details[4821] = {
        "request": {
            "id": 4821,
            "status": "filled",
            "totalStaked": 150,
            "filledByTorrentHash": "d" * 40,
        },
        "proposal": {"torrentHash": "d" * 40, "status": "accepted"},
    }
    call(browser, "c411-track")
    assert uploads.setup.store.local_draft(accepted["id"])["result"]["proposal"] == {
        "state": "accepted",
        "reward": 150,
    }


def test_tracking_stops_at_the_first_c411_problem_and_says_so(web):
    browser, uploads, root = web
    sent_draft(uploads, root, proposal={"state": "published"})
    uploads.session.fail = SessionFetchError("c411 requested a wait. Retry after 60 seconds.")
    answer = call(browser, "c411-track").json()
    assert answer["changed"] == 0 and "wait" in answer["problem"]


def test_agents_cannot_see_or_set_the_request_link():
    assert "c411_request" not in UploadForm.model_json_schema()["properties"]
    assert UploadForm.model_validate({"c411_request": {"id": 5}}).c411_request.id == 5


def test_reading_runs_at_most_once_at_a_time(tmp_path):
    store = Store(tmp_path / "s.db")
    gate = threading.Event()

    class Slow(Session):
        def read_json(self, path):
            gate.wait(2)
            return super().read_json(path)

    requests = cr.Requests(store, Slow({"open": [[row(1, "A")]]}), lambda: Indexer())
    first = threading.Thread(target=requests.read, args=("42",))
    first.start()
    time.sleep(0.1)
    with pytest.raises(ValueError, match="already"):
        requests.read("42")
    gate.set()
    first.join()
