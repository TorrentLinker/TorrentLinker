"""Local stub servers standing in for subtitle providers: no test reaches a real one."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

CUE = "1\n00:00:00,500 --> 00:00:01,500\n{text}\n"


class Stub:
    """Serves `routes[(method, path)](handler, query, body) -> (status, payload, headers)`."""

    def __init__(self, routes):
        self.routes, self.calls = routes, []
        stub = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):  # noqa: D401
                pass

            def handle_any(self, method):
                url = urlparse(self.path)
                length = int(self.headers.get("content-length") or 0)
                raw = self.rfile.read(length) if length else b""
                try:
                    body = json.loads(raw) if raw else {}
                except ValueError:
                    body = {}
                query = {k: v[0] for k, v in parse_qs(url.query).items()}
                stub.calls.append((method, url.path, query, body, dict(self.headers)))
                route = stub.routes.get((method, url.path))
                status, payload, headers = route(self, query, body) if route else (404, {}, {})
                data = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
                self.send_response(status)
                for key, value in headers.items():
                    self.send_header(key, value)
                self.send_header("content-length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):  # noqa: N802
                self.handle_any("GET")

            def do_POST(self):  # noqa: N802
                self.handle_any("POST")

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()

    def paths(self):
        return [(m, p) for m, p, *_ in self.calls]
