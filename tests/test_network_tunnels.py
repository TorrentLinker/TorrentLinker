"""Real tunnels on this computer: sing-box plays the provider too, with keys made here.

Whatever address is asked through a tunnel, the provider answers from a small local server, so
that no test reaches the internet."""

import base64
import datetime
import json
import os
import socket
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest

from torrentlinker import net, network, vpn_config
from torrentlinker.config import Settings

SING_BOX = os.environ.get("TL_SING_BOX") or network.engine_path()
pytestmark = pytest.mark.skipif(not SING_BOX, reason="sing-box is not installed")


class Secrets(dict):
    def get(self, name, default=""):
        return super().get(name, default)


def setup_of(tmp_path):
    settings = Settings()
    secrets = Secrets()
    secrets.files = {}
    return SimpleNamespace(
        settings=settings, secrets=secrets, save=lambda: None, lock=threading.RLock()
    )


def free(kind=socket.SOCK_STREAM):
    with socket.socket(socket.AF_INET, kind) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def site():
    """The internet, as the provider shows it."""

    class Page(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_GET(self):
            body = {"/big": b"x" * 50_000_000, "/trace": b"ip=185.107.56.12\nloc=NL\n"}.get(
                self.path, b"through the tunnel"
            )
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Page)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server.server_port
    server.shutdown()


def pair():
    from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

    key = X25519PrivateKey.generate()
    return tuple(
        base64.b64encode(raw).decode()
        for raw in (key.private_bytes_raw(), key.public_key().public_bytes_raw())
    )


def provider(tmp_path, site, *, endpoints=(), inbounds=()):
    settings = {
        "log": {"level": "info"},
        "dns": {
            "servers": [{"type": "hosts", "tag": "h", "predefined": {"site.test": "203.0.113.5"}}],
            "final": "h",
        },
        "inbounds": list(inbounds),
        "endpoints": list(endpoints),
        "outbounds": [{"type": "direct", "tag": "out"}],
        "route": {
            "rules": [
                {"port": 53, "action": "hijack-dns"},
                {
                    "action": "route",
                    "outbound": "out",
                    "override_address": "127.0.0.1",
                    "override_port": site,
                },
            ],
            "default_domain_resolver": "h",
        },
    }
    path = tmp_path / "provider.json"
    path.write_text(json.dumps(settings))
    log = open(tmp_path / "provider.log", "wb")
    return subprocess.Popen([SING_BOX, "run", "-c", str(path)], stderr=log, stdout=log)


def until(check, seconds=20):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if found := check():
            return found
        time.sleep(0.1)
    return check()


def state(manager, name="Mine"):
    return next(c for c in manager.snapshot()["connections"] if c["name"] == name)["state"]


def through(service="trackers"):
    with net.client(service=service, timeout=5, trust_env=False) as http:
        return http.get("http://site.test/").text


def used(manager, kind, **values):
    saved = manager.save({"kind": kind, "name": "Mine", **values})
    manager.choose({"all": saved["connections"][-1]["id"]})


@pytest.fixture
def manager(tmp_path, monkeypatch):
    monkeypatch.setenv("TL_SING_BOX", SING_BOX)
    monkeypatch.setattr(network, "WATCH", 1.0)
    made = network.Network(setup_of(tmp_path), tmp_path / "network")
    yield made
    made.close()


@pytest.fixture
def running():
    processes = []
    yield processes.append
    for process in processes:
        process.kill()
        process.wait()


def wireguard(tmp_path, site, port, keys=None):
    (mine, my_public), (theirs, their_public) = keys or (pair(), pair())
    server = provider(
        tmp_path,
        site,
        endpoints=[
            {
                "type": "wireguard",
                "address": ["10.77.0.1/24"],
                "private_key": theirs,
                "listen_port": port,
                "peers": [{"public_key": my_public, "allowed_ips": ["10.77.0.2/32"]}],
            }
        ],
    )
    text = (
        f"[Interface]\nPrivateKey = {mine}\nAddress = 10.77.0.2/32\nDNS = 10.77.0.1\n\n"
        f"[Peer]\nPublicKey = {their_public}\nAllowedIPs = 0.0.0.0/0\n"
        f"Endpoint = 127.0.0.1:{port}\n"
    )
    return server, text


def test_wireguard_carries_the_app_blocks_when_it_drops_and_comes_back(
    tmp_path, site, manager, running
):
    port, keys = free(socket.SOCK_DGRAM), (pair(), pair())
    server, text = wireguard(tmp_path, site, port, keys)
    running(server)
    used(manager, "wireguard", config=text)
    assert until(lambda: state(manager) == "on"), "\n".join(manager.engine.lines)
    assert through() == "through the tunnel"
    kept = net.client(service="info", timeout=5, trust_env=False)
    assert kept.get("http://site.test/").text == "through the tunnel"

    assert len(kept.get("http://site.test/big", timeout=60).content) == 50_000_000

    server.kill()
    server.wait()
    assert until(lambda: state(manager) == "down", 40)
    with pytest.raises(net.httpx.HTTPError):
        kept.get("http://site.test/")

    # The engine itself dying leaves nothing to go through, and it is started again.
    again, _ = wireguard(tmp_path, site, port, keys)
    running(again)
    old = manager.engine
    old.process.kill()
    old.process.wait()
    with pytest.raises(net.httpx.HTTPError):
        kept.get("http://site.test/")
    assert until(lambda: manager.engine is not old and state(manager) == "on", 40)
    assert kept.get("http://site.test/").text == "through the tunnel"


USAGES = (
    "digital_signature content_commitment key_encipherment data_encipherment key_agreement "
    "key_cert_sign crl_sign encipher_only decipher_only"
).split()


def certificates():
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

    now = datetime.datetime.now(datetime.UTC)
    pem = serialization.Encoding.PEM

    def name(text):
        return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, text)])

    root = ec.generate_private_key(ec.SECP256R1())

    def certificate(subject, key, purpose=None):
        builder = (
            x509.CertificateBuilder()
            .subject_name(name(subject))
            .issuer_name(name("Test CA"))
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(days=1))
            .not_valid_after(now + datetime.timedelta(days=30))
            .add_extension(x509.BasicConstraints(ca=purpose is None, path_length=None), True)
        )
        if purpose:
            signs = [name == "digital_signature" for name in USAGES]
            usage = x509.KeyUsage(**dict(zip(USAGES, signs, strict=True)))
            builder = builder.add_extension(x509.ExtendedKeyUsage([purpose]), False)
            builder = builder.add_extension(usage, True)
        return builder.sign(root, hashes.SHA256()).public_bytes(pem).decode()

    def private(key):
        return key.private_bytes(
            pem, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
        ).decode()

    server, client = (
        ec.generate_private_key(ec.SECP256R1()),
        ec.generate_private_key(ec.SECP256R1()),
    )
    return SimpleNamespace(
        ca=certificate("Test CA", root),
        server=certificate("vpn", server, ExtendedKeyUsageOID.SERVER_AUTH),
        server_key=private(server),
        client=certificate("me", client, ExtendedKeyUsageOID.CLIENT_AUTH),
        client_key=private(client),
    )


@pytest.mark.parametrize("protocol", ["udp", "tcp"])
def test_openvpn_with_a_login_carries_the_app(tmp_path, site, manager, running, protocol):
    made = certificates()
    port = free(socket.SOCK_DGRAM if protocol == "udp" else socket.SOCK_STREAM)
    static = "\n".join(os.urandom(16).hex() for _ in range(16))
    key = f"-----BEGIN OpenVPN Static key V1-----\n{static}\n-----END OpenVPN Static key V1-----"
    running(
        provider(
            tmp_path,
            site,
            endpoints=[
                {
                    "type": "openvpn-server",
                    "listen": "127.0.0.1",
                    "listen_port": port,
                    "network": protocol,
                    "address": ["10.78.0.1/24"],
                    "users": [{"username": "me", "password": "a password"}],
                    "tls": {
                        "certificate": made.server.splitlines(),
                        "key": made.server_key.splitlines(),
                        "client_certificate": made.ca.splitlines(),
                        "control_wrap": {"type": "tls_crypt", "key": key.splitlines()},
                    },
                    "push": {"dns": ["10.78.0.1"], "redirect_gateway": True},
                }
            ],
        )
    )
    text = (
        f"client\ndev tun\nproto {protocol}\nremote 127.0.0.1 {port}\nremote-cert-tls server\n"
        f"cipher AES-256-GCM\nauth SHA256\nauth-user-pass\nup /bin/false\nscript-security 2\n"
        f"<ca>\n{made.ca}</ca>\n<cert>\n{made.client}</cert>\n<key>\n{made.client_key}</key>\n"
        f"<tls-crypt>\n{key}\n</tls-crypt>\n"
    )
    used(manager, "openvpn", config=text, username="me", password="a password")
    assert until(lambda: state(manager) == "on"), "\n".join(manager.engine.lines)
    assert through() == "through the tunnel"


def test_a_wrong_password_is_said_and_soon(tmp_path, site, manager, monkeypatch):
    port = free()
    stop = ssh_server(site, port)
    body = {"kind": "ssh", "host": "127.0.0.1", "port": port, "username": "me"}
    start = time.monotonic()
    try:
        with pytest.raises(ValueError, match="refused the username, password or key"):
            manager.test({**body, "password": "wrong"})
    finally:
        stop()
    assert time.monotonic() - start < 12
    lines = ["ERROR endpoint/openvpn-client: AUTH_FAILED"]
    assert "password" in network.Engine.reason(SimpleNamespace(lines=lines))


@pytest.mark.parametrize("kind", ["ss", "trojan", "vless", "vmess", "hysteria2", "tuic"])
def test_sharing_links_carry_the_app(tmp_path, site, manager, running, kind):
    made = certificates()
    udp = kind in ("hysteria2", "tuic")
    port = free(socket.SOCK_DGRAM if udp else socket.SOCK_STREAM)
    identity, at = "6f1c5a7e-7d1b-4c57-9a0e-0d3f7a1b2c3d", f"127.0.0.1:{port}"
    tls = {
        "enabled": True,
        "certificate": made.server.splitlines(),
        "key": made.server_key.splitlines(),
        **({"alpn": ["h3"]} if udp else {}),
    }
    listen = {"listen": "127.0.0.1", "listen_port": port}
    method = base64.urlsafe_b64encode(b"aes-256-gcm:pass word").decode().rstrip("=")
    vmess = {"add": "127.0.0.1", "port": port, "id": identity, "net": "ws", "path": "/w", "ps": "V"}
    inbound, address = {
        "ss": (
            {"type": "shadowsocks", "method": "aes-256-gcm", "password": "pass word"},
            f"ss://{method}@{at}#Mine",
        ),
        "trojan": (
            {"type": "trojan", "users": [{"password": "pw"}], "tls": tls},
            f"trojan://pw@{at}?sni=vpn&allowInsecure=1#Mine",
        ),
        "vless": (
            {"type": "vless", "users": [{"uuid": identity}], "tls": tls}
            | {"transport": {"type": "ws", "path": "/w"}},
            f"vless://{identity}@{at}?security=tls&type=ws&path=%2Fw&allowInsecure=1#Mine",
        ),
        "vmess": (
            {"type": "vmess", "users": [{"uuid": identity}]}
            | {"transport": {"type": "ws", "path": "/w"}},
            "vmess://" + base64.b64encode(json.dumps(vmess).encode()).decode(),
        ),
        "hysteria2": (
            {"type": "hysteria2", "users": [{"password": "pw"}], "tls": tls},
            f"hy2://pw@{at}/?insecure=1&sni=vpn#Mine",
        ),
        "tuic": (
            {"type": "tuic", "users": [{"uuid": identity, "password": "pw"}], "tls": tls},
            f"tuic://{identity}:pw@{at}?sni=vpn&allow_insecure=1#Mine",
        ),
    }[kind]
    running(provider(tmp_path, site, inbounds=[{**inbound, **listen}]))
    used(manager, "link", link=address)
    assert until(lambda: state(manager) == "on"), "\n".join(manager.engine.lines)
    assert through() == "through the tunnel"


@pytest.mark.parametrize("names", [True, False])
def test_socks5_needs_no_engine_and_http_connect_carries_irc(
    tmp_path, site, manager, running, names, monkeypatch
):
    port = free()
    login = [{"username": "me", "password": "p@ss"}]
    running(
        provider(
            tmp_path,
            site,
            inbounds=[
                {"type": "mixed", "listen": "127.0.0.1", "listen_port": port, "users": login}
            ],
        )
    )
    values = {"host": "127.0.0.1", "port": port, "username": "me", "password": "p@ss"}
    for kind in ("socks5", "http"):
        used(manager, kind, **values)
        assert until(lambda: state(manager) == "on")
        assert manager.engine is None
        assert through() == "through the tunnel"
        with net.connect("notify", "9.9.9.9", 6697, 5) as sock:
            sock.sendall(b"GET / HTTP/1.0\r\n\r\n")
            assert b"200" in sock.recv(200)
        manager.remove(manager.snapshot()["connections"][-1]["id"])


def ssh_server(site, port):
    """An SSH server that sends every connection to the site; call the result to stop it."""
    import asyncio

    import asyncssh

    class Server(asyncssh.SSHServer):
        def connection_made(self, conn):
            self.conn = conn

        def begin_auth(self, username):
            return True

        def password_auth_supported(self):
            return True

        def validate_password(self, username, password):
            return (username, password) == ("me", "pw")

        def connection_requested(self, host, wanted, *_):
            return self.conn.forward_connection("127.0.0.1", site)

    loop = asyncio.new_event_loop()
    threading.Thread(target=loop.run_forever, daemon=True).start()

    async def listen():
        key = asyncssh.generate_private_key("ssh-ed25519")
        return await asyncssh.create_server(Server, "127.0.0.1", port, server_host_keys=[key])

    def run(work):
        return asyncio.run_coroutine_threadsafe(work, loop).result(10)

    server = run(listen())

    async def stop():
        server.close()

    return lambda: run(stop())


def test_ssh_carries_the_app_and_refuses_another_server(tmp_path, site, manager):
    port = free()
    body = {"kind": "ssh", "host": "127.0.0.1", "port": port, "username": "me", "password": "pw"}
    with pytest.raises(ValueError, match="does not answer"):
        manager.save(body)
    stop = ssh_server(site, port)
    used(manager, **body)
    assert until(lambda: state(manager) == "on"), "\n".join(manager.engine.lines)
    assert through() == "through the tunnel"
    manager.choose({"all": ""})
    stop()
    stop = ssh_server(site, port)  # the same place, another key: an impostor for all we know
    try:
        identifier = manager.snapshot()["connections"][0]["id"]
        with pytest.raises(ValueError, match="not the one of the first connection"):
            manager.test({"id": identifier})
    finally:
        stop()


def test_the_doors_refuse_other_programs(tmp_path, site, manager, running):
    server, text = wireguard(tmp_path, site, free(socket.SOCK_DGRAM))
    running(server)
    used(manager, "wireguard", config=text)
    assert until(lambda: state(manager) == "on"), "\n".join(manager.engine.lines)
    port = next(iter(manager.engine.ports.values()))
    with pytest.raises(net.httpx.HTTPError):
        net.httpx.get("http://site.test/", proxy=f"socks5h://127.0.0.1:{port}", trust_env=False)
    assert not network.carries(f"socks5h://app:wrong@127.0.0.1:{port}")


def test_the_keys_are_in_no_file_and_no_command_line(tmp_path, site, manager, running):
    server, text = wireguard(tmp_path / ".." / tmp_path.name, site, free(socket.SOCK_DGRAM))
    running(server)
    used(manager, "wireguard", config=text)
    assert until(lambda: state(manager) == "on"), "\n".join(manager.engine.lines)
    key = text.split("PrivateKey = ")[1].split("\n")[0].encode()
    pid = manager.engine.process.pid
    assert key not in open(f"/proc/{pid}/cmdline", "rb").read()
    for path in (tmp_path / "network").rglob("*"):
        assert path.is_dir() or key not in path.read_bytes()


def test_nobody_comes_in_through_the_vpn(tmp_path, site, manager, running):
    """The provider, or another of its customers, reaches nothing of this computer."""
    port, entry = free(socket.SOCK_DGRAM), free()
    server, text = wireguard(tmp_path, site, port)
    server.kill()
    server.wait()
    settings = json.loads((tmp_path / "provider.json").read_text())
    settings["inbounds"] = [{"type": "mixed", "tag": "in", "listen": "127.0.0.1"}]
    settings["inbounds"][0]["listen_port"] = entry
    settings["endpoints"][0]["tag"] = "vpn"
    settings["route"]["rules"].insert(0, {"inbound": "in", "action": "route", "outbound": "vpn"})
    (tmp_path / "provider.json").write_text(json.dumps(settings))
    running(subprocess.Popen([SING_BOX, "run", "-c", str(tmp_path / "provider.json")]))
    used(manager, "wireguard", config=text)
    assert until(lambda: state(manager) == "on"), "\n".join(manager.engine.lines)
    for port in (site, next(iter(manager.engine.ports.values()))):
        with pytest.raises(net.httpx.HTTPError):
            net.httpx.get(
                f"http://10.77.0.2:{port}/", proxy=f"socks5://127.0.0.1:{entry}", timeout=4
            )
    assert through() == "through the tunnel"


def test_the_vpn_of_this_computer_is_used_by_its_name(tmp_path, site, monkeypatch):
    monkeypatch.setenv("TL_SING_BOX", SING_BOX)
    engine = network.Engine(
        [("one", "interface", {"interface": "lo"}, {})], tmp_path / "network", names=True
    )
    try:
        with net.httpx.Client(proxy=engine.door("one"), trust_env=False, timeout=5) as http:
            url = f"http://127.0.0.1:{site}/"
            assert until(lambda: answers(http, url)) == "through the tunnel"
    finally:
        engine.stop()


def answers(http, url):
    try:
        return http.get(url).text
    except net.httpx.HTTPError:
        return ""


@pytest.mark.parametrize("names", [True, False])
@pytest.mark.parametrize(
    ("kind", "values", "secret"),
    [
        ("openconnect", {"host": "vpn.example.org/group", "username": "me", "brand": brand}, "pw")
        for brand in ("anyconnect", "gp", "fortinet", "f5", "pulse", "nc")
    ]
    + [
        ("tailscale", {"exit_node": "100.64.0.9"}, "tskey-auth-x"),
        ("interface", {"interface": "wg0"}, ""),
        ("socks4", {"host": "10.0.0.1", "port": 1080, "username": "me"}, ""),
        ("https", {"host": "proxy.example", "port": 443, "username": "me"}, "pw"),
        ("tor", {}, ""),
    ],
)
def test_the_engine_accepts_the_settings_of_every_kind(tmp_path, kind, values, secret, names):
    place, settings, servers = vpn_config.piece(
        kind, values, {"password": secret}, state=str(tmp_path / "state"), tor="/usr/bin/tor"
    )
    whole = vpn_config.engine_settings(
        [("one", free(), kind, place, settings, servers)], "app", "pw", names=names
    )
    path = tmp_path / "settings.json"
    path.write_text(json.dumps(whole))
    checked = subprocess.run([SING_BOX, "check", "-c", str(path)], capture_output=True, text=True)
    assert checked.returncode == 0, checked.stderr


def test_an_engine_left_by_a_killed_app_is_stopped_at_the_next_start(tmp_path, monkeypatch):
    monkeypatch.setenv("TL_SING_BOX", SING_BOX)
    folder = tmp_path / "network"
    code = (
        "import sys, time; from pathlib import Path; from torrentlinker import network\n"
        "values = {'host': '127.0.0.1', 'port': 9}\n"
        "made = network.Engine([('a', 'socks5', values, {})], Path(sys.argv[1]), names=False)\n"
        "print(made.process.pid, flush=True); time.sleep(60)"
    )
    app = subprocess.Popen([sys.executable, "-c", code, folder], stdout=subprocess.PIPE, text=True)
    left = int(app.stdout.readline())
    app.kill()
    app.wait()
    other = subprocess.Popen(["sleep", "60"])  # a program that got an old engine's number
    (folder / f"engine-{other.pid}.pid").touch()
    try:
        assert network._is_engine(left, folder)
        network.Network(setup_of(tmp_path), folder).close()
        assert until(lambda: not network._is_engine(left, folder))
        assert other.poll() is None and not list(folder.glob("engine-*.pid"))
    finally:
        other.kill()
        other.wait()
