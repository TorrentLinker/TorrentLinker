"""L12 case-only tracker: receive a real announce and return the tracker's refusal."""

from __future__ import annotations

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

MESSAGE = "Unregistered torrent"


class Refusal(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: object) -> None:
        # Raw announce URLs include peer IDs; evidence needs only the requested torrent's hash.
        pass

    def do_GET(self) -> None:
        target = urlsplit(self.path)
        query = parse_qs(target.query, encoding="latin-1")
        hashes = query.get("info_hash", [])
        if target.path != "/announce" or len(hashes) != 1 or len(hashes[0]) != 20:
            self.send_error(404)
            return
        reason = MESSAGE.encode("ascii")
        content = b"d14:failure reason" + str(len(reason)).encode() + b":" + reason + b"e"
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)
        print(
            json.dumps(
                {
                    "infohash": hashes[0].encode("latin-1").hex(),
                    "event": query.get("event", [""])[0],
                    "client": self.client_address[0],
                    "failure": MESSAGE,
                }
            ),
            flush=True,
        )


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", 6969), Refusal).serve_forever()
