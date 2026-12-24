"""Serve the real Web UI with example data and the wide-shell preview layout (issue #165).

Run .venv/bin/python docs/specs/wide-shell/serve.py from the repository root, then open
http://127.0.0.1:8766/wide-shell-preview/signin, which signs in for you. No real accounts or
clients are used: the torrent client is a fake, and every connection outside this server is
refused.
"""

import ipaddress
import json
import socket
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import uvicorn

ROOT = Path(__file__).resolve().parents[3]
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from tests.test_web_plan_execution import prepared, second_client  # noqa: E402
from torrentlinker.web.app import create_app  # noqa: E402

PORT = 8766
PASSWORD = "wide-shell-preview-only"
PREVIEW = {"preview.css": "text/css", "preview.js": "text/javascript"}
TAGS = (
    b'<link rel="stylesheet" href="wide-shell-preview/preview.css">'
    b'<script src="wide-shell-preview/preview.js" defer></script></head>'
)


class Preview:
    """Adds the preview stylesheet and toggle to the real page; serves their two files."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        path = scope.get("path", "") if scope["type"] == "http" else ""
        name = path.removeprefix("/wide-shell-preview/")
        if name in PREVIEW and path != name:
            body = (HERE / name).read_bytes()
            await send(
                {
                    "type": "http.response.start",
                    "status": 200,
                    "headers": [
                        (b"content-type", PREVIEW[name].encode()),
                        (b"content-length", str(len(body)).encode()),
                        (b"cache-control", b"no-store"),
                    ],
                }
            )
            await send({"type": "http.response.body", "body": body})
            return
        if path == "/wide-shell-preview/signin":
            await self.sign_in(scope, send)
            return
        if path != "/":
            await self.app(scope, receive, send)
            return
        start, chunks = {}, []

        async def capture(message):
            if message["type"] == "http.response.start":
                start.update(message)
            elif message["type"] == "http.response.body":
                chunks.append(message.get("body", b""))
                if not message.get("more_body"):
                    body = b"".join(chunks).replace(b"</head>", TAGS, 1)
                    headers = [(k, v) for k, v in start["headers"] if k != b"content-length"]
                    headers.append((b"content-length", str(len(body)).encode()))
                    await send({**start, "headers": headers})
                    await send({"type": "http.response.body", "body": body})

        await self.app(scope, receive, capture)

    async def sign_in(self, scope, send):
        """Signs in as the Owner with the preview password, then opens the page."""
        body = json.dumps({"password": PASSWORD}).encode()
        host = dict(scope["headers"]).get(b"host", f"127.0.0.1:{PORT}".encode())
        login = {
            **scope,
            "method": "POST",
            "path": "/api/login",
            "raw_path": b"/api/login",
            "query_string": b"",
            "headers": [
                (b"host", host),
                (b"origin", b"http://" + host),
                (b"content-type", b"application/json"),
                (b"content-length", str(len(body)).encode()),
                (b"x-torrentlinker", b"1"),
            ],
        }
        sent = False

        async def receive():
            nonlocal sent
            if sent:
                return {"type": "http.disconnect"}
            sent = True
            return {"type": "http.request", "body": body, "more_body": False}

        cookies, answer = [], []

        async def capture(message):
            if message["type"] == "http.response.start":
                answer.append(message["status"])
                cookies.extend(v for k, v in message["headers"] if k == b"set-cookie")
            elif message["type"] == "http.response.body":
                answer.append(message.get("body", b""))

        await self.app(login, receive, capture)
        if answer and answer[0] == 200:
            headers = [(b"location", b"/"), *[(b"set-cookie", c) for c in cookies]]
            await send({"type": "http.response.start", "status": 303, "headers": headers})
            await send({"type": "http.response.body", "body": b""})
            return
        text = b"Preview sign-in failed: " + b"".join(answer[1:])
        await send(
            {
                "type": "http.response.start",
                "status": 502,
                "headers": [(b"content-type", b"text/plain; charset=utf-8")],
            }
        )
        await send({"type": "http.response.body", "body": text})


def main():
    connect = socket.socket.connect

    def this_server_only(sock, address):
        if sock.family in (socket.AF_INET, socket.AF_INET6):
            host, port = address[0], address[1]
            if not (ipaddress.ip_address(host).is_loopback and port == PORT):
                raise OSError("The wide-shell preview refuses outside connections")
        return connect(sock, address)

    with TemporaryDirectory(prefix="tl-wide-shell-") as temp:
        config, setup, client, _ = prepared(Path(temp))
        second_client(Path(temp), setup, client)
        setup.settings.language = "fr"
        setup.settings.theme = "dark"
        setup.save()
        app = create_app(
            config, password=PASSWORD, service_override=setup, monitor_verifications=False
        )
        print(f"Wide-shell preview: http://127.0.0.1:{PORT}/wide-shell-preview/signin")
        with patch.object(socket.socket, "connect", this_server_only):
            uvicorn.run(Preview(app), host="127.0.0.1", port=PORT, log_level="warning")


if __name__ == "__main__":
    main()
