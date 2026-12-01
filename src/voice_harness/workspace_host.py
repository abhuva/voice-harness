"""Start the Windows headless host and request graceful shutdown over Monitor IPC."""

import os
from pathlib import Path
import subprocess
from threading import Lock
from time import monotonic

from .contracts import VoiceError
from .windows_process import WindowsJob


STARTUP_TIMEOUT = 30


class WorkspaceHost:
    def __init__(self, root, assets, exchange):
        self.root = root
        self.assets = assets
        self.exchange = exchange
        self.lock = Lock()
        self.process = None
        self.job = None
        self.started = 0
        self.stopping = False
        self.failure = ""

    def status(self):
        with self.lock:
            return self._status()

    def _status(self):
        if self.job is not None and self.failure:
            return self._clean_startup()
        try:
            return self._connected(self.exchange(self.root, "host_status"))
        except VoiceError:
            try:
                self.exchange(self.root, "snapshot")
            except (OSError, VoiceError):
                pass
            else:
                return self._connected({"state": "running", "mode": "legacy"})
        except OSError:
            pass
        if self.process is None:
            return {"state": "failed", "message": self.failure} if self.failure else {"state": "stopped"}
        code = self.process.poll()
        if self.job is not None:
            if code is not None:
                self.failure = f"The headless host exited before Monitor connected (code {code})."
            elif monotonic() - self.started >= STARTUP_TIMEOUT:
                self.failure = "The headless host did not open its Monitor connection in time."
            if self.failure:
                return self._clean_startup()
            return {"state": "starting", "mode": "headless", "message": "Waiting for the local harness."}
        if code is None:
            if self.stopping:
                return {"state": "stopping", "mode": "headless", "message": "Waiting for local workers to close."}
            return {"state": "running", "mode": "headless", "message": "Waiting for its Monitor connection."}
        self.process.close()
        self.process = None
        self.failure = f"The headless host exited with code {code}." if code else ""
        return {"state": "failed", "message": self.failure} if self.failure else {"state": "stopped"}

    def _connected(self, state):
        if self.job is not None:
            self.job.close()
            self.job = None
        return state

    def _clean_startup(self):
        try:
            if self.job.active():
                self.job.terminate()
                if self.job.active():
                    return {"state": "stopping", "mode": "headless", "message": "Cleaning up the failed startup."}
        except OSError:
            return {"state": "stopping", "mode": "headless", "message": "Waiting to clean up the failed startup."}
        self.job.close()
        self.process.close()
        self.job = self.process = None
        return {"state": "failed", "message": self.failure}

    def start(self):
        with self.lock:
            state = self._status()
            if state["state"] not in ("stopped", "failed"):
                return state
            script = Path(__file__).resolve().parents[2] / "scripts" / "start.ps1"
            if os.name != "nt" or not script.is_file():
                raise VoiceError("Headless startup from Monitor requires the Windows checkout.")
            assets = self.assets or self.root / "var"
            if self.assets is None and not (assets / "voice/runtime/python.exe").is_file():
                assets = self.root.parent / "kindroid/var"
            if not (assets / "voice/runtime/python.exe").is_file():
                raise VoiceError("Restore the Windows speech bundle or launch Monitor with -Assets.")
            powershell = Path(os.environ.get("SystemRoot", "C:/Windows")) / "System32/WindowsPowerShell/v1.0/powershell.exe"
            args = [str(powershell), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(script),
                    "-Root", str(self.root), "-Headless", "-Assets", str(assets)]
            job = WindowsJob()
            try:
                self.process = job.launch(args, cwd=self.root, stdin=subprocess.DEVNULL,
                                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except OSError:
                job.close()
                raise
            self.job = job
            self.started = monotonic()
            self.stopping = False
            self.failure = ""
            return {"state": "starting", "mode": "headless", "message": "Starting the headless harness."}

    def stop(self):
        with self.lock:
            try:
                state = self.exchange(self.root, "stop_host")
                self.stopping = state["state"] == "stopping"
                return state
            except OSError:
                return self._status()

    def close(self):
        with self.lock:
            if self.job is not None:
                self.job.close()
                self.job = None
            if self.process is not None:
                self.process.close()
                self.process = None
