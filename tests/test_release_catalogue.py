"""The release sandbox's TMDb catalogue and allowlist proxy, offline (#301): the routes
TorrentLinker's own TMDb client calls, the error modes, the contract check, the sandbox CA and the
Squid configuration. No Docker and no network; the live path is tests/test_release_live.py."""

from __future__ import annotations

import importlib.util
import json
import socket
import ssl
import sys
import threading
import time
from pathlib import Path

import httpx
import pytest

from torrentlinker import tmdb
from torrentlinker.domain import ContentKind

SCRIPTS = Path(__file__).parents[1] / "scripts"


def load(name: str):  # type: ignore[no-untyped-def]
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    sys.path.insert(0, str(SCRIPTS))
    try:
        spec.loader.exec_module(module)
    finally:
        sys.path.remove(str(SCRIPTS))
    return module


catalogue_module = load("release_tmdb")
media = load("release_media")
sandbox = load("release_sandbox")
arr = load("arr_sandbox")


@pytest.fixture
def served(tmp_path, monkeypatch):  # type: ignore[no-untyped-def]
    """The catalogue on a local port, with TorrentLinker's TMDb client pointed at it."""
    data = catalogue_module.Catalogue()
    log = tmp_path / "tmdb-http.jsonl"
    server = catalogue_module.serve(data, log)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    monkeypatch.setattr(tmdb, "API", base + "/3")
    yield base, data, log
    server.shutdown()
    server.server_close()


def client() -> tmdb.Tmdb:
    return tmdb.Tmdb("sandbox-key", http=httpx.Client(timeout=10))


def lines(log: Path) -> list[dict]:
    return [json.loads(x) for x in log.read_text().splitlines()] if log.exists() else []


# -- The data --------------------------------------------------------------------------


def test_about_thirty_films_and_six_series_with_one_tmdb_cannot_match():
    films, shows = catalogue_module.FILMS, catalogue_module.SERIES
    assert 30 <= len(films) <= 40
    assert len({f[0] for f in films}) == len(films)
    assert len(shows) + 1 == 6  # five in the catalogue, one TMDb cannot match
    assert catalogue_module.UNMATCHED_TVDB not in {s[4] for s in shows}


def test_the_catalogue_matches_the_generated_media_and_the_old_app_seeds():
    ids = {f[0]: f for f in catalogue_module.FILMS}
    for film in (media.FILM, media.BAD_FILM, media.ARCHIVE_FILM):
        assert ids[int(film["tmdb"])][1] == film["title"]
        assert ids[int(film["tmdb"])][3].startswith(str(film["year"]))
        assert catalogue_module.IMDB[int(film["tmdb"])] == film["imdb"]
    titles = {s[1] for s in catalogue_module.SERIES}
    assert media.SERIES_NAME.replace(".", " ") in titles
    for app, *_, title, identifier in arr.TOPOLOGY:
        if app == "radarr":
            assert ids[identifier][1] == title
        else:
            assert any(s[4] == identifier and s[1] == title for s in catalogue_module.SERIES)
    for identifier, title in ((438631, "Dune"), (693134, "Dune Part Two"), (949, "Heat")):
        assert ids[identifier][1] == title


def test_every_overview_is_an_invented_placeholder_and_no_record_text_is_copied():
    data = catalogue_module.Catalogue()
    for row in catalogue_module.FILMS:
        for language in ("en-US", "fr-FR"):
            overview = data.film_details(row, language)["overview"]
            assert overview.startswith(("Invented sandbox", "Synopsis inventé du bac à sable"))
            assert row[1] in overview
    for show in catalogue_module.SERIES:
        assert data.show_details(show, "en-US")["overview"].startswith("Invented sandbox")


def test_posters_are_generated_placeholder_images():
    first, again = catalogue_module.png("a"), catalogue_module.png("a")
    assert first == again != catalogue_module.png("b")
    assert first[:8] == b"\x89PNG\r\n\x1a\n" and len(first) < 100_000


# -- The routes, through TorrentLinker's own client -----------------------------------------------


def test_the_key_check_and_the_configuration_answer(served):
    client().check()


def test_a_film_and_a_series_are_identified_by_title_and_year(served):
    tm = client()
    assert tm.lookup("Nosferatu", 1922, ContentKind.MOVIE) == "653"
    assert tm.lookup("Nosferatu", 1999, ContentKind.MOVIE) is None
    assert tm.lookup("The Lighthouse Keepers", 2020, ContentKind.SERIES) == "90001"
    assert tm.lookup("Unknown Title", None, ContentKind.MOVIE) is None


def test_a_search_is_accent_blind_and_needs_every_word(served):
    titles = [r["title"] for r in client().search_movies("voyage lune")]
    assert titles == ["A Trip to the Moon"]  # found by the original French title
    assert [r["title"] for r in client().search_movies("Dune")] == ["Dune", "Dune Part Two"]
    assert [r["name"] for r in client().search_titles("wire", "tv")] == ["The Wire"]
    assert client().search_titles("wire", "book") == []


def test_details_come_in_the_asked_language_with_the_fields_the_app_reads(served):
    info = client().details("653", "movie")
    assert info and info.title == "Nosferatu" and info.year == "1922"
    assert info.raw["imdb_id"] == "tt0013442" and info.raw["runtime"] == 94
    assert info.raw["poster_path"].endswith(".png") and info.overview.startswith("Synopsis inventé")
    assert {g["name"] for g in info.raw["genres"]} == {"Horreur", "Fantastique"}
    series = client().details("90001", "tv")
    assert series and series.type == "tv" and series.title == "The Lighthouse Keepers"
    assert series.raw["status"] == "Returning Series" and series.raw["in_production"] is True
    ended = client().details("1396", "tv")
    assert ended and ended.raw["status"] == "Ended" and ended.raw["in_production"] is False
    assert [s["season_number"] for s in series.raw["seasons"]] == [0, 1]
    with pytest.raises(httpx.HTTPStatusError):  # an unknown id is TMDb's 404
        client().details("999999999", "movie")


def test_a_season_lists_its_episodes_and_the_specials_season_the_special(served):
    season = client().tv_season("90001", 1)
    assert [e["episode_number"] for e in season["episodes"]] == [1, 2, 3]
    assert all(isinstance(e["runtime"], int) for e in season["episodes"])
    special = client().tv_season("90001", 0)
    assert [e["name"] for e in special["episodes"]] == ["Behind the Light"]


def test_genres_ratings_and_trailers(served):
    tm = client()
    assert {"id": 27, "name": "Horreur"} in tm.genre_list("movie", "fr-FR")
    assert {"id": 10765, "name": "Sci-Fi & Fantasy"} in tm.genre_list("tv", "en-US")
    assert ("FR", "12") in tm.certifications("653", "movie")
    assert ("FR", "16") in tm.certifications("1396", "tv")
    trailer = tm.videos("653", "movie")
    assert len(trailer) == 1 and len(trailer[0]["key"]) == 11 and trailer[0]["official"]


def test_a_tvdb_id_finds_its_series_and_the_unmatched_one_finds_nothing(served):
    assert client().series_from_tvdb(81189) == 1396
    assert client().series_from_tvdb(catalogue_module.UNMATCHED_TVDB) is None


def test_an_unknown_id_is_a_404_and_a_missing_key_is_a_401(served):
    base, _, _ = served
    with pytest.raises(httpx.HTTPStatusError) as unknown:
        client().tv_season("90001", 9)
    assert unknown.value.response.status_code == 404
    assert unknown.value.response.json()["success"] is False
    assert httpx.get(f"{base}/3/movie/653").status_code == 401
    assert (
        httpx.get(f"{base}/3/movie/653", headers={"Authorization": "Bearer x"}).status_code == 200
    )


def test_the_poster_host_serves_generated_images(served):
    base, _, log = served
    answer = httpx.get(f"{base}/t/p/w500/nosferatu.png")
    assert answer.status_code == 200 and answer.headers["content-type"] == "image/png"
    assert answer.content[:4] == b"\x89PNG"
    assert [x["route"] for x in lines(log)] == ["image"]


# -- Error modes -----------------------------------------------------------------------


def put(base: str, mode: dict) -> httpx.Response:
    return httpx.put(f"{base}/__sandbox/mode", json=mode)


def test_a_rate_limit_answers_429_with_retry_after_then_a_count_ends_it(served):
    base, _, log = served
    assert put(base, {"mode": "rate_limit", "retry_after": 7, "count": 2}).status_code == 200
    for _ in range(2):
        with pytest.raises(httpx.HTTPStatusError) as limited:
            client().check()
        assert limited.value.response.status_code == 429
        assert limited.value.response.headers["Retry-After"] == "7"
    client().check()  # the third request is served: the count ran out
    assert [x["status"] for x in lines(log)] == [429, 429, 200]
    assert [x["mode"] for x in lines(log)] == ["rate_limit", "rate_limit", None]


def test_a_wrong_key_answers_401_until_the_mode_is_cleared(served):
    base, _, _ = served
    put(base, {"mode": "unauthorized"})
    with pytest.raises(httpx.HTTPStatusError) as refused:
        client().check()
    assert refused.value.response.status_code == 401
    assert httpx.delete(f"{base}/__sandbox/mode").status_code == 200
    client().check()


def test_not_found_mode_answers_404_for_a_known_id(served):
    base, _, _ = served
    put(base, {"mode": "not_found"})
    with pytest.raises(httpx.HTTPStatusError) as gone:
        client().details("653", "movie")
    assert gone.value.response.status_code == 404


def test_a_slow_answer_waits_the_asked_delay(served):
    base, _, _ = served
    put(base, {"mode": "slow", "delay": 0.4, "count": 1})
    started = time.monotonic()
    client().check()
    assert time.monotonic() - started >= 0.4
    started = time.monotonic()
    client().check()
    assert time.monotonic() - started < 0.4


def test_an_unknown_mode_is_refused(served):
    base, data, _ = served
    answer = put(base, {"mode": "explode"})
    assert answer.status_code == 400 and data.mode == {}


# -- The contract check ----------------------------------------------------------------


def test_every_route_torrentlinker_calls_is_served(served):
    """Each public method of the app's TMDb client is run: none may reach an unserved route."""
    base, _, log = served
    tm = client()
    tm.check()
    tm.lookup("Nosferatu", 1922, ContentKind.MOVIE)
    tm.lookup("The Wire", 2002, ContentKind.SERIES)
    tm.search_movies("Nosferatu")
    tm.search_titles("Wire", "tv")
    tm.series_from_tvdb(79126)
    tm.details("653", "movie")
    tm.details("1438", "tv")
    tm.tv_season("1438", 1)
    tm.genre_list("movie", "fr-FR")
    tm.certifications("653", "movie")
    tm.certifications("1438", "tv")
    tm.videos("653", "movie")
    tm.videos("1438", "tv")
    seen = lines(log)
    assert catalogue_module.unserved(seen) == []
    assert {x["route"] for x in seen} == set(catalogue_module.ROUTES) - {"image"}


def test_a_request_the_catalogue_does_not_serve_is_logged_and_fails_the_check(served):
    base, _, log = served
    answer = httpx.get(f"{base}/3/discover/movie", params={"api_key": "k"})
    assert answer.status_code == 404
    found = catalogue_module.unserved(lines(log))
    assert [x["path"] for x in found] == ["/3/discover/movie?api_key=-"]  # the key is not logged


def test_a_control_route_is_not_logged_and_the_served_routes_are_listed(served):
    base, _, log = served
    listed = httpx.get(f"{base}/__sandbox/routes").json()["routes"]
    assert listed == catalogue_module.routes_served() and "season" in listed
    assert httpx.get(f"{base}/__sandbox/ping").status_code == 200
    assert lines(log) == []


# -- The sandbox CA --------------------------------------------------------------------


def https_get(port: int, ca: Path, name: str) -> bytes:
    context = ssl.create_default_context(cafile=str(ca))
    with (
        socket.create_connection(("127.0.0.1", port), timeout=5) as raw,
        context.wrap_socket(raw, server_hostname=name) as secure,
    ):
        secure.sendall(
            f"GET /__sandbox/ping HTTP/1.1\r\nHost: {name}\r\nConnection: close\r\n\r\n".encode()
        )
        return secure.recv(4096)


def test_the_catalogue_speaks_https_for_its_two_host_names_under_the_sandbox_ca(tmp_path):
    sandbox.make_pki(tmp_path / "pki")
    pki = tmp_path / "pki"
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(pki / "server.pem", pki / "server-key.pem")
    server = catalogue_module.serve(catalogue_module.Catalogue(), None, context=context)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    port = server.server_address[1]
    try:
        for host in catalogue_module.HOSTS:
            assert https_get(port, pki / "ca.pem", host).startswith(b"HTTP/1.1 200")
        with pytest.raises(ssl.SSLCertVerificationError):
            https_get(port, pki / "ca.pem", "example.org")
        with pytest.raises(ssl.SSLCertVerificationError):  # certifi alone does not know the CA
            import certifi

            https_get(port, Path(certifi.where()), "api.themoviedb.org")
    finally:
        server.shutdown()
        server.server_close()


def test_the_trust_bundle_is_certifi_plus_the_ca_and_the_ca_key_is_not_kept(tmp_path):
    import certifi

    sandbox.make_pki(tmp_path)
    bundle = (tmp_path / "bundle.pem").read_bytes()
    assert Path(certifi.where()).read_bytes() in bundle
    assert (tmp_path / "ca.pem").read_bytes() in bundle
    assert sorted(p.name for p in tmp_path.iterdir()) == [
        "bundle.pem",
        "ca.pem",
        "server-key.pem",
        "server.pem",
    ]
    before = (tmp_path / "ca.pem").read_bytes()
    sandbox.make_pki(tmp_path)  # written once
    assert (tmp_path / "ca.pem").read_bytes() == before


def test_the_ca_may_only_vouch_for_the_catalogue_names(tmp_path):
    from cryptography import x509

    sandbox.make_pki(tmp_path)
    ca = x509.load_pem_x509_certificate((tmp_path / "ca.pem").read_bytes())
    constraints = ca.extensions.get_extension_for_class(x509.NameConstraints)
    assert constraints.critical
    permitted = {s.value for s in constraints.value.permitted_subtrees or []}
    assert permitted == set(catalogue_module.HOSTS)


# -- The allowlist proxy ---------------------------------------------------------------


def test_squid_allows_only_the_keyless_services_and_the_sandbox_names():
    conf = sandbox.proxy_config("172.30.0.0/16")
    assert "acl sandbox_clients src 172.30.0.0/16" in conf
    allowed = next(x for x in conf.splitlines() if x.startswith("acl allowed_hosts")).split()[3:]
    assert tuple(allowed) == sandbox.PROXY_ALLOWED
    assert {"musicbrainz.org", "coverartarchive.org", "openlibrary.org"} <= set(allowed)
    assert {"covers.openlibrary.org", "www.podnapisi.net", "api.gestdown.info"} <= set(allowed)
    rules = [x for x in conf.splitlines() if x.startswith("http_access")]
    assert rules[0] == "http_access deny !sandbox_clients"
    assert rules[-1] == "http_access deny all"
    assert "http_access allow allowed_hosts web_ports !sandbox_addresses" in rules
    # The sandbox's own names are served only from inside the sandbox: never the real service.
    assert "http_access allow sandbox_hosts sandbox_addresses web_ports" in rules
    assert "http_access allow all" not in rules and "cache deny all" in conf
    assert "tlrel-indexer" in conf and "api.themoviedb.org" in conf


def test_the_proxy_log_is_read_into_hosts_results_and_refusals():
    text = (
        "1.0 5 10.0.0.2 TCP_TUNNEL/200 9 CONNECT api.themoviedb.org:443 - HIER_DIRECT/10.0.0.9\n"
        "2.0 1 10.0.0.2 TCP_DENIED/403 38 CONNECT example.org:443 - HIER_NONE/-\n"
        "3.0 9 10.0.0.2 TCP_MISS/200 7 GET https://musicbrainz.org/ws/2/a - HIER_DIRECT/1.2\n"
        "4.0 1 10.0.0.2 TCP_DENIED/403 38 GET http://example.com/ - HIER_NONE/-\n"
        "garbage\n"
    )
    rows = sandbox.parse_proxy_log(text)
    assert [(r["host"], sandbox.refused(r)) for r in rows] == [
        ("api.themoviedb.org", False),
        ("example.org", True),
        ("musicbrainz.org", False),
        ("example.com", True),
    ]
    assert sandbox.parse_proxy_log("") == []
