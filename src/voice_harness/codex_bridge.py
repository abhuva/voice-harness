"""Relay authenticated Monitor requests to configured Codex service endpoints."""

from hmac import compare_digest
from http.client import HTTPConnection, HTTPException, HTTPSConnection
import json
import os
import re
from secrets import token_hex
from urllib.parse import urlsplit

from .codex_service import (
    FRAME_LIMIT, KEY, LOCAL_PROOF, MANAGER_ROUTE, NONCE, PORT, SESSION_ROUTE, local_proof, read_key,
)
from .codex_sessions import CATALOG_RPC_SECONDS, IDENT
from .codex_skills import SKILLS_SECONDS
from .codex_startup import CodexStartup
from .codex_worktrees import WORKTREE_SECONDS
from .contracts import VoiceError
from .windows_process import windows_listener_pids


HOST_ID = re.compile(r"[a-z0-9][a-z0-9-]{0,39}")
TAILNET_NAME = re.compile(r"[a-z0-9][a-z0-9-]*\.[a-z0-9][a-z0-9-]*\.ts\.net")


class CodexBridge:
    def __init__(self, directory):
        self.directory = directory
        self.startup = CodexStartup(directory.parent, self.local_state)

    def local_key(self):
        return read_key(self.directory / "codex-service.key")

    def authenticate_local(self, http):
        key, nonce = self.local_key(), token_hex(32)
        http.request("GET", LOCAL_PROOF, headers={"X-Voice-Harness-Nonce": nonce})
        with http.getresponse() as response:
            if response.status != 200 or response.will_close:
                raise ConnectionError("The local Codex listener did not authenticate.")
            data = json.loads(response.read(256))
            proof = data.get("proof") if isinstance(data, dict) else None
            if not isinstance(proof, str) or not NONCE.fullmatch(proof) or not compare_digest(proof, local_proof(key, nonce)):
                raise ConnectionError("The local Codex listener did not authenticate.")
        if http.sock is None:
            raise ConnectionError("The authenticated Codex connection closed.")
        http.auto_open = False
        return key

    def local_session_root(self, ident):
        return self.local_directory(ident, "/v1/sessions/{}/location")

    def local_worktree_root(self, ident):
        return self.local_directory(ident, "/v1/manager/{}/folder")

    def local_directory(self, ident, route):
        if not isinstance(ident, str) or not IDENT.fullmatch(ident):
            raise VoiceError("Choose a local Codex session.")
        data = self.local_observation(route.format(ident))
        if isinstance(data, dict) and isinstance(data.get("root"), str):
            return data["root"]
        raise VoiceError("The local Codex session directory is unavailable.")

    def local_processes(self):
        if os.name == "nt" and windows_listener_pids(PORT) == set():
            return None
        try:
            return self.local_observation("/v1/processes", timeout=1)
        except VoiceError:
            return None

    def local_observation(self, route, *, timeout=3):
        http = HTTPConnection("127.0.0.1", PORT, timeout=timeout)
        try:
            key = self.authenticate_local(http)
            http.request("GET", route, headers={"Authorization": f"Bearer {key}"})
            with http.getresponse() as response:
                if response.status == 200 and response.headers.get_content_type() == "application/json":
                    body = response.read(FRAME_LIMIT + 1)
                    if len(body) <= FRAME_LIMIT:
                        return json.loads(body)
        except (OSError, ValueError, HTTPException, RecursionError):
            return None
        finally:
            http.close()

    def local_state(self):
        if os.name == "nt" and windows_listener_pids(PORT) == set():
            return "absent"
        http = HTTPConnection("127.0.0.1", PORT, timeout=1.5)
        try:
            try:
                http.connect()
            except ConnectionRefusedError:
                return "absent"
            key = self.authenticate_local(http)
            http.request("GET", "/v1/sessions", headers={"Authorization": f"Bearer {key}"})
            with http.getresponse() as response:
                if response.status == 200 and response.headers.get_content_type() == "application/json":
                    reply = json.loads(response.read(FRAME_LIMIT + 1))
                    if isinstance(reply, dict) and isinstance(reply.get("sessions"), list):
                        return "ready"
        except (OSError, ValueError, VoiceError, HTTPException, RecursionError):
            pass
        finally:
            http.close()
        return "occupied"

    def peers(self):
        try:
            data = json.loads((self.directory / "codex-peers.json").read_text(encoding="utf-8-sig"))
        except FileNotFoundError:
            return {}
        try:
            if not isinstance(data, dict):
                raise ValueError
            peers = {}
            for ident, peer in data.items():
                if not HOST_ID.fullmatch(ident) or ident == "local" or not isinstance(peer, dict):
                    raise ValueError
                name, url, key = (peer.get(field) for field in ("name", "url", "key"))
                if not all(isinstance(value, str) for value in (name, url, key)):
                    raise ValueError
                address = urlsplit(url)
                if not (0 < len(name) <= 120 and KEY.fullmatch(key) and address.scheme == "https"
                        and TAILNET_NAME.fullmatch(address.hostname or "") and address.username is None
                        and not address.query and not address.fragment and address.path in ("", "/")):
                    raise ValueError
                peers[ident] = (name, address.hostname, address.port or 443, key)
            return peers
        except ValueError as exc:
            raise VoiceError("Check the remote Codex entries in var/codex-peers.json.") from exc

    def relay(self, handler, data=None):
        if handler.path == "/api/codex/local/start" and handler.command == "PUT":
            return handler.json(200, self.startup.ensure())
        try:
            peers = self.peers()
        except (VoiceError, OSError, ValueError):
            if handler.path == "/api/codex/hosts":
                return handler.json(200, {"hosts": [{"id": "local", "name": "This machine"}],
                                          "notice": "Check the remote Codex entries in var/codex-peers.json."})
            peers = {}
        if handler.path == "/api/codex/hosts" and handler.command == "GET":
            return handler.json(200, {"hosts": [{"id": "local", "name": "This machine"},
                                              *({"id": ident, "name": peer[0]} for ident, peer in peers.items())]})
        ident, separator, path = handler.path.removeprefix("/api/codex/").partition("/")
        endpoint = "/v1/" + path
        route = SESSION_ROUTE.fullmatch(endpoint)
        management = MANAGER_ROUTE.fullmatch(endpoint) if ident == "local" else None
        watch = bool(route and route[2] == "events")
        allowed = (endpoint in ("/v1/catalog", "/v1/sessions", "/v1/usage") or watch) if handler.command == "GET" else (
            endpoint == "/v1/sessions" or route and route[2] not in ("events", "location", "task-result"))
        allowed = allowed or (endpoint == "/v1/skills" and handler.command in ("GET", "PUT"))
        if ident == "local":
            allowed = allowed or (handler.command == "GET" and (
                endpoint == "/v1/manager" or management and management[2] == "worktree")) or (
                handler.command == "PUT" and management and management[2] in ("settings", "remove", "delete"))
        if not separator or not allowed or ident != "local" and ident not in peers:
            return handler.json(404, {"error": "Unknown Codex host or route."})
        http = None
        streaming = False
        timeout = CATALOG_RPC_SECONDS + 12 if endpoint == "/v1/catalog" or route and route[2] in (
            "send", "send-media") else 16
        if endpoint == "/v1/skills" and handler.command == "PUT":
            timeout = SKILLS_SECONDS + 12
        if endpoint == "/v1/sessions" and handler.command == "PUT" and (
                data.get("worktree") is True or data.keys() == {"id"}):
            timeout = CATALOG_RPC_SECONDS + WORKTREE_SECONDS + 24
        if management:
            timeout = 85 if management[2] == "remove" else 45
        try:
            if ident == "local":
                http = HTTPConnection("127.0.0.1", PORT, timeout=timeout)
                key = self.authenticate_local(http)
            else:
                _, host, port, key = peers[ident]
                http = HTTPSConnection(host, port, timeout=timeout)
            headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
            body = json.dumps(data, ensure_ascii=False).encode("utf-8", "backslashreplace") if data is not None else None
            http.request(handler.command, endpoint, body=body, headers=headers)
            with http.getresponse() as response:
                if watch and response.status == 200 and response.headers.get_content_type() == "application/x-ndjson":
                    streaming = True
                    handler.send_response(200)
                    handler.send_header("Content-Type", "application/x-ndjson; charset=utf-8")
                    handler.send_header("Cache-Control", "no-store")
                    handler.send_header("X-Content-Type-Options", "nosniff")
                    handler.end_headers()
                    while frame := response.readline(FRAME_LIMIT + 1):
                        if len(frame) > FRAME_LIMIT:
                            break
                        handler.wfile.write(frame)
                        handler.wfile.flush()
                    return
                if response.headers.get_content_type() == "application/json" and 200 <= response.status <= 599:
                    return handler.json(response.status, json.loads(response.read(FRAME_LIMIT + 1)))
        except VoiceError as exc:
            return handler.json(409, {"error": str(exc)})
        except (OSError, ValueError, HTTPException):
            pass
        finally:
            if http:
                http.close()
        if not streaming:
            handler.json(503, {"error": "Codex service unavailable on the selected machine. Check that it is running."})
