"""Contract checks for the L15 synthetic subtitle hosts, including bounded error replies."""

import io
import json
import time
import zipfile

import pytest

from tests.test_release_sandbox import load

fixture = load("release_subtitle_catalogue")


@pytest.mark.parametrize("provider", ["opensubtitles", "subdl"])
def test_subtitle_fixture_auth_quota_missing_files_and_rate_limits(provider):
    catalogue = fixture.Catalogue()
    if provider == "opensubtitles":
        host = fixture.HOSTS[0]
        path = "/api/v1/subtitles?query=Harbour&languages=es"
        headers = {"host": host, "api-key": fixture.OPEN_KEY}
        assert catalogue.answer("GET", path, {"host": host}).status == 401
        result = catalogue.answer("GET", path, headers)
        assert json.loads(result.body)["data"][0]["attributes"]["files"] == [{"file_id": 17}]
        for route, body in (
            ("login", {"username": "bad", "password": "bad"}),
            ("download", {"file_id": 17, "sub_format": "srt"}),
        ):
            denied = catalogue.answer(
                "POST", "/api/v1/" + route, headers, json.dumps(body).encode()
            )
            assert denied.status in (401, 403)
        assert catalogue.answer("GET", "/unknown", {"host": fixture.HOSTS[1]}).route is None
    else:
        host = fixture.HOSTS[2]
        path = (
            f"/api/v1/subtitles?api_key={fixture.SUBDL_KEY}"
            "&languages=IT&type=movie&film_name=Harbour"
        )
        headers = {"host": host}
        assert catalogue.answer("GET", "/api/v1/subtitles", headers).status == 401
        result = catalogue.answer("GET", path, headers)
        [row] = json.loads(result.body)["subtitles"]
        archive = catalogue.answer("GET", row["url"], {"host": fixture.HOSTS[3]})
        assert archive.route == "subdl.file"
        with zipfile.ZipFile(io.BytesIO(archive.body)) as zipped:
            assert zipped.read("Harbour.it.srt") == fixture.SRT
    catalogue.set_mode({"mode": "slow", "delay": 0.02, "count": 1})
    started = time.monotonic()
    assert catalogue.answer("GET", path, headers).status == 200
    assert time.monotonic() - started >= 0.02
    catalogue.set_mode({"mode": "rate_limit", "count": 1})
    limited = catalogue.answer("GET", path, headers)
    assert limited.status == 429 and float(limited.headers["Retry-After"]) > 0
    assert catalogue.answer("GET", path, headers).status == 200
    catalogue.set_mode({"mode": "not_found", "count": 1})
    assert catalogue.answer("GET", path, headers).status == 404
    assert catalogue.answer("GET", "/new-route", headers).route is None
