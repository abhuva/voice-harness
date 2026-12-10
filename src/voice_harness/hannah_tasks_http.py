"""Opt-in loopback adapter for the Hannah Tasks HTTPS reverse proxy."""

import argparse
from contextlib import ExitStack
from hmac import compare_digest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import sqlite3
from threading import Thread

from .contracts import VoiceError
from .hannah_tasks import HannahTasks


APP_PATH = "/v1/hannah-tasks"
OPERATOR_PATH = "/v1/operator/hannah-tasks"
TOKEN = re.compile(r"[A-Za-z0-9_-]{32,128}")


class HannahTasksServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, state, port, token, *, operator=False):
        if not TOKEN.fullmatch(token):
            raise ValueError("Each Hannah Tasks listener needs a random URL-safe token of 32–128 characters.")
        self.authorization = ("Bearer " + token).encode("ascii")
        self.tasks = HannahTasks(state)
        self.operator = operator
        self.endpoint = OPERATOR_PATH if operator else APP_PATH
        super().__init__(("127.0.0.1", port), HannahTasksHandler)


class HannahTasksHandler(BaseHTTPRequestHandler):
    def setup(self):
        super().setup()
        self.connection.settimeout(4)

    def log_message(self, *_):
        pass

    def reply(self, status, result):
        body = json.dumps(result, ensure_ascii=False).encode("utf-8")
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)
        except OSError:
            pass

    def authorized(self):
        auth = self.headers.get_all("Authorization") or []
        return len(auth) == 1 and compare_digest(auth[0].encode("latin-1"), self.server.authorization)

    def do_GET(self):
        if not self.server.operator or self.path != self.server.endpoint:
            return self.reply(404, {"error": "Unknown path."})
        if not self.authorized():
            return self.reply(401, {"error": "Hannah Tasks requires authentication."})
        try:
            return self.reply(200, self.server.tasks.snapshot())
        except (OSError, sqlite3.Error):
            return self.reply(503, {"error": "Hannah Tasks is unavailable."})

    def do_POST(self):
        try:
            sizes = self.headers.get_all("Content-Length") or []
            if (self.headers.get_content_type() != "application/json" or self.headers.get("Transfer-Encoding")
                    or len(sizes) != 1 or not 0 < (size := int(sizes[0])) <= 16_384):
                raise ValueError
            # Consume the bounded body so Windows can deliver a rejection before closing.
            body = self.rfile.read(size)
            if len(body) != size:
                raise ValueError
            if self.path != self.server.endpoint:
                return self.reply(404, {"error": "Unknown path."})
            if not self.authorized():
                return self.reply(401, {"error": "Hannah Tasks requires authentication."})
            source = "Marc" if self.server.operator else "Hannah"
            result = self.server.tasks.change(json.loads(body), source=source)
        except (ValueError, RecursionError, TimeoutError):
            return self.reply(400, {"error": "Invalid task request."})
        except VoiceError as error:
            return self.reply(409, {"error": str(error)})
        except (OSError, sqlite3.Error):
            return self.reply(503, {"error": "Hannah Tasks is unavailable."})
        if not self.server.operator and "task" in result:
            task = result["task"]
            result = {"task": {field: task[field] for field in ("id", "title", "due", "done")}}
        return self.reply(200, result)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", type=Path, default=Path.cwd() / "var", help="Monitor's var directory")
    parser.add_argument("--port", type=int, default=8789)
    parser.add_argument("--operator-port", type=int, help="Enable the separate private Monitor listener")
    args = parser.parse_args()
    public_key = os.environ.get("HANNAH_TASKS_TOKEN", "")
    operator_key = os.environ.get("HANNAH_TASKS_OPERATOR_TOKEN", "")
    with ExitStack() as listeners:
        try:
            state = args.state.resolve()
            server = listeners.enter_context(HannahTasksServer(state, args.port, public_key))
            if args.operator_port is not None:
                if public_key == operator_key:
                    raise ValueError("Use separate Hannah Tasks tokens for Kindroid and Monitor.")
                operator = listeners.enter_context(
                    HannahTasksServer(state, args.operator_port, operator_key, operator=True))
                thread = Thread(target=operator.serve_forever, name="Hannah Tasks operator listener", daemon=True)
                thread.start()
                listeners.callback(thread.join)
                listeners.callback(operator.shutdown)
                print(f"Hannah Tasks operator listener at http://127.0.0.1:{operator.server_port}", flush=True)
        except (ValueError, OSError, OverflowError) as error:
            parser.error(str(error))
        print(f"Hannah Tasks App listener at http://127.0.0.1:{server.server_port}{APP_PATH}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
