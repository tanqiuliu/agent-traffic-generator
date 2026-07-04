"""Dashboard HTTP server: static page, JSON snapshot, SSE stream (design §15.1).

Runs on a background thread beside the controller; it is a pure consumer of
UIState snapshots, so the engine never blocks on a slow browser.
"""

from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from atg.ui.page import PAGE
from atg.ui.state import UIState


class UIServer:
    def __init__(self, state: UIState, port: int, host: str = "127.0.0.1"):
        self.state = state
        server = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args: Any) -> None:
                pass

            def _body(self, status: int, content_type: str, data: bytes) -> None:
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self) -> None:
                try:
                    if self.path in ("/", "/index.html"):
                        self._body(200, "text/html; charset=utf-8", PAGE.encode())
                    elif self.path == "/api/snapshot":
                        self._body(200, "application/json",
                                   json.dumps(server.state.snapshot()).encode())
                    elif self.path == "/events":
                        self._events()
                    else:
                        self._body(404, "text/plain", b"not found")
                except (BrokenPipeError, ConnectionResetError):
                    pass  # browser went away

            def _events(self) -> None:
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-cache")
                self.end_headers()
                while not server._stopped.is_set():
                    snapshot = server.state.snapshot()
                    self.wfile.write(
                        f"data: {json.dumps(snapshot)}\n\n".encode())
                    self.wfile.flush()
                    if snapshot["state"] == "finished":
                        return
                    time.sleep(1.0)

        self._httpd = ThreadingHTTPServer((host, port), Handler)
        self.host = host
        self.port = self._httpd.server_address[1]
        self._stopped = threading.Event()

    @property
    def url(self) -> str:
        return f"http://{self.host}:{self.port}"

    def start(self) -> None:
        threading.Thread(target=self._httpd.serve_forever, daemon=True).start()

    def stop(self) -> None:
        self._stopped.set()
        self._httpd.shutdown()
        self._httpd.server_close()
