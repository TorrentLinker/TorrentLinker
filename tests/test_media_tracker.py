"""Media's tracker rows: c411's latest films, and better versions of library films."""

import contextlib
import json
import threading
from types import SimpleNamespace

import pytest

from torrentlinker.indexer import Candidate, RateLimited
from torrentlinker.store import CatalogueRow
from torrentlinker.torrent_search import ListingRow

GB = 1024**3


class FakeIndexer:
    is_c411 = True

    def background(self, stop=None):
        return contextlib.nullcontext()

    def unredact(self, value):
        return value


class FakeStore:
    """The Catalogue: every release's name and size, no runtime."""

    def __init__(self, rows=()):
        self.rows = [
            CatalogueRow(f"{n:040x}", name, size, 30, 2030, "", "", 0.0, "indexer", 1)
            for n, (name, size) in enumerate(rows)
        ]

    def queued_downloads(self):
        return []

    def catalogue_titled(self, words, limit=200):
        return [r for r in self.rows if all(w in r.title.lower() for w in words)][:limit]


def latest_page(*films, page=1, more=False):
    """A c411 listing page: each film's releases, with the facts ReleaseScore needs."""
    rows, details = [], {}
    for n, (title, year, releases) in enumerate(films):
        for m, (name, size) in enumerate(releases):
            h = f"{page:02d}{n:02d}{m:02d}".ljust(40, "a")
            rows.append(
                Candidate(name, size, "", 50 - m, h, "", (2030,), published_at=1.7e9 + n * 3600)
            )
            details[h] = ListingRow(
                title=title,
                year=year,
                kind="movie",
                runtime=120,
                genres=("Drame",),
                overview="Un film.",
                poster_url="https://image.tmdb.org/t/p/w500/poster.jpg",
            )
    return SimpleNamespace(rows=rows, details=details, has_more=more)


@pytest.fixture
def library(tmp_path):
    from torrentlinker.config import Settings
    from torrentlinker.domain import LibraryFolder
    from torrentlinker.web.app import create_app

    root = tmp_path / "videos"
    root.mkdir()
    (root / "The Revenant 2015 VOSTFR 720 WEB.mkv").write_bytes(b"\0" * 64)
    config = tmp_path / "config"
    config.mkdir()
    settings = Settings()
    settings.library_folders = [LibraryFolder(root)]
    settings.save(config / "settings.json")
    app = create_app(
        config, password="test-password-long", roots=(root,), monitor_verifications=False
    )
    media = app.state.assistant.agent.media
    media.scan("default", threading.Event(), lambda _p: None)
    with media.lock, media.db:
        # The scan read no real video: give the film the duration a real file reports.
        row = media.db.execute("SELECT id, body FROM media_items").fetchone()
        body = json.loads(row["body"]) | {"duration": 156 * 60}
        media.db.execute(
            "UPDATE media_items SET body=?, size=? WHERE id=?",
            (json.dumps(body), int(1.2 * GB), row["id"]),
        )
        # The scan's own refresh found nothing to ask; let the tests refresh now.
        media.db.execute("DELETE FROM media_options WHERE key LIKE 'tracker%'")
    return media


def setup_with(store=None, threshold=0, folder=None, profile="HDLight 1080p", key="key"):
    from torrentlinker.config import Settings

    settings = Settings()
    settings.release_score = {"threshold": threshold, "active": profile}
    return SimpleNamespace(
        settings=settings,
        store=store or FakeStore(),
        indexer=FakeIndexer,
        secrets=SimpleNamespace(get=lambda name: key),
        download_folder=lambda category: folder,
        verified_download_folder=lambda category: folder,
    )


OPPENHEIMER = (
    "Oppenheimer",
    2023,
    [
        ("Oppenheimer.2023.MULTi.2160p.BluRay.x265-TEAM", 40 * GB),
        ("Oppenheimer.2023.MULTi.1080p.WEB.x264-TEAM", 4 * GB),
    ],
)
REVENANT_RELEASES = [
    ("The.Revenant.2015.MULTi.1080p.WEB.x264-TEAM", 4 * GB),
    ("The.Revenant.2015.MULTi.2160p.BluRay.x265-TEAM", 40 * GB),
]


def test_latest_films_fill_once_then_cost_a_page_and_upgrades_cost_none(library, monkeypatch):
    pages = []

    def search(indexer, params, page=1):
        pages.append((params, page))
        latest = [OPPENHEIMER, ("The Revenant", 2015, [REVENANT_RELEASES[0]])]
        return latest_page(*latest, page=page, more=True)

    monkeypatch.setattr("torrentlinker.torrent_search.native_search", search)
    setup = setup_with(FakeStore(REVENANT_RELEASES))
    assert library.tracker_refresh("default", setup, threading.Event()) == "complete"
    # The first fill reads twenty pages of the latest films; library films cost nothing.
    assert [page for _, page in pages] == list(range(1, 21))
    assert pages[0][0]["sortBy"] == "createdAt" and pages[0][0]["category"] == "1"
    rows = library.tracker_rows("default", setup)
    # A film the library holds is never "available"; it can only be a better version.
    assert [item["title"] for item in rows["tracker"]["rows"]] == ["Oppenheimer"]
    assert rows["tracker"]["rows"][0]["tracker"]["published_at"]
    upgrade = rows["upgrades"]["rows"][0]
    assert upgrade["title"] == "The Revenant"
    assert upgrade["tracker"]["score"] >= upgrade["tracker"]["own_score"] + 5
    # A refresh within ten minutes asks nothing.
    assert library.tracker_refresh("default", setup, threading.Event()) == "waiting"
    assert len(pages) == 20
    # Later, the first page already holds known releases: one request is enough.
    monkeypatch.setattr("torrentlinker.media_tracker.RUN_INTERVAL", 0)
    assert library.tracker_refresh("default", setup, threading.Event()) == "complete"
    assert len(pages) == 21


def test_pages_read_before_c411_asks_to_wait_are_kept(library, monkeypatch):
    def search(indexer, params, page=1):
        if page == 3:
            raise RateLimited(60)
        return latest_page((f"Film {page}", 2020, [OPPENHEIMER[2][1]]), page=page, more=True)

    monkeypatch.setattr("torrentlinker.torrent_search.native_search", search)
    assert library.tracker_refresh("default", setup_with(), threading.Event()) == "limit"
    rows = library.tracker_rows("default", setup_with())
    assert sorted(item["title"] for item in rows["tracker"]["rows"]) == ["Film 1", "Film 2"]


def test_changing_the_profile_or_threshold_changes_the_suggestions_at_once(library, monkeypatch):
    monkeypatch.setattr(
        "torrentlinker.torrent_search.native_search",
        lambda indexer, params, page=1: latest_page(OPPENHEIMER),
    )
    library.tracker_refresh("default", setup_with(), threading.Event())

    def best(**options):
        rows = library.tracker_rows("default", setup_with(**options))
        return rows["tracker"]["rows"][0]["tracker"]["name"] if rows["tracker"]["rows"] else None

    assert best(profile="HDLight 1080p") == "Oppenheimer.2023.MULTi.1080p.WEB.x264-TEAM"
    assert best(profile="Qualité maximale") == "Oppenheimer.2023.MULTi.2160p.BluRay.x265-TEAM"
    assert best(threshold=100) is None
    # Answers exist but none reaches the threshold: the row says so.
    assert library.tracker_rows("default", setup_with(threshold=100))["tracker"]["state"] == "empty"


def test_better_versions_are_found_when_c411_asks_to_wait(library, monkeypatch):
    def limited(indexer, params, page=1):
        raise RateLimited(60)

    monkeypatch.setattr("torrentlinker.torrent_search.native_search", limited)
    setup = setup_with(FakeStore(REVENANT_RELEASES))
    assert library.tracker_refresh("default", setup, threading.Event()) == "limit"
    rows = library.tracker_rows("default", setup)
    # The latest releases are still to come; the row says c411 asked to wait.
    assert rows["tracker"]["state"] == "unavailable" and not rows["tracker"]["rows"]
    assert rows["tracker"]["reason"] == "limit"
    assert rows["upgrades"]["rows"][0]["title"] == "The Revenant"


def test_a_row_without_a_key_or_an_answer_says_why_instead_of_loading(library, monkeypatch):
    rows = library.tracker_rows("default", setup_with(key=""))
    assert [rows[k]["state"] for k in ("tracker", "upgrades")] == ["unavailable"] * 2
    assert rows["tracker"]["reason"] == rows["upgrades"]["reason"] == "key"
    # With a key and no refresh yet, the row really is loading.
    assert library.tracker_rows("default", setup_with())["tracker"]["state"] == "loading"

    def down(indexer, params, page=1):
        raise OSError("unreachable")

    monkeypatch.setattr("torrentlinker.torrent_search.native_search", down)
    assert library.tracker_refresh("default", setup_with(), threading.Event()) == "unreachable"
    row = library.tracker_rows("default", setup_with())["tracker"]
    assert row["state"] == "unavailable" and row["reason"] == "unreachable"


def test_queueing_a_tracker_film_needs_its_download_folder(library, monkeypatch, tmp_path):
    monkeypatch.setattr(
        "torrentlinker.torrent_search.native_search",
        lambda indexer, params, page=1: latest_page(OPPENHEIMER),
    )
    library.tracker_refresh("default", setup_with(), threading.Event())
    item = library.tracker_rows("default", setup_with())["tracker"]["rows"][0]
    infohash = item["tracker"]["hash"]
    with pytest.raises(ValueError, match="Download Folder"):
        library.tracker_enqueue("default", setup_with(), infohash)
    queued = []
    monkeypatch.setattr(
        "torrentlinker.download_queue.enqueue",
        lambda store, indexer, candidate, folder, *, origin: (
            queued.append((candidate, folder, origin)) or True
        ),
    )
    result = library.tracker_enqueue("default", setup_with(folder=tmp_path), infohash)
    assert result["queued"] and queued[0][0].infohash == infohash and queued[0][1] == tmp_path
    assert queued[0][0].title == item["tracker"]["name"]
    assert queued[0][2] is None
    with pytest.raises(ValueError, match="no longer suggested"):
        library.tracker_enqueue("default", setup_with(folder=tmp_path), "0" * 40)


@pytest.mark.parametrize("endpoint", ["primary", "other host", "other port", "missing"])
def test_a_local_primary_indexer_supplies_its_own_catalogue_download(library, tmp_path, endpoint):
    import httpx

    from tests.test_send import release
    from torrentlinker.download_queue import entries
    from torrentlinker.indexer import API_KEY_PLACEHOLDER, Indexer
    from torrentlinker.torrent_meta import read_torrent

    data = release(tmp_path)
    infohash = read_torrent(data).infohash
    origin = "http://primary.example:9117"
    url = f"{origin}/dl/{infohash}?apikey={API_KEY_PLACEHOLDER}"
    urls = {
        "primary": url,
        "other host": url.replace("primary.example", "other.example"),
        "other port": url.replace("9117", "9118"),
        "missing": "",
    }
    store = library.setup("default").store
    store.save_catalogue(
        [CatalogueRow(infohash, REVENANT_RELEASES[0][0], 4 * GB, 5, 2030, urls[endpoint], "", 1)]
    )
    requested = []

    def serve(request):
        requested.append(request.url)
        return httpx.Response(200, content=data)

    with httpx.Client(transport=httpx.MockTransport(serve)) as http:
        indexer = Indexer(origin + "/api", "fixture-key", http=http, cache=store)
        setup = setup_with(store=store, folder=tmp_path)
        setup.indexer = lambda: indexer
        film_key, film = next(iter(library._library_films("default").items()))
        upgrade = library._upgrade(setup, film)
        library._tracker_save("default", "tracker-upgrade", film_key, upgrade)
        if endpoint != "primary":
            with pytest.raises(ValueError, match="Indexer"):
                library.tracker_enqueue("default", setup, infohash)
            assert not requested and not entries(store)
            return
        assert library.tracker_enqueue("default", setup, infohash)["queued"]
        assert [str(u) for u in requested] == [indexer.unredact(url)]
        [queued] = entries(store)
        assert queued.candidate.download_url == url
        assert queued.candidate.details_url == ""


def test_desktop_media_service_downloads_a_tracker_release_by_its_hash():
    from torrentlinker.media_browser import MediaBrowserService

    calls = []
    media = SimpleNamespace(
        setup=lambda client: "setup",
        tracker_download=lambda client, setup, h: calls.append((client, setup, h)) or {"ok": 1},
    )
    agent = SimpleNamespace(
        media=media, setup=SimpleNamespace(settings=SimpleNamespace(default_client_id="default"))
    )
    service = MediaBrowserService(agent)
    assert service.request(f"media/tracker/{'A' * 40}/download", {}, "POST") == {"ok": 1}
    assert calls == [("default", "setup", "a" * 40)]
    with pytest.raises(ValueError, match="Unknown tracker release"):
        service.request("media/tracker/../download", {}, "POST")


def test_a_cancelled_refresh_is_retried_at_the_next_scan(library, monkeypatch):
    monkeypatch.setattr(
        "torrentlinker.torrent_search.native_search",
        lambda indexer, params, page=1: latest_page(OPPENHEIMER),
    )
    setup = setup_with(FakeStore(REVENANT_RELEASES))
    stopped = threading.Event()
    stopped.set()
    assert library.tracker_refresh("default", setup, stopped) == "cancelled"
    # Nothing finished, so nothing to wait for: the next scan refreshes.
    assert library.tracker_refresh("default", setup, threading.Event()) == "complete"
    assert set(library.tracker_rows("default", setup)) == {"tracker", "upgrades"}


def test_new_suggestions_make_a_quiet_scan_redraw_the_rows(library, monkeypatch):
    monkeypatch.setattr(
        "torrentlinker.torrent_search.native_search",
        lambda indexer, params, page=1: latest_page(OPPENHEIMER),
    )
    real = library.setup("default")

    class Setup:
        """The library's own setup, answering through the fake c411."""

        def __getattr__(self, name):
            return FakeIndexer if name == "indexer" else getattr(real, name)

    monkeypatch.setattr(library, "setup", lambda client: Setup())
    first = library.scan("default", threading.Event(), lambda _p: None)
    assert first["changed"]  # the first suggestions arrived
    with library.lock, library.db:
        library.db.execute("DELETE FROM media_options WHERE key LIKE 'tracker-run%'")
    monkeypatch.setattr(
        "torrentlinker.torrent_search.native_search",
        lambda indexer, params, page=1: (_ for _ in ()).throw(RateLimited(60)),
    )
    assert not library.scan("default", threading.Event(), lambda _p: None)["changed"]


def test_download_queues_the_release_and_sends_it_like_search_start(library, monkeypatch, tmp_path):
    monkeypatch.setattr(
        "torrentlinker.torrent_search.native_search",
        lambda indexer, params, page=1: latest_page(OPPENHEIMER),
    )
    library.tracker_refresh("default", setup_with(), threading.Event())
    infohash = library.tracker_rows("default", setup_with())["tracker"]["rows"][0]["tracker"][
        "hash"
    ]

    def enqueue(store, indexer, candidate, folder, *, origin):
        return candidate.infohash == infohash and folder == tmp_path and origin is None

    monkeypatch.setattr("torrentlinker.download_queue.enqueue", enqueue)
    sent = []

    class Operations:
        def run(self, request, stop, progress):
            sent.append((request.kind, request.hashes))

    def submit(kind, work, *, client_id, parameters):
        work(threading.Event(), lambda _p: None)
        return f"{kind}:{client_id}"

    monkeypatch.setattr(library.agent, "for_client", lambda client: Operations())
    monkeypatch.setattr(library.agent.jobs, "submit", submit)
    result = library.tracker_download("default", setup_with(folder=tmp_path), infohash)
    assert result["queued"] and result["job"] == "search-send-queue:default"
    assert sent == [("send-queue", [infohash])]


def test_a_tracker_poster_is_found_without_reading_every_suggestion(library):
    # The scan asks for each suggestion's poster. Reading and parsing every saved suggestion
    # for each one held Médias for a minute on about 1,200 of them.
    hashes = [f"{i:040x}" for i in range(1200)]
    for h in hashes:
        library._tracker_save(
            "default",
            "tracker-new",
            h,
            {
                "title": f"Film {h[-4:]}",
                "facts": {"poster_url": "https://image.tmdb.org/t/p/w500/x.jpg"},
                "releases": [{"hash": h, "name": f"Film.{h[-4:]}.1080p", "size": 1}],
                "artwork": "asset:" + "a" * 64 + ".webp",
            },
        )
    reads = []
    every = library._tracker_cache
    library._tracker_cache = lambda *args: reads.append(args) or every(*args)
    entry = library.tracker_entry("default", hashes[700])
    assert entry["release"]["hash"] == hashes[700]
    assert entry["title"] == f"Film {hashes[700][-4:]}"
    assert library.tracker_artwork("default", hashes[3]).name == "a" * 64 + ".webp"
    with pytest.raises(ValueError, match="no longer suggested"):
        library.tracker_entry("default", "f" * 40)
    assert reads == []


def test_the_scan_caches_tracker_posters_from_the_suggestions_it_already_read(library):
    hashes = [f"{i:040x}" for i in range(50)]
    for h in hashes:
        library._tracker_save(
            "default",
            "tracker-new",
            h,
            {
                "facts": {"poster_url": "https://image.tmdb.org/t/p/w500/x.jpg"},
                "releases": [{"hash": h, "name": "Film", "size": 1}],
                "artwork": "asset:" + "b" * 64 + ".webp",
            },
        )
    looked_up = []
    find = library.tracker_entry
    library.tracker_entry = lambda *args: looked_up.append(args) or find(*args)
    library.prefetch_posters("default", threading.Event(), lambda _p: None)
    assert looked_up == []


def test_refused_key_is_distinct_from_waiting(library, monkeypatch):
    from torrentlinker.indexer import KeyRefused

    def refused(*args):
        raise KeyRefused(403)

    monkeypatch.setattr("torrentlinker.torrent_search.native_search", refused)
    setup = setup_with()
    assert library.tracker_refresh("default", setup, threading.Event()) == "refused"
    row = library.tracker_rows("default", setup)["tracker"]
    assert (row["state"], row["reason"]) == ("unavailable", "refused")


def test_upgrade_uses_only_linked_movie_details_and_prefers_local_duration(library):
    release = "a" * 40
    with library.db:
        library.db.execute(
            "UPDATE media_items SET body=json_set(body,'$.title','Wrong',"
            "'$.duration',0,'$.release_details',?)",
            (release,),
        )
        library.db.execute(
            "INSERT INTO media_options VALUES (?,?)",
            (
                "c411-details:" + release,
                json.dumps(
                    {"type": "movie", "title": "The Revenant", "year": 2015, "runtime": 156}
                ),
            ),
        )
    (film,) = library._library_films("default").values()
    upgrade = library._upgrade(setup_with(FakeStore(REVENANT_RELEASES)), film)
    assert upgrade["facts"]["runtime"] == 156 and len(upgrade["releases"]) == 2
    with library.db:
        library.db.execute("UPDATE media_items SET body=json_set(body,'$.duration',7200)")
    (film,) = library._library_films("default").values()
    assert film["files"][0]["minutes"] == 120
    with library.db:
        library.db.execute(
            "UPDATE media_items SET body=json_set(body,'$.release_details','unrelated')"
        )
    (film,) = library._library_films("default").values()
    assert film["title"] == "Wrong"


def test_old_cache_removed_once_across_clients(library):
    from torrentlinker.media import MediaLibrary

    old = ["tracker:default:film", "tracker:second:film"]
    keep = ["tracker-new:default:film", "tracker-upgrade:second:film"]
    with library.db:
        library.db.execute("DELETE FROM media_options WHERE key='migration-tracker-v1'")
        library.db.executemany(
            "INSERT INTO media_options VALUES (?, '{}')", [(k,) for k in old + keep]
        )
    MediaLibrary(library.agent).db.close()
    keys = {r[0] for r in library.db.execute("SELECT key FROM media_options")}
    assert keys.isdisjoint(old) and keys.issuperset(keep)
    with library.db:
        library.db.execute("INSERT INTO media_options VALUES (?, '{}')", (old[0],))
    MediaLibrary(library.agent).db.close()
    assert library.db.execute("SELECT 1 FROM media_options WHERE key=?", (old[0],)).fetchone()


def test_upgrades_grid_pages_past_sixty_and_rescores(library, monkeypatch):
    setup = setup_with(FakeStore(REVENANT_RELEASES))
    (film,) = library._library_films("default").values()
    entry = library._upgrade(setup, film)
    films = {str(i): film for i in range(65)}
    monkeypatch.setattr(library, "_library_films", lambda _: films)
    monkeypatch.setattr(library, "setup", lambda _: setup)
    for key in films:
        library._tracker_save(
            "default",
            "tracker-upgrade",
            key,
            {**entry, "facts": {**entry["facts"], "title": "Film " + key}},
        )
    shelf = library.tracker_rows("default", setup)["upgrades"]
    assert shelf["total"] == 65 and len(shelf["rows"]) == 60
    page = library.listing("default", view="tracker-upgrades", offset=60)
    assert len(page["rows"]) == 5 and page["next_offset"] is None
    assert {r["title"] for r in shelf["rows"]}.isdisjoint(r["title"] for r in page["rows"])
    setup.settings.release_score = {"threshold": 100}
    assert library.listing("default", view="tracker-upgrades")["total"] == 0


def seed_shelves(media):
    from tests.film_support import seed_index
    from tests.test_tracker_films_api import FILMS, RELEASES
    from torrentlinker.media_tracker import film_key

    seed_index(media, FILMS, RELEASES, poster=False)
    media._films_stamp("films-run:default")
    body = {"kind": "video", "title": "The Revenant", "year": "2015", "duration": 9360}
    with media.db:
        media.db.execute(
            "INSERT INTO media_items VALUES ('rev','default','/r.mkv','/',1,0,0,?)",
            (json.dumps(body),),
        )
    (film,) = media._library_films("default").values()
    entry = media._upgrade(setup_with(FakeStore(REVENANT_RELEASES)), film)
    media._tracker_save("default", "tracker-upgrade", film_key("The Revenant", "2015"), entry)
    media.agent.setup.settings.release_score = {"threshold": 0}
    media.setup("default").settings.release_score = {"threshold": 0}


def test_desktop_browser_opens_both_tracker_grids(qtbot, tmp_path, request):
    from tests.webengine_support import isolated_webengine_render

    if isolated_webengine_render(request):
        return
    from tests.test_community_interfaces import js, wait_js
    from torrentlinker.gui.media_browser import MediaBrowserPanel
    from torrentlinker.web.app import create_app

    app = create_app(tmp_path, password="local-test-password", monitor_verifications=False)
    service = app.state.agent_service
    seed_shelves(service.media)
    view = MediaBrowserPanel(lambda: service, lambda: "default")
    qtbot.addWidget(view)
    view.resize(1300, 900)
    view.show()
    view.activate()
    try:
        tracker = "document.querySelector('section[aria-label=\"On the tracker\"] .media-see-all')"
        wait_js(qtbot, view, "!!" + tracker)
        js(qtbot, view, tracker + ".click()")
        wait_js(qtbot, view, """!!document.querySelector('section[aria-label="Horreur"]')""")
        js(qtbot, view, "document.querySelector('.films-landing button').click()")
        button = (
            "document.querySelector("
            "'section[aria-label=\"Better versions on the tracker\"] .media-see-all')"
        )
        wait_js(qtbot, view, "!!" + button)
        js(qtbot, view, button + ".click()")
        wait_js(qtbot, view, "media.gridMode && media.homeReturn.tracker==='tracker-upgrades'")
    finally:
        view.close()


def test_reopening_forgets_the_tr4ker_releases_and_their_answers(library):
    from torrentlinker.media import MediaLibrary

    with library.db:
        for table in ("film_release", "series_release"):
            library.db.executemany(
                f"INSERT INTO {table}(tracker, infohash, name) VALUES (?, ?, 'Example.2024')",
                [("tr4ker", "a" * 40), ("c411", "b" * 40)],
            )
        library.db.executemany(
            "INSERT INTO media_options VALUES (?, ?)",
            [
                ('tracker-upgrade:default:["example", "2024"]', '{"tracker": "tr4ker"}'),
                ('tracker-upgrade:default:["other", "2024"]', '{"tracker": "c411"}'),
            ],
        )
    MediaLibrary(library.agent).db.close()
    for table in ("film_release", "series_release"):
        trackers = {r[0] for r in library.db.execute(f"SELECT tracker FROM {table}")}
        assert trackers == {"c411"}
    kept = {r[0] for r in library.db.execute("SELECT key FROM media_options")}
    assert 'tracker-upgrade:default:["other", "2024"]' in kept
    assert 'tracker-upgrade:default:["example", "2024"]' not in kept
