"""What a VPN or proxy connection of the settings means to sing-box, the engine that opens it.

Providers' files (.conf, .ovpn) and sharing links are read here: only options that describe the
connection are kept, and none that would run a program or read another file. A file that needs
something unsupported is refused with a sentence for the owner, never with a line of the file.
"""

from __future__ import annotations

import base64
import binascii
import ipaddress
import json
import re
import shlex
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

# Proxies the app speaks by itself; every other kind needs the engine.
NATIVE = {"socks5": "socks5", "http": "http", "https": "https"}
BRANDS = ("anyconnect", "gp", "fortinet", "f5", "pulse", "nc")
ENGINE = (
    "wireguard",
    "openvpn",
    "openconnect",
    "tailscale",
    "interface",
    "socks4",
    "ssh",
    "link",
    "tor",
)
KINDS = (*NATIVE, *ENGINE)
# Tunnels carry addresses, not names: the engine looks names up itself, through them.
TUNNELS = ("wireguard", "openvpn", "openconnect", "tailscale", "interface")
PUBLIC_DNS = "9.9.9.9"  # asked through the tunnel, when the provider names no server
HOST = re.compile(r"(?=.{1,253}$)[A-Za-z0-9_](?:[A-Za-z0-9_.-]*[A-Za-z0-9_])?")
KEY = re.compile(r"[A-Za-z0-9+/]{43}=")
INTERFACE = re.compile(r"[A-Za-z0-9_.:@-]{1,32}")


def host_name(value: str) -> str:
    """A host name or address as the engine takes it, without the brackets of IPv6."""
    value = value.strip().strip("[]")
    try:
        return str(ipaddress.ip_address(value))
    except ValueError:
        pass
    if not HOST.fullmatch(value):
        raise ValueError("Check the address: a name or an IP address only.")
    return value


def port_number(value: Any, default: int | None = None) -> int:
    if value in (None, "") and default is not None:
        return default
    try:
        port = int(value)
    except (TypeError, ValueError):
        port = 0
    if not 1 <= port <= 65535:
        raise ValueError("Check the port: a number from 1 to 65535.")
    return port


def _split(address: str, default: int | None = None) -> tuple[str, int]:
    match = re.fullmatch(r"\[([^\]]+)\](?::(\d+))?|([^:]+)(?::(\d+))?", address.strip())
    if not match:
        raise ValueError("The server address in this file is not valid.")
    return host_name(match[1] or match[3]), port_number(match[2] or match[4], default)


# --- WireGuard ---


def wireguard(text: str) -> tuple[dict[str, Any], list[str]]:
    """The endpoint and the DNS servers of a WireGuard .conf."""
    here: dict[str, str] = {}
    peers: list[dict[str, str]] = []
    section: dict[str, str] | None = None
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].split(";", 1)[0].strip()
        if not line:
            continue
        if line.startswith("["):
            name = line.strip("[] ").lower()
            if name == "peer":
                peers.append(section := {})
            else:
                section = here if name == "interface" else {}
            continue
        key, equals, value = line.partition("=")
        if section is None or not equals:
            raise ValueError("This is not a WireGuard file (.conf).")
        key, value = key.strip().lower(), value.strip()
        section[key] = f"{section[key]},{value}" if key in section else value
    if not here.get("privatekey") or not peers:
        raise ValueError("This is not a complete WireGuard file: a key or the server is missing.")
    if {"jc", "jmin", "s1", "h1"} & here.keys():
        raise ValueError("This is an AmneziaWG file. Ask your provider for a WireGuard one.")

    def key_of(values: dict[str, str], name: str) -> str:
        value = values.get(name, "")
        if not KEY.fullmatch(value):
            raise ValueError("A key in this WireGuard file is not valid.")
        return value

    def networks(value: str) -> list[str]:
        try:
            return [str(ipaddress.ip_interface(x.strip())) for x in value.split(",") if x.strip()]
        except ValueError:
            raise ValueError("An address in this WireGuard file is not valid.") from None

    addresses = networks(here.get("address", ""))
    if not addresses:
        raise ValueError("This WireGuard file gives no address (Address).")
    endpoint: dict[str, Any] = {
        "type": "wireguard",
        "address": addresses,
        "private_key": key_of(here, "privatekey"),
        "peers": [],
    }
    if here.get("mtu"):
        endpoint["mtu"] = max(576, min(9000, int(here["mtu"]) if here["mtu"].isdigit() else 1408))
    for values in peers:
        if not values.get("endpoint"):
            raise ValueError("This WireGuard file does not name its server (Endpoint).")
        host, port = _split(values["endpoint"], 51820)
        peer: dict[str, Any] = {
            "address": host,
            "port": port,
            "public_key": key_of(values, "publickey"),
            "allowed_ips": networks(values.get("allowedips", "0.0.0.0/0, ::/0")),
        }
        if values.get("presharedkey"):
            peer["pre_shared_key"] = key_of(values, "presharedkey")
        # Kept alive even when nothing leaves, so that members can reach us at any time.
        alive = values.get("persistentkeepalive", "")
        peer["persistent_keepalive_interval"] = int(alive) if alive.isdigit() else 25
        endpoint["peers"].append(peer)
    servers = []
    for item in here.get("dns", "").split(","):
        try:
            servers.append(str(ipaddress.ip_address(item.strip())))
        except ValueError:
            continue  # a search domain
    return endpoint, servers


# --- OpenVPN ---

_INLINE = ("ca", "cert", "key", "tls-auth", "tls-crypt", "tls-crypt-v2", "secret", "extra-certs")
_UNSUPPORTED = {
    "pkcs12": "This OpenVPN file needs a .p12 certificate, which is not supported.",
    "pkcs11-id": "This OpenVPN file needs a security key, which is not supported.",
    "secret": "This OpenVPN file uses a shared key instead of certificates: not supported.",
    "http-proxy": "This OpenVPN file goes through another proxy, which is not supported.",
    "socks-proxy": "This OpenVPN file goes through another proxy, which is not supported.",
}


def _openvpn_options(text: str) -> tuple[list[list[str]], dict[str, str]]:
    options: list[list[str]] = []
    blocks: dict[str, str] = {}
    inside = ""
    body: list[str] = []
    for raw in text.splitlines():
        line = raw.strip()
        if inside:
            if line.lower() == f"</{inside}>":
                blocks[inside], inside, body = "\n".join(body), "", []
            else:
                body.append(line)
            continue
        if match := re.fullmatch(r"<([a-z0-9-]+)>", line.lower()):
            inside = match[1]
            continue
        if not line or line[0] in "#;":
            continue
        try:
            words = shlex.split(line, comments=True, posix=True)
        except ValueError:
            raise ValueError("A line of this OpenVPN file could not be read.") from None
        if words:
            options.append([words[0].lower().removeprefix("--"), *words[1:]])
    if inside == "connection" or "connection" in blocks:
        raise ValueError("This OpenVPN file uses <connection> blocks, which are not supported.")
    if inside:
        raise ValueError("This OpenVPN file is cut short.")
    return options, blocks


def openvpn(text: str, username: str = "", password: str = "") -> dict[str, Any]:
    """The endpoint of a client .ovpn. Options that run a program are left out."""
    options, blocks = _openvpn_options(text)
    first: dict[str, list[str]] = {}
    for name, *values in options:
        first.setdefault(name, values)
    if first.get("dev", ["tun"])[:1] and first.get("dev", ["tun"])[0].startswith("tap"):
        raise ValueError("This OpenVPN file uses a network bridge (tap), which is not supported.")
    for name, reason in _UNSUPPORTED.items():
        if name in first or name in blocks:
            raise ValueError(reason)
    for name in _INLINE:
        if name in first and name not in blocks and first[name][:1] != ["[inline]"]:
            raise ValueError(
                "This OpenVPN file refers to another file (certificate or key). "
                "Ask your provider for a single file that contains everything."
            )

    def lines(name: str) -> list[str]:
        return blocks[name].splitlines()

    def network(word: str) -> str:
        return "tcp" if word.lower().startswith("tcp") else "udp"

    port = port_number((first.get("port") or first.get("rport") or [""])[0], 1194)
    default = network((first.get("proto") or ["udp"])[0])
    servers = []
    for name, *values in options:
        if name == "remote" and values:
            servers.append(
                {
                    "server": host_name(values[0]),
                    "server_port": port_number(values[1] if len(values) > 1 else None, port),
                    "network": network(values[2]) if len(values) > 2 else default,
                }
            )
    if not servers:
        raise ValueError("This OpenVPN file does not name its server (remote).")
    if "ca" not in blocks and "peer-fingerprint" not in blocks and "peer-fingerprint" not in first:
        raise ValueError("This OpenVPN file has no certificate authority (ca).")
    if "auth-user-pass" in first and not (username and password):
        raise ValueError("This VPN asks for a username and a password.")
    tls: dict[str, Any] = {}
    if "ca" in blocks:
        tls["certificate"] = lines("ca")
    prints = [*first.get("peer-fingerprint", []), *blocks.get("peer-fingerprint", "").split()]
    if prints:
        tls["peer_fingerprint"] = [x.replace(":", "").lower() for x in prints]
    if "cert" in blocks and "key" in blocks:
        # The text openssl puts above a certificate is not part of it.
        certificate = blocks["cert"]
        start = certificate.find("-----BEGIN")
        tls["client_certificate"] = certificate[max(start, 0) :].splitlines()
        tls["client_key"] = lines("key")
    for name in ("tls-crypt-v2", "tls-crypt", "tls-auth"):
        if name in blocks:
            wrap: dict[str, Any] = {"type": name.replace("-", "_"), "key": lines(name)}
            direction = (first.get("key-direction") or first.get("tls-auth", [])[1:] or [""])[0]
            if name == "tls-auth" and direction in ("0", "1"):
                wrap["direction"] = "client" if direction == "1" else "server"
            tls["control_wrap"] = wrap
            break
    if named := first.get("verify-x509-name"):
        tls["server_name"] = named[0]
        kind = named[1] if len(named) > 1 else "subject"
        tls["server_name_type"] = kind if kind in ("name", "name-prefix", "subject") else "name"
    if "remote-cert-tls" not in first:
        # OpenVPN itself checks nothing then; many providers' certificates have no purpose.
        tls["remote_certificate_tls"] = "none"
    if minimum := first.get("tls-version-min"):
        if minimum[0] in ("1.0", "1.1", "1.2", "1.3"):
            tls["version_min"] = minimum[0]
    if suites := first.get("tls-cipher"):
        tls["cipher"] = suites[0]
    endpoint: dict[str, Any] = {"type": "openvpn-client", "servers": servers, "tls": tls}
    if "remote-random" in first:
        endpoint["remote_random"] = True
    if username:
        endpoint["username"], endpoint["password"] = username, password
    ciphers = (first.get("data-ciphers") or first.get("ncp-ciphers") or [""])[0]
    allowed = [x.lstrip("?").upper() for x in ciphers.split(":") if x and x != "DEFAULT"]
    old = (first.get("cipher") or [""])[0].upper()
    if old and old not in allowed:
        allowed = [*(allowed or ["AES-256-GCM", "AES-128-GCM", "CHACHA20-POLY1305"]), old]
    if allowed:
        endpoint["data_ciphers"] = list(dict.fromkeys(allowed))
    if fallback := (first.get("data-ciphers-fallback") or [old])[0]:
        endpoint["data_ciphers_fallback"] = fallback.upper()
    if first.get("auth"):
        endpoint["auth"] = first["auth"][0].upper()
    if "comp-lzo" in first:
        endpoint["compression_lzo"] = (first["comp-lzo"] or ["adaptive"])[0]
        endpoint["allow_compression"] = "asym"
    if "compress" in first:
        endpoint["compression"] = (first["compress"] or ["stub"])[0]
        endpoint["allow_compression"] = "asym"
    for name, field in (("tun-mtu", "mtu"), ("fragment", "fragment")):
        if (value := (first.get(name) or [""])[0]).isdigit():
            endpoint[field] = int(value)
    if (value := (first.get("mssfix") or [""])[0]).isdigit():
        endpoint["mss_fix" if int(value) else "mss_fix_disabled"] = int(value) or True
    return endpoint


# --- Sharing links ---


def _decoded(text: str) -> str:
    text = text.strip()
    try:
        return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4)).decode()
    except (binascii.Error, ValueError):
        raise ValueError("This link could not be read. Copy it again, whole.") from None


def _tls(options: dict[str, str], host: str, *, quic: bool = False) -> dict[str, Any]:
    tls: dict[str, Any] = {
        "enabled": True,
        "server_name": options.get("sni") or options.get("peer") or options.get("host") or host,
    }
    if options.get("insecure", options.get("allowInsecure", options.get("allow_insecure"))) in (
        "1",
        "true",
    ):
        tls["insecure"] = True
    if options.get("alpn"):
        tls["alpn"] = options["alpn"].split(",")
    if quic:
        return tls
    if options.get("security") == "reality":
        tls["reality"] = {
            "enabled": True,
            "public_key": options.get("pbk", ""),
            "short_id": options.get("sid", ""),
        }
    if options.get("fp") or options.get("security") == "reality":
        tls["utls"] = {"enabled": True, "fingerprint": options.get("fp") or "chrome"}
    return tls


def _transport(kind: str, options: dict[str, str]) -> dict[str, Any] | None:
    path, host = options.get("path") or "/", options.get("host", "")
    if kind in ("", "tcp", "raw"):
        if options.get("headerType", "none") not in ("", "none"):
            raise ValueError("This link disguises its traffic in a way that is not supported.")
        return None
    if kind == "ws":
        transport: dict[str, Any] = {"type": "ws"}
        path, _, early = path.partition("?ed=")
        if early.isdigit():
            transport.update(
                max_early_data=int(early), early_data_header_name="Sec-WebSocket-Protocol"
            )
        transport["path"] = path
        if host:
            transport["headers"] = {"Host": host}
        return transport
    if kind == "grpc":
        return {
            "type": "grpc",
            "service_name": options.get("serviceName") or options.get("path", ""),
        }
    if kind in ("h2", "http"):
        return {"type": "http", "path": path, **({"host": host.split(",")} if host else {})}
    if kind == "httpupgrade":
        return {"type": "httpupgrade", "path": path, **({"host": host} if host else {})}
    raise ValueError("This link uses a transport that is not supported.")


def link(text: str) -> tuple[dict[str, Any], str]:
    """The outbound of a sharing link, and the name it gives itself."""
    text = "".join(text.split())
    scheme, _, rest = text.partition("://")
    scheme = {"hy2": "hysteria2"}.get(scheme.lower(), scheme.lower())
    if scheme == "vmess":
        try:
            data = json.loads(_decoded(rest))
            values = {k: str(v) for k, v in data.items()}
        except (ValueError, AttributeError):
            raise ValueError("This link could not be read. Copy it again, whole.") from None
        host = host_name(values.get("add", ""))
        found: dict[str, Any] = {
            "type": "vmess",
            "server": host,
            "server_port": port_number(values.get("port")),
            "uuid": values.get("id", ""),
            "security": values.get("scy") or "auto",
            "alter_id": int(values["aid"]) if values.get("aid", "").isdigit() else 0,
        }
        if values.get("tls") == "tls":
            found["tls"] = _tls(values, host)
        # In these links "type" is the disguise, and "net" the transport.
        options = {**values, "headerType": values.get("type", "")}
        if transport := _transport(values.get("net", ""), options):
            found["transport"] = transport
        return found, values.get("ps", "")
    if scheme not in ("ss", "vless", "trojan", "hysteria2", "tuic"):
        raise ValueError(
            "This link is not one the app knows: ss, vless, vmess, trojan, hysteria2 or tuic."
        )
    name = unquote(rest.partition("#")[2])
    if scheme == "ss" and "@" not in rest:  # the old form: everything encoded together
        rest = _decoded(rest.partition("#")[0].partition("?")[0])
    try:
        parts = urlsplit(f"{scheme}://{rest}")
        host, port = host_name(parts.hostname or ""), port_number(parts.port, 443)
    except ValueError as error:
        raise ValueError("The server in this link is not valid.") from error
    options = {k: v[-1] for k, v in parse_qs(parts.query, keep_blank_values=True).items()}
    user, password = unquote(parts.username or ""), unquote(parts.password or "")
    found = {"type": scheme, "server": host, "server_port": port}
    if scheme == "ss":
        if options.get("plugin"):
            raise ValueError("This link needs a Shadowsocks plugin, which is not supported.")
        if not password:
            user, _, password = _decoded(user).partition(":")
        found.update(type="shadowsocks", method=user, password=password)
        return found, name
    if scheme == "vless":
        if options.get("encryption", "none") not in ("", "none"):
            raise ValueError("This link uses an encryption that is not supported.")
        found["uuid"] = user
        if options.get("flow"):
            found["flow"] = options["flow"]
        if options.get("security") in ("tls", "reality"):
            found["tls"] = _tls(options, host)
    elif scheme == "trojan":
        found.update(password=user, tls=_tls(options, host))
    elif scheme == "hysteria2":
        if options.get("pinSHA256"):
            raise ValueError("This link pins a certificate, which is not supported.")
        found.update(password=f"{user}:{password}" if password else user)
        found["tls"] = _tls({**options, "host": ""}, host, quic=True)
        if options.get("obfs"):
            found["obfs"] = {"type": options["obfs"], "password": options.get("obfs-password", "")}
        return found, name
    else:
        found.update(uuid=user, password=password)
        found["tls"] = _tls({"alpn": "h3", **options}, host, quic=True)
        for name_, field in (
            ("congestion_control", "congestion_control"),
            ("udp_relay_mode", "udp_relay_mode"),
        ):
            if options.get(name_):
                found[field] = options[name_]
        return found, name
    if transport := _transport(options.get("type", ""), options):
        found["transport"] = transport
    return found, name


# --- The engine's settings ---


def described(kind: str, values: dict[str, Any], secret: dict[str, str]) -> str:
    """The server of a connection, for the owner's eyes; "" when there is none to name."""
    if kind == "wireguard":
        peer = wireguard(secret.get("config", ""))[0]["peers"][0]
        return str(peer["address"])
    if kind == "openvpn":
        found = openvpn(secret.get("config", ""), "x", "x")
        return str(found["servers"][0]["server"])
    if kind == "link":
        return str(link(secret.get("link", ""))[0]["server"])
    if kind == "interface":
        return str(values.get("interface", ""))
    if kind == "tailscale":
        return str(values.get("exit_node", ""))
    if kind == "tor":
        return ""
    port = f":{values['port']}" if values.get("port") else ""
    return f"{values.get('host', '')}{port}"


def piece(
    kind: str, values: dict[str, Any], secret: dict[str, str], *, state: str, tor: str | None
) -> tuple[str, dict[str, Any], list[dict[str, Any]]]:
    """How the engine opens a connection: "endpoints" or "outbounds", its settings, and the DNS
    servers names are asked to through it. `state`: a folder of its own to keep an identity in."""
    if kind == "wireguard":
        endpoint, servers = wireguard(secret.get("config", ""))
        return "endpoints", endpoint, [{"type": "udp", "server": s} for s in servers[:2]]
    if kind == "openvpn":
        return (
            "endpoints",
            openvpn(
                secret.get("config", ""), values.get("username", ""), secret.get("password", "")
            ),
            [{"type": "openvpn", "accept_default_resolvers": True}],
        )
    if kind == "openconnect":
        brand = values.get("brand") or "anyconnect"
        if brand not in BRANDS:
            raise ValueError("Unknown company VPN.")
        server = str(values.get("host", "")).strip().removeprefix("https://").rstrip("/")
        host_name(re.split(r"[:/]", server)[0])
        endpoint = {
            "type": "openconnect",
            "server": server,
            "flavor": brand,
            "username": values.get("username", ""),
            "password": secret.get("password", ""),
            # A sign-in page in a browser cannot be answered from here: fail, and say so.
            "external_auth_disabled": True,
        }
        return (
            "endpoints",
            endpoint,
            [{"type": "openconnect", "accept_default_resolvers": True}],
        )
    if kind == "tailscale":
        if not values.get("exit_node"):
            raise ValueError("Tailscale needs an exit node: the machine the traffic leaves from.")
        endpoint = {
            "type": "tailscale",
            "state_directory": state,
            "auth_key": secret.get("password", ""),
            "hostname": "torrentlinker",
            "exit_node": str(values["exit_node"]).strip(),
            "accept_routes": False,
        }
        return "endpoints", endpoint, [{"type": "udp", "server": PUBLIC_DNS}]
    if kind == "interface":
        name = str(values.get("interface", ""))
        if not INTERFACE.fullmatch(name):
            raise ValueError("Choose the network of the VPN.")
        return (
            "outbounds",
            {"type": "direct", "bind_interface": name},
            [{"type": "udp", "server": PUBLIC_DNS}],
        )
    if kind == "link":
        return "outbounds", link(secret.get("link", ""))[0], []
    if kind == "tor":
        if not tor:
            raise ValueError("Tor is not installed here.")
        return (
            "outbounds",
            {"type": "tor", "executable_path": tor, "data_directory": state},
            [],
        )
    at: dict[str, Any] = {
        "server": host_name(str(values.get("host", ""))),
        "server_port": port_number(values.get("port"), 22 if kind == "ssh" else 1080),
    }
    if kind == "ssh":
        outbound = {"type": "ssh", **at, "user": values.get("username") or "root"}
        known = str(values.get("host_key", ""))
        if not known:  # never a server nobody has recognised
            raise ValueError("This SSH server does not answer. Check its address and port.")
        outbound.update(host_key=[known], host_key_algorithms=[known.split()[0]])
        if secret.get("key"):
            outbound["private_key"] = secret["key"].splitlines()
            if secret.get("password"):
                outbound["private_key_passphrase"] = secret["password"]
        else:
            outbound["password"] = secret.get("password", "")
        return "outbounds", outbound, []
    if kind == "socks4":
        # 4a sends the name to the proxy; version 4 alone would have us look it up.
        return (
            "outbounds",
            {
                "type": "socks",
                "version": "4a",
                **at,
                "username": values.get("username", ""),
                "network": "tcp",
            },
            [],
        )
    if kind in NATIVE:  # only when the engine is asked to carry it
        outbound = {
            "type": "socks" if kind == "socks5" else "http",
            **at,
            "username": values.get("username", ""),
            "password": secret.get("password", ""),
        }
        if kind == "https":
            outbound["tls"] = {"enabled": True, "server_name": at["server"]}
        return "outbounds", outbound, []
    raise ValueError("Unknown kind of connection.")


def engine_settings(
    pieces: list[tuple[str, int, str, str, dict[str, Any], list[dict[str, Any]]]],
    user: str,
    password: str,
    *,
    names: bool,
) -> dict[str, Any]:
    """sing-box's settings for these connections: (id, port, kind, place, settings, dns).

    Each has its own door on this computer, closed by a password, and a door leads to its
    connection or nowhere: no rule sends anything out directly."""
    result: dict[str, Any] = {
        "log": {"level": "warn", "timestamp": False},
        "dns": {"servers": [{"type": "local", "tag": "here"}], "final": "here"},
        "inbounds": [],
        "endpoints": [],
        "outbounds": [],
        "route": {"rules": [], "default_domain_resolver": "here"},
    }
    rules = result["route"]["rules"]
    for identifier, port, kind, place, settings, servers in pieces:
        door, way, ask = f"door-{identifier}", f"way-{identifier}", f"names-{identifier}"
        result["inbounds"].append(
            {
                "type": "mixed",
                "tag": door,
                "listen": "127.0.0.1",
                "listen_port": port,
                "users": [{"username": user, "password": password}],
            }
        )
        result[place].append({"tag": way, **settings})
        if kind in TUNNELS:
            resolve: dict[str, Any] = {"inbound": door, "action": "resolve", "server": "here"}
            if names:
                dns = dict((servers or [{"type": "udp", "server": PUBLIC_DNS}])[0], tag=ask)
                dns["endpoint" if dns["type"] in ("openvpn", "openconnect") else "detour"] = way
                result["dns"]["servers"].append(dns)
                resolve["server"] = ask
            six = any(":" in a for a in settings.get("address", []))
            resolve["strategy"] = "prefer_ipv4" if six else "ipv4_only"
            rules.append(resolve)
        elif not names:
            rules.append({"inbound": door, "action": "resolve", "server": "here"})
        rules.append({"inbound": door, "action": "route", "outbound": way})
    rules.append({"action": "reject"})
    return result
