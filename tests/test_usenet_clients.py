"""#289: SABnzbd and NZBGet as download clients, against local stub servers only."""

import pytest
from fastapi.testclient import TestClient

from tests.fake_usenet import FakeNzbget, FakeSabnzbd
from torrentlinker.domain import PathMapping, TorrentClient
from torrentlinker.paths import PathMapper
from torrentlinker.usenet import (
    COMPLETED,
    DOWNLOADING,
    FAILED,
    MappedUsenet,
    NzbgetApi,
    SabnzbdApi,
    UsenetError,
)
from torrentlinker.web.app import create_app

NZB = b'<?xml version="1.0"?><nzb xmlns="http://www.newzbin.com/DTD/2003/nzb"></nzb>'


@pytest.fixture
def sab():
    server = FakeSabnzbd()
    yield server
    server.close()


@pytest.fixture
def nzbget():
    server = FakeNzbget()
    yield server
    server.close()


def test_sabnzbd_connects_and_reports_categories_and_folders(sab):
    api = SabnzbdApi(sab.url, api_key=sab.KEY)
    assert api.check() == "4.3.2"
    assert api.categories() == ["tv", "movies"]
    folders = {f.name: f.path for f in api.folder_settings()}
    assert folders["Completed"] == "/downloads/complete"
    assert folders["tv"] == "/downloads/complete/tv"  # relative to the complete folder
    assert folders["movies"] == "/media/movies"
    assert all(r.get("output") == "json" for r in sab.requests)


def test_sabnzbd_refuses_a_wrong_key_without_echoing_it(sab):
    with pytest.raises(UsenetError) as error:
        SabnzbdApi(sab.url, api_key="wrong-key-123").check()
    assert "wrong-key-123" not in str(error.value)


def test_sabnzbd_sends_an_nzb_follows_it_and_finds_the_completed_folder(sab, tmp_path):
    api = SabnzbdApi(sab.url, api_key=sab.KEY)
    identifier = api.add("Film.2020.1080p.WEB-DL-GRP", NZB, "movies")
    assert identifier == "SABnzbd_nzo_abc"
    ((name, upload, category),) = sab.added
    assert (name, category) == ("Film.2020.1080p.WEB-DL-GRP", "movies")
    assert NZB in upload and b'filename="Film.2020.1080p.WEB-DL-GRP.nzb"' in upload
    sab.queue = [
        {
            "nzo_id": identifier,
            "filename": "Film.2020.1080p.WEB-DL-GRP",
            "status": "Downloading",
            "percentage": "40",
            "mb": "100",
            "cat": "movies",
        }
    ]
    job = api.job(identifier)
    assert job and job.state == DOWNLOADING and job.progress == pytest.approx(0.4)
    done = tmp_path / "complete" / "Film.2020.1080p.WEB-DL-GRP"
    done.mkdir(parents=True)
    (done / "film.mkv").write_bytes(b"x")
    sab.queue = []
    sab.history = [
        {
            "nzo_id": identifier,
            "name": "Film.2020.1080p.WEB-DL-GRP",
            "status": "Completed",
            "bytes": 100 * 1024 * 1024,
            "category": "movies",
            "storage": "/downloads/complete/Film.2020.1080p.WEB-DL-GRP",
        }
    ]
    mapped = MappedUsenet(
        api, PathMapper([PathMapping(str(tmp_path / "complete"), "/downloads/complete")])
    )
    job = mapped.job(identifier)
    assert job and job.state == COMPLETED
    assert job.storage == str(done)
    assert (done / "film.mkv").exists()


def test_sabnzbd_reports_a_failed_job(sab):
    sab.history = [
        {
            "nzo_id": "x",
            "name": "Bad",
            "status": "Failed",
            "fail_message": "Aborted, cannot be completed",
        }
    ]
    job = SabnzbdApi(sab.url, api_key=sab.KEY).job("x")
    assert job and job.state == FAILED and "Aborted" in job.error and job.storage == ""


def test_nzbget_connects_and_reports_categories_and_folders(nzbget):
    api = NzbgetApi(nzbget.url, "nzbget", "tegbzn6789")
    assert api.check() == "21.1"
    assert api.categories() == ["Movies", "TV"]
    folders = {f.name: f.path for f in api.folder_settings()}
    assert folders["Completed"] == "/data/dst"
    assert folders["Movies"] == "/media/movies"
    assert folders["TV"] == "/data/dst/TV"


def test_nzbget_refuses_a_wrong_password(nzbget):
    with pytest.raises(UsenetError):
        NzbgetApi(nzbget.url, "nzbget", "nope").check()


def test_nzbget_sends_an_nzb_and_reads_its_progress_and_completed_folder(nzbget):
    import base64

    api = NzbgetApi(nzbget.url, "nzbget", "tegbzn6789")
    identifier = api.add("Show.S01E01.1080p", NZB, "TV")
    assert identifier == "42"
    name, content, category = nzbget.appended[0][:3]
    assert name == "Show.S01E01.1080p.nzb" and category == "TV"
    assert base64.b64decode(content) == NZB
    nzbget.groups = [
        {
            "NZBID": 42,
            "NZBName": "Show.S01E01.1080p",
            "Status": "DOWNLOADING",
            "FileSizeMB": 200,
            "RemainingSizeMB": 50,
            "Category": "TV",
        }
    ]
    job = api.job("42")
    assert job and job.state == DOWNLOADING and job.progress == pytest.approx(0.75)
    nzbget.groups = []
    nzbget.history = [
        {
            "NZBID": 42,
            "Name": "Show.S01E01.1080p",
            "Status": "SUCCESS/ALL",
            "Category": "TV",
            "FileSizeMB": 200,
            "DestDir": "/data/inter/x",
            "FinalDir": "/data/dst/TV/Show.S01E01.1080p",
        }
    ]
    job = api.job("42")
    assert job and job.state == COMPLETED
    assert job.storage == "/data/dst/TV/Show.S01E01.1080p"
    nzbget.history[0]["Status"] = "FAILURE/PAR"
    assert api.job("42").state == FAILED  # type: ignore[union-attr]


def test_usenet_clients_are_not_torrent_clients():
    assert {c.value for c in TorrentClient}.isdisjoint({"sabnzbd", "nzbget"})
    from torrentlinker.config import CLIENT_FIELDS

    assert all("sab" not in v and "nzb" not in v for v in CLIENT_FIELDS.values())


def login(tmp_path, **options):
    browser = TestClient(create_app(tmp_path, password="test-password-long", **options))
    browser.__enter__()
    browser.headers["X-TorrentLinker"] = "1"
    browser.post("/api/login", json={"password": "test-password-long"})
    return browser


def test_owner_adds_tests_and_removes_clients_and_secrets_stay_private(tmp_path, sab, nzbget):
    config = tmp_path / "config"
    config.mkdir()
    storage = tmp_path / "storage"
    storage.mkdir()
    with TestClient(create_app(config, password="test-password-long", roots=(storage,))) as browser:
        browser.headers["X-TorrentLinker"] = "1"
        browser.post("/api/login", json={"password": "test-password-long"})
        wrong = browser.post(
            "/api/usenet-clients/probe",
            json={"kind": "sabnzbd", "host": sab.url, "api_key": "wrong-key-123"},
        )
        assert wrong.status_code >= 400 and "wrong-key-123" not in wrong.text
        added = browser.post(
            "/api/usenet-clients",
            json={
                "name": "Sab",
                "kind": "sabnzbd",
                "host": sab.url,
                "api_key": sab.KEY,
                "category": "movies",
                "path_mappings": [{"local": str(storage), "qbit": "/downloads"}],
            },
        ).json()
        assert added["version"] == "4.3.2" and "movies" in added["categories"]
        other = browser.post(
            "/api/usenet-clients",
            json={
                "name": "Nzb",
                "kind": "nzbget",
                "host": nzbget.url,
                "username": "nzbget",
                "password": "tegbzn6789",
            },
        ).json()
        assert other["version"] == "21.1"
        listing = browser.get("/api/usenet-clients").json()["clients"]
        assert {c["name"] for c in listing} == {"Sab", "Nzb"}
        assert sab.KEY not in browser.get("/api/usenet-clients").text
        assert "tegbzn6789" not in browser.get("/api/usenet-clients").text
        assert "tegbzn6789" not in (config / "settings.json").read_text()
        assert sab.KEY not in (config / "settings.json").read_text()
        tested = browser.post(f"/api/usenet-clients/{added['id']}/test").json()
        assert tested["folders"][0]["path"] == str(storage / "complete")
        browser.post(f"/api/usenet-clients/{other['id']}/remove")
        assert [c["name"] for c in browser.get("/api/usenet-clients").json()["clients"]] == ["Sab"]
        # a Usenet client is not a Torrent Client profile
        profiles = browser.get("/api/setup").json()
        assert "Sab" not in str(profiles.get("client_profiles", ""))
