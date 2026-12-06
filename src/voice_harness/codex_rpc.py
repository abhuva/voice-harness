"""The local Codex App Server JSONL transport."""

from concurrent.futures import Future
import itertools
import json
import logging
import os
from pathlib import Path
import platform
from queue import Queue
import shutil
import subprocess
from threading import Lock, Thread, current_thread
from time import monotonic

from .contracts import VoiceError


NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
MAX_FRAME = 32 * 1024 * 1024
RPC_SECONDS = 12
DISCONNECTED = "The Codex process is disconnected."
RPC_TIMEOUT = "Codex did not acknowledge the request. Check the session before retrying."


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


class CodexRpcError(VoiceError):
    def __init__(self, error):
        super().__init__(str(error.get("message", "Codex could not complete the request."))[:1200])
        self.code = error.get("code")


def reject_unsolicited(rpc, message):
    if "id" in message:
        rpc.write({"id": message["id"], "error": {"code": -32601, "message": "Unsupported client request."}},
                  wait=False)


class CodexRpc:
    def __init__(self, command, cwd, event, disconnected):
        self.event, self.disconnected = event, disconnected
        self.ids = itertools.count(1)
        self.lock = Lock()
        self.pending = {}
        self.writes = set()
        self.outgoing = Queue()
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
        self.writer = Thread(target=self._write, name="codex-jsonl-write", daemon=True)
        self.reader = Thread(target=self._read, name="codex-jsonl-read", daemon=True)
        self.writer.start()
        self.reader.start()

    def initialize(self, *, deadline=None):
        self.call("initialize", {"clientInfo": {"name": "voice_harness", "title": "Voice Harness", "version": "0.1.0"}},
                  deadline=deadline)
        self.write({"method": "initialized"}, deadline=deadline)

    def write(self, message, *, deadline=None, wait=True):
        deadline = self._deadline(deadline)
        frame = json.dumps(message, ensure_ascii=False).encode("utf-8") + b"\n"
        completion = Future() if wait else None
        with self.lock:
            if self.closed:
                raise VoiceError(DISCONNECTED)
            if monotonic() >= deadline:
                raise VoiceError(RPC_TIMEOUT)
            if completion is not None:
                self.writes.add(completion)
            self.outgoing.put_nowait((frame, completion))
        if completion is not None:
            self._wait(completion, deadline)

    def call(self, method, params, *, deadline=None):
        deadline = self._deadline(deadline)
        pending = Future()
        with self.lock:
            if self.closed:
                raise VoiceError(DISCONNECTED)
            ident = next(self.ids)
            self.pending[ident] = pending
        try:
            self.write({"id": ident, "method": method, "params": params}, deadline=deadline)
            reply = self._wait(pending, deadline)
            if "result" not in reply:
                raise CodexRpcError(reply.get("error", {}))
            return reply["result"]
        finally:
            with self.lock:
                self.pending.pop(ident, None)

    @staticmethod
    def _deadline(deadline):
        limit = monotonic() + RPC_SECONDS
        return limit if deadline is None else min(limit, deadline)

    def _wait(self, future, deadline):
        try:
            return future.result(timeout=max(0, deadline - monotonic()))
        except TimeoutError as exc:
            self._retire()
            self._terminate()
            raise VoiceError(RPC_TIMEOUT) from exc

    def _write(self):
        try:
            with self.process.stdin as pipe:
                while (outgoing := self.outgoing.get()) is not None:
                    frame, completion = outgoing
                    with self.lock:
                        if self.closed:
                            return
                    pipe.write(frame)
                    pipe.flush()
                    with self.lock:
                        if completion in self.writes:
                            self.writes.remove(completion)
                            completion.set_result(None)
        except (OSError, ValueError):
            self._retire()
            self._terminate()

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
                            pending.set_result(message)
        except VoiceError:
            pass
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            logging.getLogger(__name__).warning("Codex stopped delivering compatible JSONL events.")
        finally:
            self._retire()
            self._reap()
            self.process.stdout.close()
            self.disconnected(self)

    def _retire(self):
        with self.lock:
            if self.closed:
                return
            self.closed = True
            for future in (*self.pending.values(), *self.writes):
                future.set_exception(VoiceError(DISCONNECTED))
            self.pending.clear()
            self.writes.clear()
            self.outgoing.put_nowait(None)

    def _terminate(self):
        if self.process.poll() is None:
            try:
                self.process.terminate()
            except OSError:
                if self.process.poll() is None:
                    logging.getLogger(__name__).exception("Could not terminate Codex App Server.")

    def _reap(self):
        try:
            self.process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            self._terminate()
            try:
                self.process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=2)

    def close(self):
        self._retire()
        self._reap()
        for thread in (self.writer, self.reader):
            if thread is not current_thread():
                thread.join(timeout=2)
