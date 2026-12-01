"""Start the Windows headless host and request graceful shutdown over Monitor IPC."""

import os
from pathlib import Path
import subprocess
from threading import Lock
from time import monotonic

from .contracts import VoiceError


class WorkspaceHost:
    def __init__(self, root, assets, exchange):
        self.root = root
        self.assets = assets
        self.exchange = exchange
        self.lock = Lock()
        self.process = None
        self.started = 0
        self.stopping = False

    def status(self):
        with self.lock:
            return self._status()

    def _status(self):
        try:
            return self.exchange(self.root, "host_status")
        except VoiceError:
            try:
                self.exchange(self.root, "snapshot")
            except (OSError, VoiceError):
                pass
            else:
                return {"state": "running", "mode": "legacy"}
        except OSError:
            pass
        if self.process is None:
            return {"state": "stopped"}
        code = self.process.poll()
        if code is None:
            if self.stopping:
                return {"state": "stopping", "mode": "headless", "message": "Waiting for local workers to close."}
            message = "Waiting for the local harness."
            if monotonic() - self.started > 30:
                message = "The process is still running. Waiting for its Monitor connection."
            return {"state": "starting", "mode": "headless", "message": message}
        return ({"state": "failed", "message": f"The headless host exited with code {code}."}
                if code else {"state": "stopped"})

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
            self.process = subprocess.Popen(args, cwd=self.root, stdin=subprocess.DEVNULL,
                                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                            creationflags=subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP)
            self.started = monotonic()
            self.stopping = False
            return {"state": "starting", "mode": "headless", "message": "Starting the headless harness."}

    def stop(self):
        with self.lock:
            try:
                state = self.exchange(self.root, "stop_host")
                self.stopping = state["state"] == "stopping"
                return state
            except OSError:
                return self._status()
