"""Run the real unpacked Chromium companion against an isolated L20 catalogue and app."""

from __future__ import annotations

import base64
import hashlib
import ipaddress
import json
import os
import re
import time
from contextlib import contextmanager
from pathlib import Path

import release_c411 as catalogue
import release_sandbox as sandbox
from cryptography import x509
from cryptography.hazmat.primitives import serialization
from playwright.sync_api import expect, sync_playwright
from release_completion_client import checked

EXTENSION = Path(__file__).resolve().parents[1] / "src/torrentlinker/companion_extension"
EXTENSION_ID = "jfnellfifmdbccmgmcfllkgglikdcaia"
TARGET = "http://localhost:8787"


def _addresses(case, owner, app_role, catalogue_role):
    if (
        not case.resolve().is_relative_to(Path(os.environ["TL_REL_DATA"]).resolve() / "scenarios")
        or not re.fullmatch(r"l20-(?:[a-z0-9]+-)*tl", app_role)
        or not re.fullmatch(r"l20-(?:[a-z0-9]+-)*c411", catalogue_role)
    ):
        raise ValueError("The companion requires a dedicated L20 release scenario")
    network = json.loads(sandbox.run("docker", "network", "inspect", sandbox.NETWORK))[0]
    if not network["Internal"] or network["Labels"].get("tl.throwaway") != "release-beta52":
        raise ValueError("Expected the internal release network")
    app = checked(
        sandbox.name(app_role),
        app_role,
        {"/config": sandbox.folders(case)["tl"], "/pki/bundle.pem": case / "pki/bundle.pem"},
    )
    fixture = checked(
        sandbox.name(catalogue_role),
        catalogue_role,
        {
            "/fixture": case / "c411",
            "/log": case / "c411/log",
            "/pki": case / "pki",
        },
    )

    def private_ip(spec):
        ip = ipaddress.ip_address(spec["NetworkSettings"]["Networks"][sandbox.NETWORK]["IPAddress"])
        if ip.version != 4 or not ip.is_private or ip.is_loopback:
            raise ValueError("Expected an internal release container address")
        return str(ip)

    app_ip, fixture_ip = private_ip(app), private_ip(fixture)
    if str(owner.http.base_url).rstrip("/") != f"http://{app_ip}:8787":
        raise ValueError("Owner connection points outside this release scenario")
    got = sandbox.run(
        "docker",
        "exec",
        app["Id"],
        "python",
        "-B",
        "-c",
        "import json,socket;rows=socket.getaddrinfo('c411.org',443);"
        "print(json.dumps(sorted({i[4][0] for i in rows})))",
    )
    if json.loads(got) != [fixture_ip]:
        raise ValueError("The app must resolve c411.org exclusively to this catalogue")
    bundled = sandbox.run(
        "docker",
        "exec",
        app["Id"],
        "python",
        "-B",
        "-c",
        "import hashlib,json,pathlib,torrentlinker;"
        "p=pathlib.Path(torrentlinker.__file__).parent/'companion_extension';"
        "print(json.dumps({f.name:hashlib.sha256(f.read_bytes()).hexdigest() "
        "for f in p.iterdir() if f.is_file()}))",
    )
    unpacked = {
        f.name: hashlib.sha256(f.read_bytes()).hexdigest()
        for f in EXTENSION.iterdir()
        if f.is_file()
    }
    if not unpacked or json.loads(bundled) != unpacked:
        raise ValueError("The unpacked companion differs from the app image")
    return app_ip, fixture_ip


def _configure(owner):
    owner.post(
        "/api/setup/indexer",
        {"url": "https://c411.org" + catalogue.TORZNAB, "api_key": catalogue.API_KEY},
    )
    profile = owner.post("/api/zen/profile/refresh")
    assert str((profile.get("api") or {}).get("account_id")) == catalogue.ACCOUNT, (
        "Missing synthetic c411 profile"
    )


def configure(case, owner, *, app_role="l20-tl", catalogue_role="l20-c411"):
    """Read the synthetic profile using the normal app API after verifying its destination."""
    _addresses(case, owner, app_role, catalogue_role)
    _configure(owner)


@contextmanager
def connected(case, owner, *, app_role="l20-tl", catalogue_role="l20-c411", pair=True):
    """Keep the tracker tab running. pair=False reuses the saved Chromium and app pairing."""
    app_ip, fixture_ip = _addresses(case, owner, app_role, catalogue_role)
    if pair:
        _configure(owner)
    cert = x509.load_pem_x509_certificate((case / "pki/server.pem").read_bytes())
    public = cert.public_key().public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    pin = base64.b64encode(hashlib.sha256(public).digest()).decode()
    for path in (Path("/tmp"), Path("/dev/shm")):
        if path.stat().st_dev != case.stat().st_dev:
            raise ValueError(f"{path} must be bound to the release SSD by the locked wrapper")
    args = [
        f"--disable-extensions-except={EXTENSION}",
        f"--load-extension={EXTENSION}",
        f"--host-resolver-rules=MAP c411.org:443 {fixture_ip}:443, "
        f"MAP localhost:8787 {app_ip}:8787, MAP * ~NOTFOUND",
        # All other origins (including numeric and other loopback hosts) get an unresolvable proxy.
        "--proxy-server=http://blocked.invalid:9",
        "--proxy-bypass-list=<-loopback>;localhost:8787;c411.org:443",
        f"--ignore-certificate-errors-spki-list={pin}",
        "--disable-quic",
    ]
    with sync_playwright() as pw:
        browser = pw.chromium.launch_persistent_context(
            str(case / "browser"), channel="chromium", headless=True, args=args
        )
        try:
            tab = browser.new_page()
            response = tab.goto("https://c411.org/", timeout=10000)
            assert response and response.ok and response.server_addr()["ipAddress"] == fixture_ip
            status = browser.new_page()
            if pair:
                code = owner.post("/api/zen/profile/pairing")["code"]
                # Use the normal handoff. Its one-time code stays in the URL fragment.
                status.goto(TARGET + "/companion/connect")
                status.evaluate(
                    """payload => location.replace('/companion/connect?pair#' +
                    encodeURIComponent(JSON.stringify(payload)))""",
                    {"target": TARGET, "code": code, "accountId": catalogue.ACCOUNT},
                )
                expect(status.locator("#status")).to_contain_text("Connected.", timeout=40000)
            status.goto(f"chrome-extension://{EXTENSION_ID}/companion.html")
            expect(status.locator("#destination")).to_contain_text(
                "Account " + catalogue.ACCOUNT, timeout=10000
            )
            deadline = time.monotonic() + 40
            while not owner.get("/api/zen/profile")["downloads"]["available"]:
                if time.monotonic() >= deadline:
                    raise AssertionError("The real companion did not poll its app")
                tab.wait_for_timeout(250)
            yield browser
        finally:
            browser.close()
