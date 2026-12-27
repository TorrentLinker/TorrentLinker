"""The VPNs and proxies of the settings: what is read from providers' files, which way each
service takes, and what the settings page may see."""

import ast
import json
import os
import socket
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from torrentlinker import net, network, vpn_config
from torrentlinker.config import Settings
from torrentlinker.web.security import ServerSecrets

KEY = "yAnz5TF+lXXJte14tji3zlMNq+hd2rYUIgJBgB3fBmk="
WIREGUARD = f"""[Interface]
PrivateKey = {KEY}
Address = 10.2.0.2/32, fd00::2/128
DNS = 10.2.0.1, search.example
PostUp = touch /tmp/never
MTU = 1420

[Peer]
PublicKey = {KEY}
PresharedKey = {KEY}
AllowedIPs = 0.0.0.0/0, ::/0
Endpoint = [2001:db8::1]:51820
"""
OPENVPN = """client
dev tun
proto udp
remote vpn.example 1195
remote 198.51.100.7 443 tcp-client
remote-random
auth-user-pass
cipher AES-256-CBC
data-ciphers AES-256-GCM:?CHACHA20-POLY1305
auth SHA512
comp-lzo no
key-direction 1
verify-x509-name vpn.example name
up /bin/sh
script-security 2
<ca>
-----BEGIN CERTIFICATE-----
AAAA
-----END CERTIFICATE-----
</ca>
<tls-auth>
0123
</tls-auth>
"""


def make(tmp_path, **settings):
    made = Settings()
    for name, value in settings.items():
        setattr(made, name, value)
    path = tmp_path / "settings.json"
    setup = SimpleNamespace(
        settings=made,
        secrets=ServerSecrets(tmp_path),
        save=lambda: made.save(path),
        lock=threading.RLock(),
    )
    return network.Network(setup, tmp_path / "network")


@pytest.fixture
def quiet(monkeypatch):
    """No look at the internet: the state of each connection is set by the test."""
    monkeypatch.setattr(network, "carries", lambda way: True)
    monkeypatch.setattr(network, "engine_path", lambda: None)


def test_a_wireguard_file_keeps_only_what_describes_the_connection():
    endpoint, servers = vpn_config.wireguard(WIREGUARD)
    assert endpoint["address"] == ["10.2.0.2/32", "fd00::2/128"] and endpoint["mtu"] == 1420
    peer = endpoint["peers"][0]
    assert (peer["address"], peer["port"], peer["pre_shared_key"]) == ("2001:db8::1", 51820, KEY)
    assert peer["allowed_ips"] == ["0.0.0.0/0", "::/0"]
    assert servers == ["10.2.0.1"]
    assert "never" not in json.dumps(endpoint)


def test_an_openvpn_file_keeps_only_what_describes_the_connection():
    found = vpn_config.openvpn(OPENVPN, "me", "pw")
    assert found["servers"] == [
        {"server": "vpn.example", "server_port": 1195, "network": "udp"},
        {"server": "198.51.100.7", "server_port": 443, "network": "tcp"},
    ]
    assert found["data_ciphers"] == ["AES-256-GCM", "CHACHA20-POLY1305", "AES-256-CBC"]
    assert found["tls"]["control_wrap"] == {
        "type": "tls_auth",
        "key": ["0123"],
        "direction": "client",
    }
    assert (found["tls"]["server_name"], found["tls"]["server_name_type"]) == (
        "vpn.example",
        "name",
    )
    assert "/bin/sh" not in json.dumps(found)


@pytest.mark.parametrize(
    ("read", "text"),
    [
        (vpn_config.wireguard, "hello"),
        (vpn_config.wireguard, WIREGUARD.replace("PrivateKey", "Private")),
        (vpn_config.wireguard, WIREGUARD.replace(KEY, "secret-but-wrong", 1)),
        (vpn_config.wireguard, WIREGUARD.replace("MTU = 1420", "Jc = 4")),
        (vpn_config.openvpn, OPENVPN),  # no password given
        (vpn_config.openvpn, "remote x 1194\nca /etc/ca.crt\n"),
        (vpn_config.openvpn, "remote x\ndev tap\n"),
        (vpn_config.link, "https://example.org"),
        (vpn_config.link, "vmess://####"),
        (vpn_config.link, "ss://YWVzLTI1Ni1nY206cHc@1.2.3.4:8388?plugin=obfs"),
    ],
)
def test_an_unusable_file_is_refused_without_quoting_it(read, text):
    with pytest.raises(ValueError) as refused:
        read(text)
    assert "wrong" not in str(refused.value) and "/etc" not in str(refused.value)


def test_every_refusal_has_its_french_sentence():
    page = Path(network.__file__).parent / "web/static/settings/network.js"
    script = page.read_text(encoding="utf-8")
    said = {sentence for _, sentence in network.REASONS} | set(vpn_config._UNSUPPORTED.values())
    said |= {"This proxy does not answer.", "The VPN engine did not start.", network.SILENT}
    for module in (vpn_config, network):
        for node in ast.walk(ast.parse(Path(module.__file__).read_text(encoding="utf-8"))):
            if isinstance(node, ast.Raise) and isinstance(node.exc, ast.Call):
                for value in node.exc.args:
                    if isinstance(value, ast.Constant) and isinstance(value.value, str):
                        said.add(value.value)
    assert len(said) > 40
    assert [sentence for sentence in said if f'"{sentence}": "' not in script] == []


@pytest.mark.parametrize(
    ("host", "local"),
    [
        ("127.0.0.1", True),
        ("192.168.1.5", True),
        ("100.101.102.103", True),
        ("[fd00::1]", True),
        ("nas", True),
        ("nas.local", True),
        ("c411.org", False),
        ("1.1.1.1", False),
    ],
)
def test_what_is_at_home(host, local):
    assert net.is_local(host) is local


def test_each_service_takes_its_way_and_the_home_network_stays_direct():
    net.configure_services({"trackers": "socks5h://a:1", "info": None}, "socks5h://a:1")
    assert net.route("trackers", "c411.org") == "socks5h://a:1"
    assert net.route("trackers", "192.168.1.5") is None
    assert net.route("info", "c411.org") is None
    assert net.route("info", "192.168.1.5", torrent_client=True) is None
    assert net.route("info", "8.8.8.8", torrent_client=True) == "socks5h://a:1"
    assert net.requests_proxies("http://192.168.1.5:8080") == {}


def test_a_client_already_open_follows_a_change_at_once():
    http = net.client(service="trackers", trust_env=False, timeout=5)
    net.configure_services({"trackers": net.BLOCKED})
    kept = net.client(service="trackers", trust_env=False, timeout=5)
    with pytest.raises(httpx.HTTPError):
        kept.get("http://c411.example/")
    with socket.create_server(("127.0.0.1", 0)) as proxy:

        def answer():
            near, _ = proxy.accept()
            with near:
                near.recv(4096)
                near.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok")

        threading.Thread(target=answer, daemon=True).start()
        net.configure_services({"trackers": f"http://127.0.0.1:{proxy.getsockname()[1]}"})
        assert kept.get("http://c411.example/").text == "ok"
    http.close()


def test_the_earlier_proxy_becomes_a_connection_for_the_same_things(tmp_path, quiet):
    settings = Settings()
    settings.proxy.address, settings.proxy.username = "socks5h://10.0.0.9:1080", "me"
    manager = make(tmp_path, proxy=settings.proxy)
    data = manager.snapshot()
    assert [(c["id"], c["kind"], c["host"], c["port"]) for c in data["connections"]] == [
        ("proxy", "socks5", "10.0.0.9", 1080)
    ]
    assert data["all"] == "by" and set(data["by"].values()) == {"proxy"} and data["dns"]
    assert net.route("trackers", "c411.org") == "socks5h://me@10.0.0.9:1080"
    # Torrent Clients went direct with it: they still do, wherever they are.
    assert net.route("info", "8.8.8.8", torrent_client=True) is None
    manager.remove("proxy")
    assert net.route("trackers", "c411.org") == net.BLOCKED  # until another choice is made
    again = network.Network(manager.setup, tmp_path / "network")
    assert again.snapshot()["connections"] == []


def test_the_earlier_proxy_for_torrent_clients_is_kept(tmp_path, quiet):
    settings = Settings()
    settings.proxy.address, settings.proxy.torrent_client = "http://10.0.0.9:3128", True
    manager = make(tmp_path, proxy=settings.proxy)
    assert net.route("info", "192.168.1.5", torrent_client=True) == "http://10.0.0.9:3128"
    data = manager.snapshot()
    manager.choose({**data, "clients": False})
    assert net.route("info", "192.168.1.5", torrent_client=True) is None


def test_secrets_stay_out_of_the_page_and_of_the_settings_file(tmp_path, quiet):
    manager = make(tmp_path)
    data = manager.save({"kind": "wireguard", "name": "Home", "config": WIREGUARD})
    identifier = data["connections"][0]["id"]
    assert data["connections"][0]["secrets"] == ["config"]
    assert data["connections"][0]["server"] == "2001:db8::1"
    assert KEY not in json.dumps(data)
    assert KEY not in (tmp_path / "settings.json").read_text()
    # Renamed without typing the file again: it is kept.
    manager.save({"id": identifier, "kind": "wireguard", "name": "Renamed"})
    assert manager._secret(identifier) == {"config": WIREGUARD}
    manager.remove(identifier)
    assert manager._secret(identifier) == {}


def test_what_cannot_connect_is_blocked_or_direct_as_chosen(tmp_path, quiet):
    manager = make(tmp_path)
    identifier = manager.save({"kind": "wireguard", "config": WIREGUARD})["connections"][0]["id"]
    chosen = manager.choose({"all": identifier})
    assert net.route("trackers", "c411.org") == net.BLOCKED
    manager._look()  # no engine here
    row = manager.snapshot()["connections"][0]
    assert (row["state"], row["reason"]) == ("down", "The VPN engine is not installed here.")
    assert net.route("trackers", "c411.org") == net.BLOCKED
    manager.choose({**chosen, "block": False})
    manager._look()
    assert net.route("trackers", "c411.org") is None
    manager.remove(identifier)
    assert net.route("trackers", "c411.org") == net.BLOCKED  # removed is not a drop
    manager.choose({"all": ""})
    assert net.route("trackers", "c411.org") is None
    manager.close()


def test_a_proxy_is_typed_with_the_choice_for_names(tmp_path, quiet):
    manager = make(tmp_path)
    body = {"kind": "socks5", "host": "proxy.example", "username": "me", "password": "p@:ss"}
    identifier = manager.save(body)["connections"][0]["id"]
    manager.choose({"all": identifier})
    assert net.route("updates", "x.org") == "socks5h://me:p%40%3Ass@proxy.example:1080"
    manager.choose({"all": identifier, "dns": False})
    assert net.route("updates", "x.org") == "socks5://me:p%40%3Ass@proxy.example:1080"
    manager.close()


@pytest.mark.parametrize(
    "body",
    [
        {"kind": "socks5", "host": "http://proxy"},
        {"kind": "socks5", "host": "proxy", "port": 70000},
        {"kind": "carrier-pigeon"},
        {"kind": "tailscale", "password": "key"},
        {"kind": "interface", "interface": "eth0; reboot"},
        {"id": "../../etc", "kind": "socks5", "host": "proxy"},
        {"kind": "wireguard", "config": "x" * 300_000},
    ],
)
def test_a_wrong_entry_is_refused_before_anything_is_kept(tmp_path, quiet, body):
    manager = make(tmp_path)
    with pytest.raises(ValueError):
        manager.save(body)
    assert manager.snapshot()["connections"] == []


def test_the_relay_opens_the_window_connections_by_the_chosen_way(monkeypatch):
    asked = []
    with socket.create_server(("127.0.0.1", 0)) as site:

        def connect(service, host, port, timeout):
            asked.append((service, host, port))
            return socket.create_connection(site.getsockname(), timeout=timeout)

        def echo():
            far, _ = site.accept()
            with far:
                far.sendall(far.recv(100).upper())

        monkeypatch.setattr(net, "connect", connect)
        threading.Thread(target=echo, daemon=True).start()
        relay = net.Relay("trackers")
        with socket.create_connection(("127.0.0.1", relay.port), timeout=5) as near:
            near.sendall(b"CONNECT c411.org:443 HTTP/1.1\r\nHost: c411.org:443\r\n\r\n")
            assert near.recv(100).startswith(b"HTTP/1.1 200")
            near.sendall(b"hello")
            assert near.recv(100) == b"HELLO"
        relay.close()
    assert asked == [("trackers", "c411.org", 443)]


def test_only_the_owner_changes_it_and_other_settings_leave_the_ways_alone(tmp_path, quiet):
    from fastapi.testclient import TestClient

    from torrentlinker.web.app import create_app

    with TestClient(create_app(tmp_path, password="test-password-long")) as browser:
        browser.headers["X-TorrentLinker"] = "1"
        assert browser.get("/api/network").status_code == 401
        assert browser.post("/api/network/choose", json={}).status_code == 401
        browser.post("/api/login", json={"password": "test-password-long"})
        body = {"kind": "http", "host": "proxy.example", "port": "3128", "password": "private-pw"}
        saved = browser.post("/api/network/save", json={**body, "username": "me"})
        assert saved.status_code == 200, saved.text
        assert "private-pw" not in saved.text
        assert "private-pw" not in (tmp_path / "settings.json").read_text()
        identifier = saved.json()["connections"][0]["id"]
        assert browser.post("/api/network/choose", json={"all": identifier}).status_code == 200
        way = net.route("trackers", "c411.org")
        assert way == "http://me:private-pw@proxy.example:3128"
        general = browser.get("/api/settings").json()["general"]
        answer = browser.post(
            "/api/settings/general", json={"value": {**general, "theme": "light"}}
        )
        assert answer.status_code == 200, answer.text
        assert net.route("trackers", "c411.org") == way
        assert browser.get("/api/network").json()["all"] == identifier
        refused = browser.post("/api/network/choose", json={"all": "gone"})
        assert refused.status_code == 400
        assert browser.post("/api/network/other", json={}).status_code in (400, 404, 422)

    # After a restart too: forgotten, everything would go out directly without a word.
    with TestClient(create_app(tmp_path, password="test-password-long")) as browser:
        assert net.route("trackers", "c411.org") == way
        browser.headers["X-TorrentLinker"] = "1"
        browser.post("/api/login", json={"password": "test-password-long"})
        assert browser.get("/api/network").json()["all"] == identifier


def test_tor_is_never_for_the_whole_app(tmp_path, quiet, monkeypatch):
    monkeypatch.setattr(network, "tor_path", lambda: "/usr/bin/tor")
    manager = make(tmp_path)
    identifier = manager.save({"kind": "tor"})["connections"][0]["id"]
    with pytest.raises(ValueError):
        manager.choose({"all": identifier})
    data = manager.choose({"all": "by", "by": {"info": identifier}})
    assert data["by"]["info"] == identifier and data["by"]["trackers"] == ""
    manager.close()


@pytest.mark.parametrize("found", [["10.0.0.5"], ["93.184.215.14", "192.168.1.1"], []])
def test_the_assistant_never_reaches_a_private_address_by_the_vpn_either(monkeypatch, found):
    from torrentlinker.assistant.research import PublicTransport

    net.configure_services({"assistant": "socks5h://127.0.0.1:1"})
    answer = {"Answer": [{"type": 5, "data": "alias."}, *({"type": 1, "data": a} for a in found)]}
    asked = []

    class Resolver:
        def __init__(self, **options):
            asked.append(options["proxy"])

        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def get(self, url, **_):
            return httpx.Response(200, json=answer, request=httpx.Request("GET", url))

    monkeypatch.setattr(net.httpx, "Client", Resolver)
    monkeypatch.setattr(net.socket, "getaddrinfo", lambda *a, **k: pytest.fail("asked outside"))
    monkeypatch.setattr(net, "transport", lambda *a, **k: pytest.fail("connected"))
    with pytest.raises(ValueError, match="public Internet"):
        PublicTransport().handle_request(httpx.Request("GET", "https://inside.example/"))
    assert asked == ["socks5h://127.0.0.1:1"]


@pytest.mark.skipif(sys.platform != "linux", reason="reads /proc")
def test_what_a_crashed_engine_leaves_running_is_stopped(tmp_path, monkeypatch):
    """Tor is started by the engine: left alone, it would keep its folder from the next one."""
    left = tmp_path / "left"
    engine = tmp_path / "engine"
    engine.write_text(f"#!/bin/sh\ncat >/dev/null\nsleep 60 &\necho $! > {left}\nwait\n")
    engine.chmod(0o755)
    monkeypatch.setenv("TL_SING_BOX", str(engine))
    monkeypatch.setattr(network, "tor_path", lambda: "/usr/bin/tor")
    started = network.Engine([("one", "tor", {}, {})], tmp_path / "network", names=True)
    end = time.monotonic() + 10
    while not (left.exists() and left.read_text().strip()) and time.monotonic() < end:
        time.sleep(0.02)
    helper = int(left.read_text())
    started.process.kill()
    started.process.wait()
    os.kill(helper, 0)  # still there
    started.stop()

    def gone():
        try:
            return Path(f"/proc/{helper}/stat").read_text().split()[2] == "Z"
        except OSError:
            return True

    while not gone() and time.monotonic() < end:
        time.sleep(0.02)
    assert gone()
