"""Loopback HTTP entry point for the independent Codex session service."""

import argparse
from hmac import compare_digest, digest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
import os
from pathlib import Path
import re
from secrets import token_urlsafe
from stat import S_IMODE
from tempfile import NamedTemporaryFile
from threading import Thread

from .codex_rpc import codex_executable
from .codex_media import MEDIA_BODY_LIMIT
from .codex_sessions import CodexSessions
from .contracts import VoiceError


PORT = 18773
REMOTE_PORT = 18774
BODY_LIMIT = 64 * 1024
FRAME_LIMIT = 16 * 1024 * 1024
KEY = re.compile(r"[A-Za-z0-9_-]{43,128}")
SESSION_ROUTE = re.compile(r"/v1/sessions/([0-9a-f]{32})/(events|location|send|send-media|stop|approve|task-result)")
MANAGER_ROUTE = re.compile(r"/v1/manager/([0-9a-f]{32})/(worktree|folder|settings|remove|delete)")
LOCAL_PROOF = "/v1/local-proof"
NONCE = re.compile(r"[0-9a-f]{64}")
LOG = logging.getLogger(__name__)
POSIX = os.name == "posix"


def local_proof(key, nonce):
    return digest(key.encode("ascii"), b"voice-harness/Codex/local/v1\0" + nonce.encode("ascii"), "sha256").hex()


def read_key(path):
    with path.open(encoding="ascii") as file:
        if POSIX and S_IMODE(os.fstat(file.fileno()).st_mode) & ~0o600:
            raise VoiceError(f"{path.name} has unsafe permissions. Restrict it to the owner and rotate the key.")
        value = file.read().strip()
    if not KEY.fullmatch(value):
        raise VoiceError(f"Invalid service key in {path.name}.")
    return value


def key_file(path):
    try:
        return read_key(path)
    except FileNotFoundError:
        pass
    temporary = None
    try:
        with NamedTemporaryFile(mode="w", encoding="ascii", prefix=f".{path.name}-", dir=path.parent,
                                delete=False) as file:
            temporary = Path(file.name)
            if POSIX:
                os.fchmod(file.fileno(), 0o600)
            file.write(token_urlsafe(32) + "\n")
            file.flush()
            os.fsync(file.fileno())
        try:
            if POSIX:
                os.link(temporary, path)
            else:
                temporary.rename(path)  # On Windows rename fails if the destination exists.
        except FileExistsError:
            pass
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return read_key(path)


def remote_settings(directory):
    config = json.loads((directory / "codex-service.json").read_text(encoding="utf-8-sig"))
    if (not isinstance(config, dict) or not isinstance(config.get("roots"), dict)
            or not config["roots"] or not all(isinstance(name, str) and 0 < len(name) <= 120
                and isinstance(path, str) and Path(path).is_absolute() for name, path in config["roots"].items())
            or not isinstance(config.get("allow_full", False), bool)):
        raise VoiceError("Configure named, absolute project folders in var/codex-service.json.")
    return config


class Listener(ThreadingHTTPServer):
    allow_reuse_address = POSIX
    allow_reuse_port = False

    def __init__(self, address, scope):
        super().__init__(address, CodexHandler)
        self.scope = scope


class CodexServer(Listener):
    def __init__(self, address, root, command, remote_address=None):
        # Claim the port before touching session state.
        self.remote = None
        self.sessions = None
        super().__init__(address, "local")
        try:
            if remote_address is not None:
                self.remote = Listener(remote_address, "remote")
            directory = root / "var"
            directory.mkdir(exist_ok=True)
            self.key = key_file(directory / "codex-service.key")
            config = remote_settings(directory) if self.remote else None
            if self.remote:
                self.remote.key = key_file(directory / "codex-remote.key")
                if self.remote.key == self.key:
                    raise VoiceError("Use separate local and remote service keys.")
            self.sessions = CodexSessions(directory / "codex-sessions", root, command, config)
            if self.remote:
                self.remote.sessions = self.sessions
        except BaseException:
            self.server_close()
            raise

    def server_close(self):
        super().server_close()
        if self.remote is not None:
            self.remote.server_close()
        if self.sessions is not None:
            self.sessions.close()


class CodexHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def setup(self):
        super().setup()
        self.connection.settimeout(8)

    def log_message(self, *_):
        pass

    def scope(self):
        values = self.headers.get_all("Authorization") or []
        if len(values) != 1:
            return None
        token = values[0].removeprefix("Bearer ")
        if values[0] == token or not KEY.fullmatch(token):
            return None
        return self.server.scope if compare_digest(token, self.server.key) else None

    def json(self, code, data):
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if self.close_connection:
            self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self.dispatch()

    def do_PUT(self):
        self.dispatch()

    def read_body(self, limit=BODY_LIMIT):
        values = self.headers.get_all("Content-Length") or []
        if (len(values) != 1 or self.headers.get("Transfer-Encoding")
                or self.headers.get_content_type() != "application/json"
                or not 0 < (size := int(values[0])) <= limit):
            raise ValueError
        data = json.loads(self.rfile.read(size))
        if not isinstance(data, dict):
            raise ValueError
        return data

    def dispatch(self):
        try:
            if self.command == "GET" and self.path == LOCAL_PROOF and self.server.scope == "local":
                nonce = self.headers.get("X-Voice-Harness-Nonce", "")
                if not NONCE.fullmatch(nonce):
                    return self.json(400, {"error": "Invalid Codex service challenge."})
                return self.json(200, {"proof": local_proof(self.server.key, nonce)})
            self.close_connection = True
            scope = self.scope()
            if not scope:
                return self.json(403, {"error": "The Codex service key was refused."})
            sessions = self.server.sessions
            if self.path == "/v1/manager" or self.path.startswith("/v1/manager/"):
                return self.manage(sessions.management, scope)
            if self.path == "/v1/skills":
                result = (sessions.skills.targets(scope) if self.command == "GET"
                          else sessions.skills.read(scope, self.read_body()))
                return self.json(200, result)
            if self.command == "GET":
                if self.path == "/v1/processes" and scope == "local":
                    return self.json(200, sessions.processes())
                if self.path == "/v1/catalog":
                    return self.json(200, sessions.catalog(scope))
                if self.path == "/v1/usage":
                    return self.json(200, sessions.usage())
                if self.path == "/v1/sessions":
                    return self.json(200, {"sessions": sessions.list(scope)})
                match = SESSION_ROUTE.fullmatch(self.path)
                if match and match[2] == "location" and scope == "local":
                    session = sessions.get(scope, match[1])
                    return self.json(200, {"root": session.record["root"]})
                if match and match[2] == "task-result" and scope == "local":
                    return self.json(200, sessions.lookup(scope, match[1]).task_result())
                if match and match[2] == "events":
                    session = sessions.get(scope, match[1], for_events=True)
                    if session.record.get("deleted"):
                        return self.json(410, {"error": "This Codex conversation was deleted."})
                    self.send_response(200)
                    self.send_header("Content-Type", "application/x-ndjson; charset=utf-8")
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("Connection", "close")
                    self.end_headers()
                    for frame in session.frames():
                        self.wfile.write(frame)
                        self.wfile.flush()
                    return
            elif self.path == "/v1/sessions":
                return self.json(200, {"session": sessions.create(scope, self.read_body())})
            else:
                match = SESSION_ROUTE.fullmatch(self.path)
                if match and match[2] not in ("events", "location", "task-result"):
                    media = match[2] == "send-media"
                    data = self.read_body(MEDIA_BODY_LIMIT if media else BODY_LIMIT)
                    session = sessions.get(scope, match[1], for_stop=match[2] == "stop")
                    if media or match[2] == "send":
                        session.send(data, media=media)
                    elif match[2] == "stop":
                        session.stop(data)
                    else:
                        session.approve(data)
                    return self.json(202, {"accepted": True})
            return self.json(404, {"error": "Unknown Codex route."})
        except (ConnectionError, TimeoutError):
            pass
        except VoiceError as exc:
            self.json(409, {"error": str(exc)})
        except (ValueError, RecursionError):
            self.json(400, {"error": "Invalid Codex request."})
        except OSError:
            LOG.exception("Codex service operation failed.")
            self.json(500, {"error": "The Codex service could not read or save session state."})

    def manage(self, manager, scope):
        if scope != "local":
            return self.json(404, {"error": "Unknown Codex route."})
        if self.command == "GET" and self.path == "/v1/manager":
            return self.json(200, manager.inventory())
        match = MANAGER_ROUTE.fullmatch(self.path)
        if match:
            ident, action = match.groups()
            session = manager.session(ident)
            if self.command == "GET" and action == "worktree":
                return self.json(200, manager.worktree(session))
            if self.command == "GET" and action == "folder":
                return self.json(200, {"root": manager.folder(session)})
            if self.command == "PUT" and action in ("settings", "remove", "delete"):
                data = self.read_body()
                if action == "settings":
                    return self.json(200, {"session": manager.settings(session, data)})
                if data != {"confirm": True} or data["confirm"] is not True:
                    raise ValueError
                if action == "remove":
                    manager.remove_worktree(session)
                else:
                    manager.delete(session)
                return self.json(200, {"session": session.info()})
        return self.json(404, {"error": "Unknown Codex route."})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument("--codex", type=Path)
    parser.add_argument("--remote", action="store_true")
    args = parser.parse_args()
    try:
        remote_address = ("127.0.0.1", REMOTE_PORT) if args.remote else None
        with CodexServer(("127.0.0.1", PORT), args.root.resolve(), [str(codex_executable(args.codex))],
                         remote_address) as server:
            remote = server.remote
            if remote:
                Thread(target=remote.serve_forever, name="codex-tailnet", daemon=True).start()
            try:
                print(f"Codex service listening on 127.0.0.1:{PORT}.", flush=True)
                if remote:
                    print(f"Remote Codex listener on 127.0.0.1:{REMOTE_PORT}.", flush=True)
                server.serve_forever()
            finally:
                if remote:
                    remote.shutdown()
    except KeyboardInterrupt:
        return 0
    except (OSError, VoiceError, ValueError) as exc:
        parser.exit(1, f"Could not start the Codex service: {exc}\n")


if __name__ == "__main__":
    raise SystemExit(main())
