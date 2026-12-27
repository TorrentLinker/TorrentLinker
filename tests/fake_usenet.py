"""Local stub servers for SABnzbd's `/api?mode=...&output=json` and NZBGet's JSON-RPC.

Each is a real HTTP server on 127.0.0.1 and a free port: nothing here reaches a real client.
"""

from __future__ import annotations

import base64
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlsplit


class _Server:
    def __init__(self, handler_factory):
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler_factory(self))
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        self.requests: list[dict[str, Any]] = []

    def close(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()


class FakeSabnzbd(_Server):
    KEY = "sab-secret-key"

    def __init__(self):
        self.added: list[tuple[str, bytes, str]] = []
        self.queue: list[dict[str, Any]] = []
        self.history: list[dict[str, Any]] = []
        self.archive: list[dict[str, Any]] = []
        self.deleted: list[str] = []
        super().__init__(self._handler)

    def _handler(self, outer):
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _answer(self, body: Any, status: int = 200):
                data = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def _handle(self, upload: bytes = b""):
                url = urlsplit(self.path)
                query = {k: v[0] for k, v in parse_qs(url.query).items()}
                outer.requests.append({"path": url.path, **query})
                mode = query.get("mode")
                if mode == "version":
                    return self._answer({"version": "4.3.2"})
                if query.get("apikey") != outer.KEY:
                    return self._answer({"status": False, "error": "API Key Incorrect"})
                if mode == "get_cats":
                    return self._answer({"categories": ["*", "tv", "movies"]})
                if mode == "get_config":
                    return self._answer(
                        {
                            "config": {
                                "misc": {
                                    "complete_dir": "/downloads/complete",
                                    "download_dir": "/downloads/incomplete",
                                },
                                "categories": [
                                    {"name": "*", "dir": ""},
                                    {"name": "tv", "dir": "tv"},
                                    {"name": "movies", "dir": "/media/movies"},
                                ],
                            }
                        }
                    )
                if mode == "addfile":
                    outer.added.append((query.get("nzbname", ""), upload, query.get("cat", "")))
                    if getattr(outer, "drop_add_reply", False):
                        self.close_connection = True
                        return
                    return self._answer({"status": True, "nzo_ids": ["SABnzbd_nzo_abc"]})
                if mode == "queue" and query.get("name") == "delete":
                    outer.deleted.append(query["value"])
                    return self._answer({"status": True})
                if mode == "history" and query.get("name") == "delete":
                    return self._answer({"status": True})
                if mode == "queue":
                    return self._answer({"queue": {"slots": outer.queue}})
                if mode == "history":
                    if query.get("archive") == "1":
                        ids = query["nzo_ids"].split(",")
                        archived = [s for s in outer.archive if s["nzo_id"] in ids]
                        return self._answer({"history": {"slots": archived}})
                    return self._answer({"history": {"slots": outer.history}})
                return self._answer({"status": False, "error": "not implemented"})

            def do_GET(self):
                self._handle()

            def do_POST(self):
                length = int(self.headers.get("Content-Length", 0))
                self._handle(self.rfile.read(length))

        return Handler


class FakeNzbget(_Server):
    def __init__(self, username="nzbget", password="tegbzn6789"):
        self.credentials = "Basic " + base64.b64encode(f"{username}:{password}".encode()).decode()
        self.appended: list[list[Any]] = []
        self.groups: list[dict[str, Any]] = []
        self.history: list[dict[str, Any]] = []
        self.edits: list[list[Any]] = []
        super().__init__(self._handler)

    def _handler(self, outer):
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                length = int(self.headers.get("Content-Length", 0))
                call = json.loads(self.rfile.read(length))
                outer.requests.append(call)
                if self.headers.get("Authorization") != outer.credentials:
                    self.send_response(401)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                method, params = call["method"], call["params"]
                config = [
                    {"Name": "MainDir", "Value": "/data"},
                    {"Name": "DestDir", "Value": "${MainDir}/dst"},
                    {"Name": "InterDir", "Value": "${MainDir}/inter"},
                    {"Name": "Category1.Name", "Value": "Movies"},
                    {"Name": "Category1.DestDir", "Value": "/media/movies"},
                    {"Name": "Category2.Name", "Value": "TV"},
                    {"Name": "Category2.DestDir", "Value": ""},
                ]
                result: Any = {
                    "version": "21.1",
                    "config": config,
                    "listgroups": outer.groups,
                    "history": outer.history,
                    "append": 42,
                    "editqueue": True,
                }[method]
                if method == "append":
                    outer.appended.append(params)
                if method == "editqueue":
                    outer.edits.append(params)
                data = json.dumps({"version": "1.1", "id": call["id"], "result": result}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        return Handler


def reach_local_fakes(monkeypatch, fallback) -> None:
    """Let net.client talk to the fakes on 127.0.0.1 only: any other host goes to `fallback` (an
    httpx handler), so nothing can reach a real service."""
    import httpx

    from torrentlinker import net

    local = httpx.HTTPTransport()
    mock = httpx.MockTransport(fallback)

    class Router(httpx.BaseTransport):
        def handle_request(self, request: httpx.Request) -> httpx.Response:
            return (local if request.url.host == "127.0.0.1" else mock).handle_request(request)

    monkeypatch.setattr(
        net, "client", lambda service="", **kw: httpx.Client(transport=Router(), **kw)
    )
