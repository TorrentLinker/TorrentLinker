"""Preserve two synthetic rate windows which native Prowlarr removes from its feeds."""

from __future__ import annotations

import http.client
import json
import os
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

PORT = 9697
NATIVE_PORT = 9696
WINDOWS = {"harbour": 8, "tr4ker": 2}


def route(target: str, sources: dict[str, str]) -> tuple[str, str] | None:
    parts = urlsplit(target)
    if (
        not target.startswith("/")
        or target.startswith("//")
        or parts.scheme
        or parts.netloc
        or parts.fragment
    ):
        return None
    if parts.path == "/api/v1/indexer" and not parts.query:
        return "", ""
    match = re.fullmatch(r"/([1-9][0-9]*)/(api|download)", parts.path)
    if not match or match[1] not in sources:
        return None
    source = sources[match[1]]
    query = parse_qs(parts.query)
    if match[2] == "download":
        return source, ""
    operation = query.get("t", ["search"])[0]
    if operation not in {
        "caps",
        "search",
        "tvsearch",
        "movie",
        "music",
        "book",
        "get",
    }:
        return None
    words = query.get("q", [""])[0].casefold().split()
    if source in WINDOWS and operation not in {"caps", "get"}:
        for marker in ("headers", "check"):
            if "l5pace" + marker in words:
                return source, marker
    return source, ""


def serve() -> None:
    sources = json.loads(os.environ["L5_SOURCES"])
    fixed_host = os.environ["L5_NATIVE_HOST"]
    if not re.fullmatch(r"tlrel-l5-(?:[a-z0-9]+-)*prowlarr", fixed_host):
        raise ValueError("Unexpected L5 native host")
    receipts = Path("/receipts/pace.jsonl")
    lock = threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass  # the only retained request data are the source, marker, status and clocks

        def do_GET(self):  # noqa: N802
            arrived = time.monotonic_ns()
            selected = route(self.path, sources)
            if (
                selected is None
                or self.headers.get("Transfer-Encoding")
                or self.headers.get("Content-Length", "0") != "0"
            ):
                self.send_error(404)
                return
            source, probe = selected
            native = http.client.HTTPConnection("127.0.0.1", NATIVE_PORT, timeout=60)
            try:
                headers = {"Host": f"{fixed_host}:{NATIVE_PORT}"}
                if key := self.headers.get("X-Api-Key"):
                    headers["X-Api-Key"] = key
                native.request("GET", self.path, headers=headers)
                response = native.getresponse()
                body = response.read(4 * 1024 * 1024 + 1)
                if len(body) > 4 * 1024 * 1024:
                    self.send_error(502)
                    return
                self.send_response(response.status)
                reset = WINDOWS[source] if probe == "headers" and response.status == 200 else None
                for header in (
                    "Content-Type",
                    "Content-Disposition",
                    "Location",
                    "Retry-After",
                    "X-RateLimit-Limit",
                    "X-RateLimit-Window",
                    "X-RateLimit-Remaining",
                    "X-RateLimit-Reset",
                ):
                    if reset is not None and header in {
                        "X-RateLimit-Remaining",
                        "X-RateLimit-Reset",
                    }:
                        continue
                    if value := response.getheader(header):
                        self.send_header(header, value)
                if reset is not None:
                    self.send_header("X-RateLimit-Remaining", "0")
                    self.send_header("X-RateLimit-Reset", str(reset))
                if probe:
                    record = {
                        "source": source,
                        "probe": probe,
                        "elapsed_ns": arrived,
                        "finished_ns": time.monotonic_ns(),
                        "status": response.status,
                        "reset": reset,
                    }
                    with lock, receipts.open("a", encoding="utf-8") as log:
                        log.write(json.dumps(record) + "\n")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            except (OSError, http.client.HTTPException):
                self.send_error(502)
            finally:
                native.close()

    with ThreadingHTTPServer(("0.0.0.0", PORT), Handler) as server:
        Path("/receipts/ready").touch()
        server.serve_forever()


if __name__ == "__main__":
    serve()
