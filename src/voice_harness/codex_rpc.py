"""The local Codex App Server JSONL transport."""

import itertools
import json
import logging
import os
from pathlib import Path
import platform
from queue import Empty, Queue
import shutil
import subprocess
from threading import Lock, Thread

from .contracts import VoiceError


NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
MAX_FRAME = 32 * 1024 * 1024


def npm_codex(modules):
    machine = {"amd64": ("x64", "x86_64"), "arm64": ("arm64", "aarch64")}.get(platform.machine().lower())
    if not machine:
        return None
    package, target = machine
    for name in (f"codex-win32-{package}", "codex"):
        vendor = modules / "@openai" / name / "vendor" / f"{target}-pc-windows-msvc"
        for folder in ("bin", "codex"):
            path = vendor / folder / "codex.exe"
            if path.is_file():
                return path
    return None


def windows_npm_locations():
    home = Path.home()
    appdata = Path(os.environ.get("APPDATA") or home / "AppData" / "Roaming")
    local = Path(os.environ.get("LOCALAPPDATA") or home / "AppData" / "Local")
    scoop = Path(os.environ.get("SCOOP") or home / "scoop")
    yield appdata / "npm" / "node_modules"
    caches = [local / "npm-cache", scoop / "persist" / "nodejs" / "cache",
              scoop / "persist" / "nodejs-lts" / "cache"]
    if configured := os.environ.get("NPM_CONFIG_CACHE"):
        if Path(configured).is_absolute():
            caches.append(Path(configured))
    installed = []
    for cache in dict.fromkeys(caches):
        for entry in (cache / "_npx").glob("*"):
            modules = entry / "node_modules"
            try:
                updated = (modules / "@openai" / "codex" / "package.json").stat().st_mtime
            except OSError:
                continue
            installed.append((updated, modules))
    for _, modules in sorted(installed, reverse=True):
        yield modules


def codex_executable(override=None):
    command = override or shutil.which("codex.exe") or shutil.which("codex")
    if command:
        path = Path(command).resolve()
        if path.is_file() and path.suffix.lower() not in (".cmd", ".bat", ".ps1"):
            return path
    if override is None and os.name == "nt":
        if shim := shutil.which("codex.cmd"):
            base = Path(shim).resolve().parent
            modules = base.parent if base.name == ".bin" else base / "node_modules"
            if path := npm_codex(modules):
                return path
        # A desktop launcher inherits the registered Windows PATH, which can omit npm's shell-only shim.
        for modules in windows_npm_locations():
            if path := npm_codex(modules):
                return path.resolve()
    raise VoiceError("Install Codex CLI or start the Codex service with an explicit Codex executable.")


class CodexRpc:
    def __init__(self, command, cwd, event, disconnected):
        self.event, self.disconnected = event, disconnected
        self.ids = itertools.count(1)
        self.lock = Lock()
        self.pending = {}
        self.closed = False
        environment = os.environ.copy()
        for key in ("VOICE_HARNESS_TAILNET_TOKEN", "KINDROID_API_KEY", "KINDROID_AI_ID"):
            environment.pop(key, None)
        try:
            self.process = subprocess.Popen(
                [*command, "app-server", "--listen", "stdio://"], cwd=cwd,
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                creationflags=NO_WINDOW, env=environment,
            )
        except OSError as exc:
            raise VoiceError("Could not start Codex App Server.") from exc
        self.reader = Thread(target=self._read, name="codex-jsonl", daemon=True)
        self.reader.start()

    def initialize(self):
        self.call("initialize", {"clientInfo": {"name": "voice_harness", "title": "Voice Harness", "version": "0.1.0"}})
        self.write({"method": "initialized"})

    def write(self, message):
        frame = json.dumps(message, ensure_ascii=False).encode("utf-8") + b"\n"
        with self.lock:
            if self.closed:
                raise VoiceError("The Codex process is disconnected.")
            try:
                self.process.stdin.write(frame)
                self.process.stdin.flush()
            except (OSError, ValueError) as exc:
                raise VoiceError("The Codex process is disconnected.") from exc

    def call(self, method, params):
        pending = Queue(maxsize=1)
        with self.lock:
            ident = next(self.ids)
            self.pending[ident] = pending
        try:
            self.write({"id": ident, "method": method, "params": params})
            reply = pending.get(timeout=12)
            if "result" not in reply:
                error = reply.get("error", {}).get("message", "Codex could not complete the request.")
                raise VoiceError(str(error)[:1200])
            return reply["result"]
        except Empty as exc:
            raise VoiceError("Codex did not acknowledge the request. Check the session before retrying.") from exc
        finally:
            with self.lock:
                self.pending.pop(ident, None)

    def _read(self):
        try:
            while frame := self.process.stdout.readline(MAX_FRAME + 1):
                if len(frame) > MAX_FRAME:
                    break
                message = json.loads(frame)
                if "method" in message:
                    self.event(self, message)
                else:
                    with self.lock:
                        pending = self.pending.pop(message.get("id"), None)
                    if pending is not None:
                        pending.put_nowait(message)
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            logging.getLogger(__name__).warning("Codex stopped delivering compatible JSONL events.")
        finally:
            with self.lock:
                self.closed = True
                for pending in self.pending.values():
                    pending.put_nowait({"error": {"message": "The Codex process disconnected."}})
                self.pending.clear()
            self.disconnected(self)

    def close(self):
        with self.lock:
            self.closed = True
            self.process.stdin.close()
        try:
            self.process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            self.process.terminate()
            try:
                self.process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=2)
        self.reader.join(timeout=2)
        self.process.stdout.close()
