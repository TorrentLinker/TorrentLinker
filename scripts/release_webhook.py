"""Receive generic JSON webhooks on the internal release network and record each delivery."""

from __future__ import annotations

import json
import math
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

PORT = 8765
PATH = "/notice"


def receipts(case: Path) -> list[dict]:
    log = case / "webhook" / "receipts.jsonl"
    return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []


def server(host: str, port: int, directory: Path) -> HTTPServer:
    class Receiver(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            if self.path != PATH:
                return self.reply(404)
            if self.headers.get_content_type() != "application/json":
                return self.reply(415)
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= 16384:
                    return self.reply(413)
                body = json.loads(self.rfile.read(size))
                if not (
                    isinstance(body, dict)
                    and body.keys() == {"category", "title", "message", "time"}
                    and all(isinstance(body[k], str) for k in ("category", "title", "message"))
                    and type(body["time"]) in (int, float)
                    and math.isfinite(body["time"])
                ):
                    return self.reply(400)
            except (ValueError, OverflowError):
                return self.reply(400)
            with (directory / "receipts.jsonl").open("a", encoding="utf-8") as log:
                log.write(json.dumps(body, ensure_ascii=False) + "\n")
            self.reply(204)

        def reply(self, status: int) -> None:
            self.send_response(status)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, fmt: str, *args: object) -> None:
            pass  # The evidence contains only the synthetic payload, never request headers.

    return HTTPServer((host, port), Receiver)


if __name__ == "__main__":
    with server("0.0.0.0", PORT, Path("/log")) as receiver:
        receiver.serve_forever()
