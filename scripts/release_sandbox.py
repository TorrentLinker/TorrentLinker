"""The release sandbox (#300, plan beta.52 section 3): the release candidate runs as a
TorrentLinker container on an internal Docker network beside Transmission, a second Transmission
holding generated test media, opentracker and a local Torznab indexer serving real `.torrent`
files for that media. It extends the #292 sandbox (`scripts/arr_sandbox.py`).

    python scripts/release_sandbox.py up [--build]    # networks, image, containers; waits for each
    python scripts/release_sandbox.py seed            # media, torrents, indexer catalogue, seeder
    python scripts/release_sandbox.py seed-sonarr     # two monitored series in separate TV roots
    python scripts/release_sandbox.py env             # the TL_REL_* variables, one per line
    python scripts/release_sandbox.py down            # removes the tlrel-* containers + networks

Everything lives under build/release-beta52/ (override with
`--base`). Containers are named tlrel-<role>, carry the label tl.throwaway=release-beta52, sit on
the internal network tl-release-net and publish no port: the host reaches each one by its IP.
`down` removes only containers carrying that label and the network carrying it, and keeps logs
(saved under evidence/logs) and data. Nothing here touches any other container, network or
volume, nor the owner's clients.

Metadata (#301): `tlrel-proxy` (Squid) sits on the internal network and on `tl-release-egress`,
the only network with internet access, which no other container joins. It allows the keyless
services of PROXY_ALLOWED and the sandbox's own names, refuses and logs everything else.
`tlrel-catalogue` answers `api.themoviedb.org` and `image.tmdb.org` through network aliases over
HTTPS; its certificate comes from a sandbox CA that only the TorrentLinker container trusts
(SSL_CERT_FILE names a bundle of certifi plus that CA). TorrentLinker's own proxy setting is
pointed at `tlrel-proxy` through the app's Settings API by tests/test_release_live.py.
"""

from __future__ import annotations

import base64
import datetime
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))

import release_media  # noqa: E402

BASE = Path(__file__).resolve().parents[1] / "build" / "release-beta52"
NETWORK = "tl-release-net"
EGRESS_SUBNET = "10.77.250.0/24"  # fixed: Docker's default address pools are used up on this host
EGRESS = "tl-release-egress"  # the only network with internet access; only the proxy joins it
LABEL = "tl.throwaway=release-beta52"
PREFIX = "tlrel-"
IMAGE = "torrentlinker:sandbox-beta52"
TRANSMISSION = "lscr.io/linuxserver/transmission:4.1.3"
QBITTORRENT = "qbittorrentofficial/qbittorrent-nox:5.3.0-2"  # add stopped, #328
# Before 5.0 the preference is `start_paused_enabled` (#43): a second, older qBittorrent.
QBITTORRENT_46 = "qbittorrentofficial/qbittorrent-nox:4.6.7-1"
DELUGE = "lscr.io/linuxserver/deluge:2.2.0"
SABNZBD = "lscr.io/linuxserver/sabnzbd:latest"
TRACKER_IMAGE = "lednerb/opentracker-docker:latest"
ERGO_DIGEST = "sha256:72db5b93b437ea0512fb79d9d4d035f0916ccba07ed736dec19e8d5b5a73f972"
ERGO = f"ghcr.io/ergochat/ergo@{ERGO_DIGEST}"
NTFY = "binwiederhier/ntfy@sha256:921f9adcb8687d2e72904519b572f7dafdcba51fc37984d0df5466c88ec15559"
GOTIFY = "gotify/server@sha256:0d136716127ca81f2ffd451b9aaf98c3e9e335e50c0c16d5a49180b5a40468eb"
PYTHON = "python:3.12-slim"
SQUID = "ubuntu/squid:latest"
# What the proxy lets through to the internet: keyless, read-only services (plan section 3.1).
# `.archive.org` is where Cover Art Archive redirects its images.
PROXY_ALLOWED = (
    "musicbrainz.org",
    "coverartarchive.org",
    ".archive.org",
    "openlibrary.org",
    "covers.openlibrary.org",
    "www.podnapisi.net",
    "api.gestdown.info",
    # Whisparr's own metadata server (keyless): a real Whisparr fetches its scene ids there (#47).
    "api.whisparr.com",
)
CATALOGUE_HOSTS = ("api.themoviedb.org", "image.tmdb.org")  # the catalogue's network aliases
SUBTITLE_HOSTS = (
    "api.opensubtitles.com",
    "files.opensubtitles.example",
    "api.subdl.com",
    "dl.subdl.com",
)
OTHER_APP_HOSTS = (
    "musicbrainz.org",
    "coverartarchive.org",
    "comicvine.gamespot.com",
    "api.theporndb.net",
    "stashdb.org",
    "api.whisparr.com",
)
# Names that must resolve to a container of the sandbox: the proxy refuses them otherwise, so an
# absent catalogue can never send TorrentLinker to the real service.
PROXY_INTERNAL = (*CATALOGUE_HOSTS, "tlrel-indexer")
PROXY_PORT = 3128
PASSWORD = "release-sandbox-password"  # the throwaway web password of the sandbox TorrentLinker
INDEXER_KEY = "sandbox-key"
# Start order: the tracker first, so the seeder's first announce is answered.
ROLES = (
    "tracker",
    "seeder",
    "transmission",
    "qbittorrent",
    "qbittorrent46",
    "deluge",
    "radarr",
    "sonarr",
    "indexer",
    "catalogue",
    "proxy",
    "tl",
)
ROOT = Path(__file__).resolve().parents[1]

TRANSMISSION_SETTINGS = {
    "download-dir": "/downloads/complete",
    "incomplete-dir-enabled": False,
    "rename-partial-files": False,
    "rpc-authentication-required": False,
    "rpc-host-whitelist-enabled": False,
    "rpc-whitelist-enabled": False,
    "dht-enabled": False,
    "lpd-enabled": False,
    "pex-enabled": False,
    "port-forwarding-enabled": False,
    "ratio-limit-enabled": False,
    "idle-seeding-limit-enabled": False,
    "peer-port": 51413,
    "peer-port-random-on-start": False,
}


def run(*args: str, check: bool = True) -> str:
    done = subprocess.run(args, capture_output=True, text=True, check=False)
    if check and done.returncode:
        raise SystemExit(f"{' '.join(args)}\n{done.stdout}{done.stderr}")
    return done.stdout.strip()


def name(role: str) -> str:
    return f"{PREFIX}{role}"


def ip(role: str) -> str:
    fmt = f'{{{{(index .NetworkSettings.Networks "{NETWORK}").IPAddress}}}}'
    return run("docker", "inspect", "-f", fmt, name(role))


def folders(base: Path) -> dict[str, Path]:
    """Where each part keeps its files on the SSD."""
    return {
        "data": base / "data",  # the TorrentLinker container and its client share it
        "seeder": base / "seeder",  # the seeder's /downloads: the generated media
        "indexer": base / "indexer",  # catalogue, .torrent files and the request log
        "catalogue": base / "catalogue",  # the TMDb catalogue's request log
        "pki": base / "pki",  # the sandbox CA's certificate, the server key and the trust bundle
        "proxy": base / "proxy",  # squid.conf and log/access.log
        "tl": base / "tl" / "config",
        "transmission": base / "transmission" / "config",
        "qbittorrent": base / "qbittorrent",  # the profile of qBittorrent: /config
        "qbittorrent46": base / "qbittorrent46",  # the profile of qBittorrent 4.6
        "deluge": base / "deluge" / "config",
        "radarr": base / "config" / "radarr",
        "sonarr": base / "config" / "sonarr",
        "seeder-config": base / "seeder-config",
        "evidence": base / "evidence",
        "tmp": base / "tmp",
    }


def runtime_mounts(base: Path, role: str) -> dict[str, Path]:
    runtime = base.resolve() / "runtime" / role
    return {"/tmp": runtime / "tmp", "/dev/shm": runtime / "shm"}


def command(role: str, base: Path, *, instance: str | None = None) -> list[str]:
    """The `docker run` of one role. Every one is a tlrel-* container, labelled, on the internal
    network, with no published port."""
    d = folders(base)
    owner = ["-e", f"PUID={os.getuid()}", "-e", f"PGID={os.getgid()}", "-e", "TZ=UTC"]
    head = [
        "docker",
        "run",
        "-d",
        "--name",
        name(instance or role),
        "--label",
        LABEL,
        "--network",
        NETWORK,
    ]
    for target, source in runtime_mounts(base, role).items():
        head.extend(["-v", f"{source}:{target}"])
    if role == "tracker":
        return [*head, "--restart", "no", TRACKER_IMAGE]
    if role == "seeder":
        mounts = ["-v", f"{d['seeder-config']}:/config", "-v", f"{d['seeder']}:/downloads"]
        return [*head, *owner, *mounts, TRANSMISSION]
    if role == "transmission":
        mounts = ["-v", f"{d['transmission']}:/config", "-v", f"{d['data']}:/downloads"]
        return [*head, *owner, *mounts, TRANSMISSION]
    if role in ("sabnzbd", "news-sabnzbd", "news-nzbget"):
        root = base / role
        downloads = d["data"] if role.startswith("news-") else root / "downloads"
        image = SABNZBD
        if role.startswith("news-"):
            kind = role.removeprefix("news-")
            digest = {
                "sabnzbd": "b41d0e9402e150fe9f913cb5a69888655df6722444a4dd9fbfe44f60c24db077",
                "nzbget": "4257ff027ce8974cca69a5d8dc7fb562a54c041953b133537569b025b83fd250",
            }[kind]
            image = f"lscr.io/linuxserver/{kind}@sha256:{digest}"
        mounts = [
            "-v",
            f"{root / 'config'}:/config",
            "-v",
            f"{downloads}:/downloads",
            "-v",
            f"{root / 'run'}:/run",
        ]
        return [*head, "--pull=never", *owner, *mounts, image]
    if role in ("qbittorrent", "qbittorrent46"):
        mounts = ["-v", f"{d[role]}:/config", "-v", f"{d['data']}:/downloads"]
        legal = ["-e", "QBT_LEGAL_NOTICE=confirm", "-e", "QBT_EULA=accept"]
        image = QBITTORRENT if role == "qbittorrent" else QBITTORRENT_46
        return [*head, *owner, *legal, *mounts, image]
    if role == "deluge":
        mounts = ["-v", f"{d['deluge']}:/config", "-v", f"{d['data']}:/downloads"]
        return [*head, *owner, *mounts, DELUGE]
    if role in ("jellyseerr", "ombi"):
        from arr_sandbox import APPS

        jellyseerr = role == "jellyseerr"
        inside = "/app/config" if jellyseerr else "/config"
        identity = ["--user", f"{os.getuid()}:{os.getgid()}"] if jellyseerr else owner
        # Jellyseerr's native status call checks for GitHub updates. Fail that optional
        # request immediately on loopback so offline health/version checks work.
        update_host = ["--add-host", "api.github.com:127.0.0.1"] if jellyseerr else []
        return [
            *head,
            "--pull=never",
            "--dns=127.0.0.1",
            *update_host,
            *identity,
            "-v",
            f"{base / 'config' / role}:{inside}",
            APPS[role][0],
        ]
    if role in ("radarr", "sonarr"):
        from arr_sandbox import APPS

        mounts = ["-v", f"{d[role]}:/config", "-v", f"{d['data']}:/data"]
        return [*head, *owner, *mounts, APPS[role][0]]
    if role == "indexer":
        mounts = ["-v", f"{ROOT / 'scripts'}:/app:ro", "-v", f"{d['indexer']}:/data"]
        serve = ["python", "/app/release_indexer.py", "--catalogue", "/data/releases.json"]
        serve += ["--torrents", "/data/torrents", "--log", "/data/http.jsonl"]
        return [*head, "--user", f"{os.getuid()}:{os.getgid()}", *mounts, PYTHON, *serve]
    if role == "irc":
        return [
            *head,
            "--pull=never",
            "--read-only",
            "--dns=127.0.0.1",
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges",
            "--log-driver=none",  # the stock entrypoint prints the generated operator password
            "--label",
            f"tl.scenario={base.name}",
            "--user",
            f"{os.getuid()}:{os.getgid()}",
            "-e",
            "ERGO__FAKELAG__ENABLED=false",  # measure indexer pacing without server-side delays
            "-v",
            f"{base.resolve() / 'irc'}:/ircd",
            ERGO,
        ]
    if role in ("ntfy", "gotify"):
        flags = [
            "--pull=never",
            "--read-only",
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges",
            "--dns=127.0.0.1",
            "--log-driver=none",
            "--user",
            f"{os.getuid()}:{os.getgid()}",
        ]
        data = base / role / "data"
        if role == "ntfy":
            return [
                *head,
                *flags,
                "-v",
                f"{data}:/var/cache/ntfy",
                NTFY,
                "serve",
                "--listen-http=:8080",
                "--cache-file=/var/cache/ntfy/cache.db",
            ]
        return [
            *head,
            *flags,
            "--env-file",
            str(base / role / "settings.env"),
            "-v",
            f"{data}:/app/data",
            GOTIFY,
        ]
    if role == "webhook":
        return [
            *head,
            "--read-only",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges:true",
            "--user",
            f"{os.getuid()}:{os.getgid()}",
            "-v",
            f"{ROOT / 'scripts/release_webhook.py'}:/receiver.py:ro",
            "-v",
            f"{base.resolve() / 'webhook'}:/log",
            PYTHON,
            "python",
            "-B",
            "/receiver.py",
        ]
    if role == "c411":
        fixture = base.resolve() / "c411"
        return [
            *head,
            "--network-alias",
            "c411.org",
            "--read-only",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges:true",
            "--sysctl",
            "net.ipv4.ip_unprivileged_port_start=0",
            "--user",
            f"{os.getuid()}:{os.getgid()}",
            "-v",
            f"{ROOT / 'scripts'}:/app:ro",
            "-v",
            f"{fixture}:/fixture:ro",
            "-v",
            f"{fixture / 'log'}:/log",
            "-v",
            f"{d['pki']}:/pki:ro",
            PYTHON,
            "python",
            "-B",
            "/app/release_c411.py",
        ]
    if role == "catalogue":
        mounts = ["-v", f"{ROOT / 'scripts'}:/app:ro", "-v", f"{d['catalogue']}:/data"]
        mounts += ["-v", f"{d['pki']}:/pki:ro"]
        serve = ["python", "/app/release_tmdb.py", "--data", "/data"]
        serve += ["--cert", "/pki/server.pem", "--key", "/pki/server-key.pem"]
        aliases = [x for host in CATALOGUE_HOSTS for x in ("--network-alias", host)]
        # 443 is below the unprivileged range: lower it in this container's own namespace.
        ports = ["--sysctl", "net.ipv4.ip_unprivileged_port_start=0"]
        user = ["--user", f"{os.getuid()}:{os.getgid()}"]
        return [*head, *aliases, *ports, *user, *mounts, PYTHON, *serve]
    if role == "proxy":
        mounts = ["-v", f"{d['proxy'] / 'squid.conf'}:/etc/squid/squid.conf:ro"]
        mounts += ["-v", f"{d['proxy'] / 'log'}:/var/log/squid"]
        return [*head, *mounts, SQUID]
    if role == "tl":
        mounts = ["-v", f"{d['tl']}:/config", "-v", f"{d['data']}:/data"]
        mounts += ["-v", f"{d['pki'] / 'bundle.pem'}:/pki/bundle.pem:ro"]
        env = ["-e", f"TL_WEB_PASSWORD={PASSWORD}", "-e", "TL_STORAGE_ROOTS=/data"]
        env += ["-e", "SSL_CERT_FILE=/pki/bundle.pem"]  # certifi plus the sandbox CA, only here
        hardening = ["--cap-drop", "ALL", "--security-opt", "no-new-privileges:true"]
        return [*head, *env, *hardening, *mounts, IMAGE]
    raise SystemExit(f"unknown role {role}")


def containers() -> list[str]:
    """The sandbox's containers by label: the only ones this script ever removes."""
    found = run("docker", "ps", "-a", "--filter", f"label={LABEL}", "--format", "{{.Names}}")
    return [n for n in found.split() if n.startswith(PREFIX)]


def make_network() -> None:
    if not run("docker", "network", "ls", "-q", "--filter", f"name=^{NETWORK}$"):
        run("docker", "network", "create", "--internal", "--label", LABEL, NETWORK)
    if not run("docker", "network", "ls", "-q", "--filter", f"name=^{EGRESS}$"):
        run("docker", "network", "create", "--subnet", EGRESS_SUBNET, "--label", LABEL, EGRESS)


def proxy_config(subnet: str) -> str:
    """squid.conf: only the sandbox's own network may use the proxy; it reaches the allowlisted
    keyless services (never an address of the sandbox) and the sandbox's own names (only when
    they resolve inside the sandbox); everything else is refused, and the log says so."""
    return f"""http_port {PROXY_PORT}
visible_hostname tlrel-proxy
acl sandbox_clients src {subnet}
acl sandbox_addresses dst {subnet}
acl web_ports port 80 443
acl indexer_port port 9117
acl allowed_hosts dstdomain {" ".join(PROXY_ALLOWED)}
acl sandbox_hosts dstdomain {" ".join(PROXY_INTERNAL)}
http_access deny !sandbox_clients
http_access allow sandbox_hosts sandbox_addresses web_ports
http_access allow sandbox_hosts sandbox_addresses indexer_port
http_access allow allowed_hosts web_ports !sandbox_addresses
http_access deny all
cache deny all
via off
forwarded_for delete
dns_v4_first on
access_log stdio:/var/log/squid/access.log squid
cache_log /var/log/squid/cache.log
pid_filename /var/run/squid.pid
"""


def parse_proxy_log(text: str) -> list[dict[str, str]]:
    """Squid's access log: one row per request with its method, host, result and status."""
    rows = []
    for line in text.splitlines():
        fields = line.split()
        if len(fields) < 7 or "/" not in fields[3] or fields[5] == "-":
            continue  # a probe that sent no request has no method
        result, status = fields[3].split("/", 1)
        target = fields[6]
        host = target.rsplit(":", 1)[0] if fields[5] == "CONNECT" else urlsplit(target).hostname
        rows.append(
            {
                "time": fields[0],
                "method": fields[5],
                "host": host or target,
                "result": result,
                "status": status,
            }
        )
    return rows


def proxy_log() -> list[dict[str, str]]:
    """The running proxy's access log (the file belongs to squid's own user: read it in there)."""
    text = run("docker", "exec", name("proxy"), "cat", "/var/log/squid/access.log", check=False)
    return parse_proxy_log(text)


def refused(row: dict[str, str]) -> bool:
    return "DENIED" in row["result"] or row["status"] in {"403", "407"}


def make_pki(
    pki: Path, *, c411: bool = False, other_apps: bool = False, subtitles: bool = False
) -> None:
    """The sandbox's certificate authority and the certificate it signs for the catalogue's host
    names. Written once. The CA's private key is dropped as soon as it has signed: nothing can
    issue another certificate, and the CA may only vouch for the catalogue's own names."""
    if sum((c411, other_apps, subtitles)) > 1:
        raise ValueError("Choose one catalogue fixture")
    hosts: tuple[str, ...] = ("c411.org",) if c411 else CATALOGUE_HOSTS
    if other_apps:
        hosts = (*CATALOGUE_HOSTS, *OTHER_APP_HOSTS)
    if subtitles:
        hosts = SUBTITLE_HOSTS
    if (pki / "bundle.pem").exists():
        return
    import certifi
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    pki.mkdir(parents=True, exist_ok=True)
    now = datetime.datetime.now(datetime.UTC)

    def named(common: str) -> x509.Name:
        return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, common)])

    ca_key = ec.generate_private_key(ec.SECP256R1())
    ca = (
        x509.CertificateBuilder()
        .subject_name(named("TorrentLinker release sandbox CA"))
        .issuer_name(named("TorrentLinker release sandbox CA"))
        .public_key(ca_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=365))
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key()), False)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=True,
                crl_sign=True,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(
            x509.NameConstraints(
                permitted_subtrees=[x509.DNSName(host) for host in hosts],
                excluded_subtrees=None,
            ),
            critical=True,
        )
        .sign(ca_key, hashes.SHA256())
    )
    key = ec.generate_private_key(ec.SECP256R1())
    server = (
        x509.CertificateBuilder()
        .subject_name(named(hosts[0]))
        .issuer_name(ca.subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=365))
        .add_extension(
            x509.SubjectAlternativeName([x509.DNSName(host) for host in hosts]),
            critical=False,
        )
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=False,
                crl_sign=False,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), False
        )
        .sign(ca_key, hashes.SHA256())
    )
    pem = serialization.Encoding.PEM
    ca_pem = ca.public_bytes(pem)
    (pki / "ca.pem").write_bytes(ca_pem)
    (pki / "server.pem").write_bytes(server.public_bytes(pem))
    private = pki / "server-key.pem"
    private.write_bytes(
        key.private_bytes(pem, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    )
    private.chmod(0o600)
    bundle = ca_pem if c411 else Path(certifi.where()).read_bytes() + b"\n" + ca_pem
    (pki / "bundle.pem").write_bytes(bundle)


def prepare_network(base: Path) -> None:
    """The files that need the networks: the proxy's configuration (it names the sandbox
    subnet) and the sandbox CA."""
    d = folders(base)
    subnet = run(
        "docker",
        "network",
        "inspect",
        "-f",
        "{{range .IPAM.Config}}{{.Subnet}}{{end}}",
        NETWORK,
    )
    if not subnet:
        raise SystemExit(f"{NETWORK} has no subnet")
    (d["proxy"] / "log").mkdir(parents=True, exist_ok=True)
    (d["proxy"] / "log").chmod(0o777)  # squid runs as its own user
    (d["proxy"] / "squid.conf").write_text(proxy_config(subnet), encoding="utf-8")
    make_pki(d["pki"])


def build_image() -> None:
    """The release candidate from this checkout. The build needs the host's DNS."""
    run("docker", "build", "--network", "host", "-t", IMAGE, str(ROOT))


def prepare(base: Path) -> None:
    for path in folders(base).values():
        path.mkdir(parents=True, exist_ok=True)
    (base / "webhook").mkdir(exist_ok=True)
    for role in (*ROLES, "webhook"):
        for directory in runtime_mounts(base, role).values():
            directory.mkdir(parents=True, exist_ok=True)
            directory.chmod(0o1777)  # container users share their own /tmp and /dev/shm
    for folder in ("transmission", "seeder-config"):
        settings = folders(base)[folder] / "settings.json"
        if not settings.exists():
            settings.write_text(json.dumps(TRANSMISSION_SETTINGS, indent=1), encoding="utf-8")
    for qbit in ("qbittorrent", "qbittorrent46"):
        if not (folders(base)[qbit] / "qBittorrent").exists():  # its Web UI, no login inside
            run(
                sys.executable,
                str(ROOT / "scripts" / "qbit_sandbox.py"),
                str(folders(base)[qbit]),
                "--docker",
            )
    (folders(base)["data"] / "complete").mkdir(exist_ok=True)
    (folders(base)["seeder"] / "complete").mkdir(exist_ok=True)


CONTROL_PORT = 9120  # the catalogue's plain-HTTP control port: modes and the ping
PROBES = {
    "webhook": ("", 8765),
    "ntfy": ("/v1/health", 8080),
    "gotify": ("/health", 8080),
    "jellyseerr": ("/api/v1/status/appdata", 5055),
    "ombi": ("/api/v1/Status", 3579),
    "c411": ("", 443),
    "irc": ("", 6667),
    "tracker": ("", 6969),
    "seeder": ("/transmission/web/", 9091),
    "transmission": ("/transmission/web/", 9091),
    "qbittorrent": ("/api/v2/app/version", 8080),
    "qbittorrent46": ("/api/v2/app/version", 8080),
    "deluge": ("/", 8112),
    "radarr": ("/ping", 7878),
    "sonarr": ("/ping", 8989),
    "indexer": ("/api?t=caps", 9117),
    "catalogue": ("/__sandbox/ping", CONTROL_PORT),
    "proxy": ("", PROXY_PORT),
    "tl": ("/healthz", 8787),
}


def wait(roles: list[str], seconds: int = 240, *, instances: dict[str, str] | None = None) -> None:
    end = time.monotonic() + seconds
    for role in roles:
        path, port = PROBES[role]
        target = (instances or {}).get(role, role)
        while True:
            try:
                if not path:
                    import socket

                    socket.create_connection((ip(target), port), timeout=3).close()
                else:
                    urllib.request.urlopen(f"http://{ip(target)}:{port}{path}", timeout=5)
                break
            except urllib.error.HTTPError as error:
                if error.code < 500:
                    break
            except (OSError, ValueError, SystemExit):
                pass
            if time.monotonic() > end:
                raise SystemExit(f"{name(role)} did not answer within {seconds} s")
            time.sleep(2)


def up(base: Path, roles: list[str], *, build: bool = False) -> None:
    prepare(base)
    make_network()
    prepare_network(base)
    if (not roles or "tl" in roles) and (build or not run("docker", "images", "-q", IMAGE)):
        build_image()
    chosen = list(roles or ROLES)
    for role in ROLES:
        if role not in chosen:
            continue
        if run("docker", "ps", "-aq", "-f", f"name=^{name(role)}$"):
            mounts = json.loads(run("docker", "inspect", "-f", "{{json .Mounts}}", name(role)))
            bound = {
                mount["Destination"]: Path(mount["Source"])
                for mount in mounts
                if mount["Type"] == "bind" and mount["RW"]
            }
            if not runtime_mounts(base, role).items() <= bound.items():
                raise SystemExit(
                    f"recreate {name(role)} with writable SSD mounts for /tmp and /dev/shm"
                )
            if role == "tl":
                existing = run("docker", "inspect", "-f", "{{.Image}}", name(role))
                wanted = run("docker", "image", "inspect", "-f", "{{.Id}}", IMAGE)
                if existing != wanted:
                    raise SystemExit(
                        f"recreate {name(role)}: its image is {existing}, but {IMAGE} is {wanted}"
                    )
            run("docker", "start", name(role), check=False)
        else:
            run(*command(role, base))
        if role == "proxy":  # the only container that ever joins the network with internet
            run("docker", "network", "connect", EGRESS, name(role), check=False)
    wait([r for r in ROLES if r in chosen])
    if "deluge" in chosen:  # connect its Web UI to its daemon, Label on, discovery off
        run(
            sys.executable,
            str(ROOT / "scripts" / "deluge_sandbox.py"),
            f"http://{ip('deluge')}:8112",
        )


def rpc(host: str, method: str, **arguments: object) -> dict:
    """One Transmission RPC call (handles the session-id handshake)."""
    url = f"http://{host}:9091/transmission/rpc"
    body = json.dumps({"method": method, "arguments": arguments}).encode()
    session = ""
    for _ in range(2):
        request = urllib.request.Request(url, body, {"X-Transmission-Session-Id": session})
        try:
            with urllib.request.urlopen(request, timeout=60) as answer:
                return json.loads(answer.read())
        except urllib.error.HTTPError as error:
            if error.code != 409:
                raise
            session = error.headers["X-Transmission-Session-Id"]
    raise SystemExit("Transmission refused the session id")


def seed(base: Path) -> list[dict[str, object]]:
    """Generate the media, one real .torrent per release and the indexer's catalogue, then
    hand every torrent to the seeder (it checks the files and seeds them)."""
    d = folders(base)
    prepare(base)
    rows = release_media.write_catalogue(
        d["seeder"] / "complete", d["indexer"] / "torrents", d["indexer"] / "releases.json"
    )
    host = ip("seeder")
    known = {
        t["hashString"]
        for t in rpc(host, "torrent-get", fields=["hashString"])["arguments"]["torrents"]
    }
    for row in rows:
        if row["infohash"] in known:
            continue
        data = (d["indexer"] / "torrents" / f"{row['infohash']}.torrent").read_bytes()
        answer = rpc(
            host,
            "torrent-add",
            metainfo=base64.b64encode(data).decode(),
            **{"download-dir": "/downloads/complete", "paused": False},
        )
        if answer["result"] != "success":
            raise SystemExit(f"the seeder refused {row['name']}: {answer['result']}")
    return rows


def env(base: Path) -> dict[str, str]:
    d = folders(base)
    out = {
        "TL_REL_DATA": str(base),
        "TL_REL_EVIDENCE": str(d["evidence"]),
        "TL_REL_PASSWORD": PASSWORD,
        # What TorrentLinker, inside the network, is given: names the network resolves.
        "TL_REL_CLIENT_FOR_TL": f"http://{name('transmission')}:9091",
        "TL_REL_INDEXER_FOR_TL": f"http://{name('indexer')}:9117/api",
        "TL_REL_INDEXER_KEY": INDEXER_KEY,
        "TL_REL_PROXY_FOR_TL": f"http://{name('proxy')}:{PROXY_PORT}",
        "TL_REL_CATALOGUE_LOG": str(folders(base)["catalogue"] / "tmdb-http.jsonl"),
        "TL_REL_DOWNLOAD_LOCAL": "/data/complete",
        "TL_REL_DOWNLOAD_CLIENT": "/downloads/complete",
    }
    for role, variable in (
        ("tl", "TL_REL_TL"),
        ("transmission", "TL_REL_TRANSMISSION"),
        ("qbittorrent", "TL_REL_QBITTORRENT"),
        ("qbittorrent46", "TL_REL_QBITTORRENT46"),
        ("deluge", "TL_REL_DELUGE"),
        ("seeder", "TL_REL_SEEDER"),
        ("indexer", "TL_REL_INDEXER"),
        ("catalogue", "TL_REL_CATALOGUE"),
        ("proxy", "TL_REL_PROXY"),
        ("tracker", "TL_REL_TRACKER"),
    ):
        if run("docker", "ps", "-q", "-f", f"name=^{name(role)}$"):
            out[variable] = f"http://{ip(role)}:{PROBES[role][1]}"
    return out


def down(base: Path) -> None:
    """Remove the labelled tlrel-* containers (their logs are kept) and the two networks."""
    logs = folders(base)["evidence"] / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    for container in containers():
        out = subprocess.run(["docker", "logs", container], capture_output=True, text=True)
        (logs / f"{container}.log").write_text(out.stdout + out.stderr, encoding="utf-8")
        if container == name("proxy"):
            access = run(
                "docker", "exec", container, "cat", "/var/log/squid/access.log", check=False
            )
            (logs / f"{container}-access.log").write_text(access, encoding="utf-8")
        run("docker", "rm", "-f", container)
    for network in (NETWORK, EGRESS):
        labelled = run(
            "docker",
            "network",
            "ls",
            "-q",
            "--filter",
            f"name=^{network}$",
            "--filter",
            f"label={LABEL}",
        )
        if labelled:
            run("docker", "network", "rm", network)


def main(argv: list[str]) -> None:
    base, build, rest = BASE, False, []
    args = iter(argv)
    for arg in args:
        if arg == "--base":
            base = Path(next(args))
        elif arg == "--build":
            build = True
        else:
            rest.append(arg)
    if not rest:
        raise SystemExit(__doc__)
    command_name, roles = rest[0], rest[1:]
    if command_name == "up":
        up(base, roles, build=build)
    elif command_name == "seed-radarr":
        from release_radarr import seed_radarr

        seed_radarr(base)
    elif command_name == "seed-sonarr":
        from release_sonarr import seed_sonarr

        seed_sonarr(base)
    elif command_name == "seed":
        for row in seed(base):
            print(f"{row['infohash']}  {row['name']}")
    elif command_name == "env":
        for key, value in env(base).items():
            print(f"{key}={value}")
    elif command_name == "down":
        down(base)
    else:
        raise SystemExit(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
