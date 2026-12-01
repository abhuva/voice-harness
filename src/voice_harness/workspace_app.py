"""Serve the local workspace and relay its Monitor requests to the running host."""

import argparse
from hmac import compare_digest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
from secrets import token_urlsafe
import sys
from threading import Lock
from time import monotonic
from uuid import uuid4
import webbrowser

from PyQt6.QtCore import QCoreApplication
from PyQt6.QtNetwork import QLocalSocket

from .contracts import VoiceError
from .monitor_ipc import MAX_REPLY, MAX_REQUEST, decode, encode, socket_name


WEB = Path(__file__).with_name("workspace_web")
LAYOUT_LIMIT = 128 * 1024
ASSETS = {
    "/": ("index.html", "text/html"),
    "/workspace.css": ("workspace.css", "text/css"),
    "/workspace.js": ("workspace.js", "text/javascript"),
    "/view.js": ("view.js", "text/javascript"),
    "/nodes.js": ("nodes.js", "text/javascript"),
    "/activity.js": ("activity.js", "text/javascript"),
    "/configuration.js": ("configuration.js", "text/javascript"),
    "/diagnostics.js": ("diagnostics.js", "text/javascript"),
    "/vendor/trellis.js": ("vendor/trellis.js", "text/javascript"),
    "/vendor/trellis.css": ("vendor/trellis.css", "text/css"),
    "/vendor/LICENSE.md": ("vendor/LICENSE.md", "text/plain"),
    "/vendor/LICENSE-NONCOMMERCIAL.md": ("vendor/LICENSE-NONCOMMERCIAL.md", "text/plain"),
    "/vendor/LICENSE-COMMERCIAL.md": ("vendor/LICENSE-COMMERCIAL.md", "text/plain"),
}
COMMANDS = {"/api/routing": "save_routing", "/api/phone-output": "save_phone"}


def monitor_exchange(root, command, argument=None):
    peer = QLocalSocket()
    peer.setReadBufferSize(MAX_REPLY + 1)
    peer.connectToServer(socket_name(root))
    try:
        if not peer.waitForConnected(500):
            raise ConnectionError
        frame = encode({"command": command, "argument": argument})
        if len(frame) > MAX_REQUEST:
            raise ValueError
        if peer.write(frame) != len(frame):
            raise ConnectionError
        peer.flush()
        deadline = monotonic() + 2.5
        data = bytearray()
        while True:
            data.extend(bytes(peer.readAll()))
            if len(data) > MAX_REPLY:
                raise ValueError
            if data.endswith(b"\n"):
                message = decode(data)
                if "error" in message:
                    raise VoiceError(message["error"])
                return message["snapshot"]
            remaining = int((deadline - monotonic()) * 1000)
            if remaining <= 0 or not peer.waitForReadyRead(remaining) and not peer.bytesAvailable():
                raise ConnectionError
    finally:
        peer.abort()


class WorkspaceServer(ThreadingHTTPServer):
    def __init__(self, root):
        super().__init__(("127.0.0.1", 0), WorkspaceHandler)
        self.root = root
        self.origin = f"http://127.0.0.1:{self.server_port}"
        self.token = token_urlsafe(32)
        self.last_request = monotonic()
        self.layout = root / "var" / "workspace-layout.json"
        self.layout_lock = Lock()

    def read_layout(self):
        try:
            with self.layout.open("rb") as file:
                data = file.read(LAYOUT_LIMIT + 1)
            if len(data) <= LAYOUT_LIMIT:
                return json.loads(data)
        except (OSError, ValueError, RecursionError):
            pass
        return None

    def save_layout(self, layout):
        if not isinstance(layout, dict) or layout.get("schema") != 1:
            raise ValueError
        data = json.dumps(layout, separators=(",", ":"), allow_nan=False).encode()
        if len(data) > LAYOUT_LIMIT:
            raise ValueError
        with self.layout_lock:
            self.layout.parent.mkdir(parents=True, exist_ok=True)
            temporary = self.layout.with_name(f".workspace-{uuid4().hex}.tmp")
            try:
                temporary.write_bytes(data)
                temporary.replace(self.layout)
            finally:
                temporary.unlink(missing_ok=True)


class WorkspaceHandler(BaseHTTPRequestHandler):
    def setup(self):
        super().setup()
        self.connection.settimeout(4)

    def log_message(self, *_):
        pass

    def send(self, code, body, mime):
        try:
            self.send_response(code)
            self.send_header("Content-Type", f"{mime}; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Security-Policy",
                             "default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
                             "img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'")
            self.end_headers()
            self.wfile.write(body)
        except OSError:
            pass

    def json(self, code, data):
        self.send(code, json.dumps(data, separators=(",", ":")).encode(), "application/json")

    def local(self):
        return (self.headers.get_all("Host") == [f"127.0.0.1:{self.server.server_port}"]
                and self.headers.get_all("Origin") in (None, [self.server.origin]))

    def authorized(self):
        authorization = self.headers.get_all("Authorization")
        return (self.local() and authorization is not None and len(authorization) == 1
                and compare_digest(authorization[0].encode("latin-1"), f"Bearer {self.server.token}".encode()))

    def do_GET(self):
        if not self.local():
            return self.json(403, {"error": "This workspace requires a local connection."})
        if self.path in ASSETS:
            path, mime = ASSETS[self.path]
            return self.send(200, (WEB / path).read_bytes(), mime)
        if self.path not in ("/api/state", "/api/layout"):
            return self.json(404, {"error": "Unknown workspace path."})
        if not self.authorized():
            return self.json(403, {"error": "Open the workspace from the Monitor launcher."})
        self.server.last_request = monotonic()
        if self.path == "/api/layout":
            return self.json(200, {"layout": self.server.read_layout()})
        return self.exchange("snapshot")

    def do_PUT(self):
        if not self.authorized():
            return self.json(403, {"error": "Open the workspace from the Monitor launcher."})
        if self.path != "/api/layout" and self.path not in COMMANDS:
            return self.json(404, {"error": "Unknown workspace path."})
        self.server.last_request = monotonic()
        limit = LAYOUT_LIMIT if self.path == "/api/layout" else MAX_REQUEST
        try:
            lengths = self.headers.get_all("Content-Length") or []
            if (self.headers.get_content_type() != "application/json" or self.headers.get("Transfer-Encoding")
                    or len(lengths) != 1 or not 0 < (size := int(lengths[0])) <= limit):
                raise ValueError
            data = json.loads(self.rfile.read(size))
            if self.path == "/api/layout":
                self.server.save_layout(data)
                return self.json(200, {"saved": True})
            return self.exchange(COMMANDS[self.path], data)
        except (ValueError, RecursionError):
            return self.json(400, {"error": "Invalid workspace request."})
        except OSError:
            return self.json(500, {"error": "Could not read or save workspace settings."})

    def exchange(self, command, argument=None):
        try:
            snapshot = monitor_exchange(self.server.root, command, argument)
        except VoiceError as exc:
            return self.json(409, {"error": str(exc)})
        except OSError:
            return self.json(503, {"error": "Waiting for the local harness."})
        except (ValueError, KeyError, TypeError):
            return self.json(502, {"error": "The local harness returned an invalid response."})
        return self.json(200, {"snapshot": snapshot})


def main():
    parser = argparse.ArgumentParser(description="Open the Voice Harness Monitor workspace.")
    parser.add_argument("--root", type=Path, default=Path.cwd(), help="Directory used by the running harness")
    args = parser.parse_args()
    app = QCoreApplication([sys.argv[0]])
    with WorkspaceServer(args.root.resolve()) as server:
        server.timeout = 1
        if not webbrowser.open(f"{server.origin}/#{server.token}", new=1):
            print("Could not open the workspace in the default browser.", file=sys.stderr)
            return 1
        try:
            while monotonic() - server.last_request < 120:
                server.handle_request()
        except KeyboardInterrupt:
            pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
