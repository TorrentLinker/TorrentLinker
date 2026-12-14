"""L20's isolated, read-only c411 catalogue. All records and credentials are synthetic."""

from __future__ import annotations

import json
import re
import ssl
import threading
import time
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from release_indexer import CAPS, feed
from release_tmdb import Reply

ACCOUNT, WRONG_ACCOUNT = "42040", "42041"
SUPERSEDED_ID, DELETED_REPLACED_ID, DELETED_ID, NEXT_ID = "43003", "43002", "43001", "43004"
API_KEY = "l20-fixture-key"
COOKIE = "l20_fixture=synthetic-session"
TYPES = ("torrent_deleted", "slot_seeder_superseded")
PROFILE = "/api/user/profile"
NOTIFICATIONS = "/api/notifications"
PREFS = "/api/profile/notification-preferences"
TORZNAB = "/api/torznab"
PROFILE_READS = {
    PREFS: {"slotSeeder": True, "torrentRevived": True},
    "/api/profile/detailed-stats": {
        "stats": {
            "actualDownloaded": 0,
            "actualUploaded": 0,
            "creditedDownloaded": 0,
            "creditedUploaded": 0,
            "totalSeedingTimeSec": 0,
            "validatedUploadsCount": 0,
        }
    },
    "/api/profile/active-seeds": {"data": [], "meta": {"total": 0}},
    "/api/tokens/history": {"history": [], "total": 0},
}


def prepare(case: Path, old: dict, new: dict, *, paged_history: bool = False) -> dict[str, dict]:
    import release_sandbox as sandbox

    from torrentlinker.torrent_meta import read_torrent

    pki = case / "pki"
    if pki.exists() and any(pki.iterdir()):
        raise ValueError("Use a fresh L20 case with its own local certificate")
    if old["infohash"] == new["infohash"] or not all(
        re.fullmatch(r"[a-f0-9]{40}", r["infohash"]) for r in (old, new)
    ):
        raise ValueError("L20 requires two distinct synthetic release hashes")
    descriptor = (case / "indexer/torrents" / (new["infohash"] + ".torrent")).read_bytes()
    meta = read_torrent(descriptor)
    if meta.infohash != new["infohash"] or meta.name != new["name"]:
        raise ValueError("The replacement descriptor must match its release")
    root = case / "c411"
    root.mkdir()
    (root / "log").mkdir()
    (root / "replacement.torrent").write_bytes(descriptor)
    now = datetime.now(UTC)

    def deleted(identifier: str, infohash: str, name: str, days: int) -> dict:
        return {
            "id": identifier,
            "type": TYPES[0],
            "read": False,
            "createdAt": (now - timedelta(days=days)).isoformat(),
            "data": {
                "torrentId": int(identifier),
                "infoHash": infohash,
                "torrentName": name,
                "deletedAt": (now - timedelta(days=days)).isoformat(),
                "reasonCode": "release_removed",
                "publicNote": "Synthetic release removed.",
            },
        }

    records = {
        SUPERSEDED_ID: {
            "id": SUPERSEDED_ID,
            "type": TYPES[1],
            "read": False,
            "createdAt": (now - timedelta(hours=1)).isoformat(),
            "data": {
                "type": "seeder_superseded",
                "audience": "seeder",
                "cause": "validated_upgrade",
                "supersededTorrent": {"name": old["name"], "infoHash": old["infohash"]},
                "alternativeTorrent": {"name": new["name"], "infoHash": new["infohash"]},
                "freeDownloadUntil": (now + timedelta(days=2)).isoformat(),
            },
        },
        DELETED_REPLACED_ID: deleted(DELETED_REPLACED_ID, "b" * 40, "Retired fixture release", 1),
        DELETED_ID: deleted(DELETED_ID, "c" * 40, "Removed fixture release", 2),
        NEXT_ID: deleted(NEXT_ID, "d" * 40, "Later fixture removal", 0),
    }
    records[DELETED_REPLACED_ID]["data"].update(
        replacement={"name": new["name"], "infoHash": new["infohash"]},
        freeDownloadUntil=(now + timedelta(days=1)).isoformat(),
    )
    if paged_history:
        for i in range(48):
            identifier = str(42000 - i)
            records[identifier] = deleted(
                identifier, f"{42000 - i:040x}", f"Historic fixture {i + 1}", i + 3
            )
    (root / "notifications.json").write_text(json.dumps(records))
    set_account(case, ACCOUNT)
    for path in sandbox.runtime_mounts(case, "c411").values():
        path.mkdir(parents=True, exist_ok=True)
        path.chmod(0o1777)
    sandbox.make_pki(pki, c411=True)
    return records


def set_account(case: Path, account: str) -> None:
    if account not in (ACCOUNT, WRONG_ACCOUNT):
        raise ValueError("Only the two synthetic L20 identities are available")
    dest = case / "c411/account"
    pending = dest.with_suffix(".next")
    pending.write_text(account)
    pending.replace(dest)


def publish_next(case: Path) -> None:
    (case / "c411/published").touch()


def reply(status: int, route: str, value: object) -> Reply:
    return Reply(status, json.dumps(value).encode(), route)


class Catalogue:
    def __init__(self, root: Path):
        self.root = root
        self.profile = root / "account-profile.json"
        if self.profile.is_file():
            self.records = {}
            self.replacement = ""
        else:
            self.records = json.loads((root / "notifications.json").read_text())
            self.replacement = self.records[SUPERSEDED_ID]["data"]["alternativeTorrent"]["infoHash"]

    def answer(
        self, method: str, host: str, target: str, cookie: str, *, authorization: str = ""
    ) -> Reply:
        path = urlsplit(target).path
        query = parse_qs(urlsplit(target).query)
        known = {PROFILE, NOTIFICATIONS, PREFS, TORZNAB, "/", "/user/notifications", *PROFILE_READS}
        route = (
            path
            if path in known
            else "/api/notifications/:id"
            if re.fullmatch(r"/api/notifications/[0-9]+", path)
            else "/unknown"
        )
        if host not in ("c411.org", "c411.org:443"):
            return reply(421, route, {"error": "Unknown local origin"})
        if method != "GET":
            return reply(405, route, {"error": "Read-only fixture"})
        if path in ("/", "/user/notifications"):
            return Reply(
                200,
                b"<!doctype html><link rel='icon' href='data:,'><title>L20 fixture</title>"
                b"<p>Synthetic c411 account</p>",
                route,
                {"Set-Cookie": COOKIE + "; Path=/; Secure; HttpOnly; SameSite=Strict"},
                "text/html",
            )
        if path == TORZNAB:
            if query.get("apikey") != [API_KEY]:
                return reply(401, route, {"error": "Use the synthetic catalogue key"})
            if query.get("t") == ["caps"]:
                return Reply(200, CAPS.encode(), route, kind="application/xml")
            if self.profile.is_file() and query.get("t") in (["search"], ["movie"], ["tvsearch"]):
                return Reply(200, feed([], TORZNAB).encode(), route, kind="application/xml")
            if (
                self.replacement
                and query.get("t") == ["get"]
                and query.get("id") == [self.replacement]
            ):
                return Reply(
                    200,
                    (self.root / "replacement.torrent").read_bytes(),
                    route,
                    kind="application/x-bittorrent",
                )
            return reply(404, route, {"error": "No such synthetic descriptor"})
        if authorization and (path != PROFILE or authorization != "Bearer " + API_KEY):
            return reply(401, route, {"error": "Unknown local authorization"})
        if not authorization and COOKIE not in (v.strip() for v in cookie.split(";")):
            return reply(401, route, {"error": "Open the synthetic session first"})
        account = ACCOUNT if authorization else (self.root / "account").read_text()
        if path == PROFILE:
            if self.profile.is_file():
                fixture = json.loads(self.profile.read_text())
                mode = fixture.get("mode")
                if mode == "slow":
                    time.sleep(2)
                if mode in (401, 404, 429):
                    return Reply(
                        mode,
                        b'{"error":"Synthetic profile failure"}',
                        route,
                        {"Retry-After": "2"} if mode == 429 else {},
                    )
                return reply(200, route, fixture["profile"])
            return reply(
                200,
                route,
                {
                    "id": account,
                    "username": "fixture-reader" if account == ACCOUNT else "other-fixture-reader",
                    "zen": {"balance": 0},
                    "class": {"slug": "fixture"},
                    "level": {"level": 1},
                    "download": {"allowed": True},
                    "transfer": {"uploaded": {"total": 0}, "downloaded": {"total": 0}},
                },
            )
        if path in PROFILE_READS:
            return reply(200, route, PROFILE_READS[path])
        if path == NOTIFICATIONS:
            try:
                offset = int(query.get("offset", ["0"])[0])
                size = int(query.get("perPage", ["50"])[0])
            except ValueError:
                return reply(400, route, {"error": "Invalid page"})
            if not 0 <= offset <= 999999 or not 1 <= size <= 50:
                return reply(400, route, {"error": "Invalid page"})
            types = query.get("types", [",".join(TYPES)])[0].split(",")
            if not set(types) <= set(TYPES):
                return reply(400, route, {"error": "Unknown type"})
            entries = [
                self.records[k]
                for k in sorted(self.records, key=int, reverse=True)
                if account == ACCOUNT and (k != NEXT_ID or (self.root / "published").is_file())
            ]
            filtered = [r for r in entries if r["type"] in types]
            return reply(
                200,
                route,
                {
                    "data": filtered[offset : offset + size],
                    "meta": {
                        "offset": offset,
                        "perPage": size,
                        "hasMore": offset + size < len(filtered),
                        "unreadCount": len(entries),
                    },
                },
            )
        return reply(404, route, {"error": "No such synthetic route"})


def serve(
    root: Path, log: Path, cert: Path, key: Path, host: str = "127.0.0.1", port: int = 0
) -> ThreadingHTTPServer:
    catalogue = Catalogue(root)
    lock = threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def respond(self):
            response = catalogue.answer(
                self.command,
                self.headers.get("Host", ""),
                self.path,
                self.headers.get("Cookie", ""),
                authorization=self.headers.get("Authorization", ""),
            )
            record = {
                "time": time.time(),
                "method": self.command,
                "host": "c411.org"
                if self.headers.get("Host") in {"c411.org", "c411.org:443"}
                else "unknown",
                "path": response.route,
                "status": response.status,
            }
            parsed = parse_qs(urlsplit(self.path).query)
            if (
                response.route == NOTIFICATIONS
                and len(offset := parsed.get("offset", [])) == 1
                and re.fullmatch("[0-9]{1,6}", offset[0])
            ):
                record["offset"] = int(offset[0])
            if response.route == NOTIFICATIONS and response.status == 200:
                record["unread"] = json.loads(response.body)["meta"]["unreadCount"]
                if parsed.get("types") == [",".join(TYPES)]:
                    record["types"] = list(TYPES)
            if response.route == TORZNAB and parsed.get("t") in (
                ["caps"],
                ["get"],
                ["search"],
                ["movie"],
                ["tvsearch"],
            ):
                record["operation"] = parsed["t"][0]
                if parsed.get("id") == [catalogue.replacement]:
                    record["hash"] = catalogue.replacement
            with lock, log.open("a", encoding="utf-8") as out:
                out.write(json.dumps(record) + "\n")
            self.send_response(response.status)
            self.send_header("Content-Type", response.kind)
            self.send_header("Content-Length", str(len(response.body)))
            self.send_header("Cache-Control", "no-store")
            for name, value in response.headers.items():
                self.send_header(name, value)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(response.body)

        do_GET = do_PATCH = do_POST = do_PUT = do_DELETE = do_OPTIONS = do_HEAD = respond

    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert, key)
    server = ThreadingHTTPServer((host, port), Handler)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    return server


if __name__ == "__main__":
    with serve(
        Path("/fixture"),
        Path("/log/http.jsonl"),
        Path("/pki/server.pem"),
        Path("/pki/server-key.pem"),
        "0.0.0.0",
        443,
    ) as server:
        server.serve_forever()
