"""Local HTTP server with controlled delays, statuses and payloads."""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlparse

import pytest


class Handler(BaseHTTPRequestHandler):
    flaky_counter = 0
    lock = threading.Lock()

    def log_message(self, format: str, *args: Any) -> None:
        pass

    def _send(self, code: int, payload: Any, headers: dict[str, str] | None = None) -> None:
        body = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("X-Served-By", "test-server")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _handle(self) -> None:
        url = urlparse(self.path)
        query = parse_qs(url.query)
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b""
        if "delay" in query:
            time.sleep(float(query["delay"][0]) / 1000.0)
        path = url.path
        if path == "/health":
            self._send(200, {"status": "ok", "version": "1.2.3", "items": [{"id": 1}]})
        elif path.startswith("/status/"):
            self._send(int(path.rsplit("/", 1)[1]), {"path": path})
        elif path == "/flaky":
            every = int(query.get("every", ["3"])[0])
            with Handler.lock:
                Handler.flaky_counter += 1
                n = Handler.flaky_counter
            self._send(500 if n % every == 0 else 200, {"n": n})
        elif path == "/echo":
            try:
                payload = json.loads(raw) if raw else None
            except ValueError:
                payload = raw.decode()
            self._send(200, {"method": self.command, "body": payload})
        elif path == "/whoami":
            self._send(200, {"authorization": self.headers.get("Authorization")})
        elif path == "/text":
            self._send(200, b"plain text", {"Content-Type": "text/plain"})
        elif path == "/redirect":
            self._send(302, b"", {"Location": "/health"})
        else:
            self._send(404, {"error": "not found"})

    do_GET = _handle
    do_POST = _handle
    do_PUT = _handle
    do_PATCH = _handle
    do_DELETE = _handle


@pytest.fixture(scope="session")
def server() -> Iterator[str]:
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()
    httpd.server_close()


@pytest.fixture(autouse=True)
def _reset() -> None:
    Handler.flaky_counter = 0
