"""Optional localhost-only progress control for interactive integrations."""

from __future__ import annotations

import json
import threading
from dataclasses import asdict, dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit


@dataclass
class ProgressState:
    status: str = "IDLE"
    completed: int = 0
    total: int = 0

    def snapshot(self) -> dict:
        with _state_lock:
            return asdict(self)

    def start(self, total: int):
        if total < 0:
            raise ValueError("Total progress must be nonnegative")
        with _state_lock:
            self.total = total
            self.completed = 0
            self.status = "RUNNING"

    def advance(self, amount: int = 1):
        with _state_lock:
            if self.status != "RUNNING" or amount < 0:
                return
            self.completed = min(self.total, self.completed + amount)
            if self.completed == self.total:
                self.status = "COMPLETED"

    def stop(self):
        with _state_lock:
            if self.status == "RUNNING":
                self.status = "STOPPED"

    def resume(self):
        with _state_lock:
            if self.status == "STOPPED":
                self.status = "RUNNING"


_state_lock = threading.RLock()


class _Handler(BaseHTTPRequestHandler):
    state: ProgressState

    def _send(self, status: int, payload: dict):
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy", "default-src 'none'")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if urlsplit(self.path).path not in ("/", "/health", "/progress"):
            self._send(404, {"status": "NOT_FOUND"})
            return
        self._send(200, self.state.snapshot())

    def do_POST(self):
        path = urlsplit(self.path).path
        if path == "/stop":
            self.state.stop()
        elif path == "/resume":
            self.state.resume()
        else:
            self._send(404, {"status": "NOT_FOUND"})
            return
        self._send(200, self.state.snapshot())

    def log_message(self, *_args):
        return


def create_loopback_server(state: ProgressState | None = None, port: int = 0):
    """Create a server bound exclusively to loopback. Caller owns shutdown()."""
    if port < 0 or port > 65535:
        raise ValueError("Invalid loopback port")
    progress = state or ProgressState()
    handler = type("LoopbackHandler", (_Handler,), {"state": progress})
    return ThreadingHTTPServer(("127.0.0.1", port), handler)
