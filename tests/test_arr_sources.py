"""Read-only migration Settings, with a disposable Sonarr/Radarr API."""

import logging

import httpx
import pytest
from fastapi.testclient import TestClient

from torrentlinker import net
from torrentlinker.arr_sources import ArrSource
from torrentlinker.web.app import create_app

KEY = "disposable-owner-api-key"


@pytest.mark.parametrize(
    "method, resource",
    [
        ("POST", "series"),
        ("PUT", "movie"),
        ("DELETE", "queue"),
        ("PATCH", "series"),
        ("GET", "command"),
        ("GET", "release"),
        ("GET", "release/push"),
        ("GET", "queue/grab"),
        ("GET", "indexer/test"),
        ("GET", "downloadclient/testall"),
        ("GET", "system/backup/restore"),
        ("GET", "../command"),
        ("GET", "series?apikey=test"),
    ],
)
def test_transport_rejects_writes_before_opening_connection(monkeypatch, method, resource):
    monkeypatch.setattr(net, "client", lambda **kw: pytest.fail("opened a forbidden connection"))
    with pytest.raises(ValueError, match="read-only"):
        ArrSource("http://server/sonarr", KEY).request(method, resource)


@pytest.mark.parametrize("app, version", [("sonarr", "4.0.20.1"), ("radarr", "7.0.3.1")])
def test_owner_connection_and_restart(tmp_path, monkeypatch, caplog, app, version):
    caplog.set_level(logging.INFO)
    rows = []
    status = {"appName": app.title(), "version": version, "instanceName": "Kids"}

    def remote(req):
        assert req.method == "GET" and req.url.path == "/media/api/v3/system/status"
        assert not req.url.query and KEY not in str(req.url)
        assert req.headers["X-Api-Key"] == KEY
        rows.append(req.url)
        return httpx.Response(200, json=status)

    monkeypatch.setattr(
        net, "client", lambda **kw: httpx.Client(transport=httpx.MockTransport(remote))
    )
    url = "https://server.example/media"
    entry = {"url": url, "api_key": KEY}
    api = f"/api/arr/{app}"
    expected = {"url": url, "app": app, "version": version, "instance_name": "Kids"}

    for first_run in (True, False):
        with TestClient(create_app(tmp_path, password="test-password-long")) as web:
            web.headers["X-TorrentLinker"] = "1"
            assert web.get("/api/arr").status_code == 401
            assert web.post("/api/login", json={"password": "test-password-long"}).is_success
            if first_run:
                assert web.post(api + "/test", json=entry).json() == expected
                assert web.get("/api/arr").json() == {}
                assert web.post(api + "/connect", json=entry).json() == expected
                assert KEY not in (tmp_path / "arr-connections.json").read_text()
                assert KEY.encode() not in (tmp_path / "credentials.enc").read_bytes()
            else:
                assert web.get("/api/arr").json() == {app: expected}
                assert web.post(api + "/test", json={"url": url}).json() == expected
                assert (
                    web.post(api + "/test", json={"url": "https://other.example"}).status_code
                    == 400
                )
                status["version"] = "100.0.0"
                failure = web.post(api + "/connect", json=entry)
                assert failure.status_code == 400 and "major version 100" in failure.text
                assert web.get("/api/arr").json() == {app: expected}
                assert web.post(api + "/disconnect", json={}).json() == {}
                assert web.post(api + "/test", json={"url": url}).status_code == 400
    assert len(rows) == 4 and KEY not in caplog.text


def test_redirect_is_never_followed_or_echoed(monkeypatch):
    visits = []

    def remote(req):
        visits.append(str(req.url))
        return httpx.Response(302, headers={"Location": "https://other.example/" + KEY})

    monkeypatch.setattr(
        net,
        "client",
        lambda **kw: httpx.Client(
            transport=httpx.MockTransport(remote), follow_redirects=kw["follow_redirects"]
        ),
    )
    with pytest.raises(ValueError, match="HTTP 302") as failure:
        ArrSource("https://server.example", KEY).status("radarr")
    assert KEY not in str(failure.value)
    assert visits == ["https://server.example/api/v3/system/status"]


@pytest.mark.parametrize("concurrent", ["disconnect", "save"])
def test_slow_probe_releases_settings_lock_and_cannot_overwrite_newer_action(
    tmp_path, monkeypatch, concurrent
):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event, RLock
    from types import SimpleNamespace

    from torrentlinker.arr_sources import ArrConnections, SourceConnection

    setup = SimpleNamespace(_root=None, lock=RLock(), path=tmp_path / "settings.json", secrets={})
    first, second = ArrConnections(setup), ArrConnections(setup)
    waiting, resume = Event(), Event()

    def status(source, app):
        if source._key == "slow-key":
            waiting.set()
            assert resume.wait(5)
        return {"app": app, "url": source.base}

    monkeypatch.setattr(ArrSource, "status", status)
    url = "https://radarr.example"
    old = SourceConnection(url=url, api_key="original")
    first.connect("radarr", old, save=True)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(
            first.connect, "radarr", SourceConnection(url=url, api_key="slow-key"), save=True
        )
        assert waiting.wait(5)
        try:
            assert setup.lock.acquire(timeout=1)
            setup.lock.release()
            if concurrent == "disconnect":
                second.disconnect("radarr")
            else:
                second.connect("radarr", SourceConnection(url=url, api_key="new-key"), save=True)
        finally:
            resume.set()
        with pytest.raises(ValueError, match="changed"):
            future.result(timeout=3)
    assert ("radarr" in first.state()) == (concurrent == "save")
    assert setup.secrets[first._credential("radarr", url)] == (
        "" if concurrent == "disconnect" else "new-key"
    )


def test_member_cannot_read_or_preview_owner_sources(tmp_path):
    from tests.test_members_signin import member, sign_in

    app = create_app(
        tmp_path, members_enabled=True, password="test-password-long", monitor_verifications=False
    )
    member(app)
    with TestClient(app) as web:
        web.headers["X-TorrentLinker"] = "1"
        assert sign_in(web, "lea").is_success
        assert web.get("/api/arr").status_code == 403
        assert web.post("/api/arr/radarr/preview", json={}).status_code == 403
