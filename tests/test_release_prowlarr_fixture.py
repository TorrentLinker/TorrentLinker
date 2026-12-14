"""L5 provisions three independent Generic indexers through Prowlarr's native API."""

import json

import httpx

from tests.test_release_sandbox import load


def test_native_indexers_use_their_own_protocols_and_isolated_source_paths():
    fixture = load("release_prowlarr")
    upstream = "http://tlrel-l5-indexer:9117"
    posted = []
    schemas = [
        {
            "implementation": impl,
            "name": f"Generic {impl}",
            "fields": [
                {"name": "baseUrl"},
                {"name": "apiPath", "value": "/api"},
                {"name": "apiKey"},
            ],
        }
        for impl in ("Torznab", "Newznab")
    ]

    schemas = [
        {**s, "name": f"Preset {s['implementation']}", "preset": True} for s in schemas
    ] + schemas

    def native(request):
        if request.url.path.endswith("/appprofile"):
            return httpx.Response(
                200,
                json=[
                    {
                        "id": 7,
                        "enableRss": True,
                        "enableAutomaticSearch": True,
                        "enableInteractiveSearch": True,
                    }
                ],
            )
        if request.method == "GET" and request.url.path.endswith("/schema"):
            return httpx.Response(200, json=schemas)
        if request.method == "POST" and request.url.path.endswith("/indexer"):
            row = json.loads(request.content)
            posted.append(row)
            return httpx.Response(201, json={**row, "id": len(posted)})
        raise AssertionError(f"Unexpected {request.method} {request.url.path}")

    with httpx.Client(
        base_url="http://native/api/v1/", transport=httpx.MockTransport(native)
    ) as api:
        fixture.register(api, upstream)
    saved = {
        row["name"]: (row["implementation"], {s["name"]: s.get("value") for s in row["fields"]})
        for row in posted
    }
    assert set(saved) == {"Harbour Torznab", "tr4ker", "Harbour Newznab"}
    for name, impl, slug in (
        ("Harbour Torznab", "Torznab", "harbour"),
        ("tr4ker", "Torznab", "tr4ker"),
        ("Harbour Newznab", "Newznab", "usenet"),
    ):
        implementation, fields = saved[name]
        assert implementation == impl and fields["baseUrl"] == f"{upstream}/{slug}"
        assert fields["apiPath"] == "/api" and fields["apiKey"]
    assert all(
        row["enable"] and row.get("appProfileId") == 7 and not row.get("preset") for row in posted
    )


def test_real_prowlarr_registers_three_searchable_sources_and_preserves_rate_windows(tmp_path):
    import os
    from pathlib import Path
    from urllib.parse import urlsplit
    from xml.etree import ElementTree

    import pytest

    from tests.test_release_live import LIVE

    if not LIVE:
        pytest.skip("requires the isolated release sandbox")
    fixture = load("release_prowlarr")
    sandbox = load("release_sandbox")
    case = Path(os.environ["TL_REL_DATA"]) / "scenarios" / tmp_path.parent.name
    case.mkdir()
    sandbox.prepare(case)
    sandbox.release_media.write_indexer_sources(case)
    role = "l5-schema-indexer"
    cmd = sandbox.command("indexer", case, instance=role)
    cmd.insert(2, "--pull=never")
    cid = sandbox.run(*cmd)
    try:
        hub_role = "l5-schema-prowlarr"
        with fixture.prowlarr(case, role=hub_role, indexer=role) as hub:
            assert {(r["name"], r["protocol"], r["implementation"]) for r in hub.indexers} == {
                ("Harbour Torznab", "torrent", "Torznab"),
                ("tr4ker", "torrent", "Torznab"),
                ("Harbour Newznab", "usenet", "Newznab"),
            }
            assert all(2000 in r["categories"] for r in hub.indexers)
            origin = f"http://{sandbox.ip(hub_role)}:{urlsplit(hub.url).port}"
            with httpx.Client(base_url=origin, trust_env=False, timeout=30) as client:
                for row in hub.indexers:
                    result = client.get(
                        f"/{row['id']}/api",
                        params={"t": "search", "q": "Nosferatu", "apikey": hub.api_key},
                    )
                    assert result.status_code == 200
                    items = ElementTree.fromstring(result.content).findall("./channel/item/title")
                    assert items and all("Nosferatu" in (it.text or "") for it in items)
                for name, seconds in (("Harbour Torznab", "8"), ("tr4ker", "2")):
                    ident = next(r["id"] for r in hub.indexers if r["name"] == name)
                    response = client.get(
                        f"/{ident}/api",
                        params={
                            "t": "search",
                            "q": "Nosferatu l5paceheaders",
                            "apikey": hub.api_key,
                        },
                    )
                    assert response.status_code == 200
                    assert (
                        response.headers.get("x-ratelimit-remaining"),
                        response.headers.get("x-ratelimit-reset"),
                    ) == ("0", seconds), f"{name}: pacing headers missing from public response"
                    again = client.get(
                        f"/{ident}/api",
                        params={"t": "search", "q": "Nosferatu l5pacecheck", "apikey": hub.api_key},
                    )
                    assert again.status_code == 200 and "x-ratelimit-reset" not in again.headers
                writes = client.get("/api/v1/config/host", headers={"X-Api-Key": hub.api_key})
                assert writes.status_code == 404
                discovery = client.get("/api/v1/indexer", headers={"X-Api-Key": hub.api_key})
                assert discovery.status_code == 200 and len(discovery.json()) == 3
            receipts = hub.pace_receipts()
            assert [(r["source"], r["probe"], r["reset"]) for r in receipts] == [
                ("harbour", "headers", 8),
                ("harbour", "check", None),
                ("tr4ker", "headers", 2),
                ("tr4ker", "check", None),
            ]
            assert all(r["elapsed_ns"] <= r["finished_ns"] and r["status"] == 200 for r in receipts)
            assert hub.api_key not in (hub.receipts.read_text() + repr(hub))
    finally:
        if fixture.spec_for(cid, role, {"/data": case / "indexer"})["Id"] == cid:
            sandbox.run("docker", "rm", "-f", cid)


def test_rate_endpoint_serves_only_its_registered_read_routes_and_marks_only_searches():
    pacing = load("release_prowlarr_pacing")
    ids = {"31": "harbour", "32": "tr4ker", "33": "usenet"}
    assert pacing.route("/31/api?t=search&q=Nosferatu+l5paceheaders", ids) == ("harbour", "headers")
    assert pacing.route("/31/api?t=caps&q=l5paceheaders", ids) == ("harbour", "")
    assert pacing.route("/33/api?t=search&q=l5paceheaders", ids) == ("usenet", "")
    for path in (
        "/api/v1/config/host",
        "/api/v1/indexer/31",
        "/999/api",
        "/31/api?t=delete",
        "//other.test/31/api",
        "https://other.test/31/api",
    ):
        assert pacing.route(path, ids) is None
