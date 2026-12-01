"""Start the Windows Codex service on demand for Monitor."""

from concurrent.futures import Future
import os
from pathlib import Path
import subprocess
from threading import Lock
from time import monotonic, sleep

from .contracts import VoiceError
from .windows_process import WindowsJob


STARTUP_TIMEOUT = 12
STARTUP_LOG = "codex-startup.log"


class CodexStartup:
    def __init__(self, root, probe):
        self.root, self.probe = root, probe
        self.lock = Lock()
        self.pending = None

    def ensure(self):
        with self.lock:
            owner = self.pending is None
            if owner:
                self.pending = Future()
            pending = self.pending
        if owner:
            try:
                self._ensure()
            except Exception as exc:
                pending.set_exception(exc)
            else:
                pending.set_result({"state": "running"})
            finally:
                with self.lock:
                    self.pending = None
        return pending.result()

    def _ensure(self):
        deadline = monotonic() + STARTUP_TIMEOUT
        job = process = None
        ready = False
        try:
            while True:
                state = self.probe()
                if state == "ready":
                    ready = True
                    return
                if state == "absent" and process is not None and (code := process.poll()) is not None:
                    raise VoiceError(f"Codex startup exited with code {code}. See var/{STARTUP_LOG} for details.")
                if monotonic() >= deadline:
                    details = (f"See var/{STARTUP_LOG} for details." if process is not None
                               else "Check for another process using the Codex port.")
                    raise VoiceError(f"Codex did not become ready. {details}")
                if state == "absent" and process is None:
                    job, process = self.launch()
                sleep(0.15)
        finally:
            if job is not None:
                try:
                    if not ready and job.active():
                        job.terminate()
                finally:
                    process.close()
                    job.close()

    def launch(self):
        script = Path(__file__).resolve().parents[2] / "scripts" / "start-codex.ps1"
        if os.name != "nt" or not script.is_file():
            raise VoiceError("Automatic Codex startup requires the Windows checkout.")
        powershell = Path(os.environ.get("SystemRoot", "C:/Windows")) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        args = [str(powershell), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                "-File", str(script), "-Root", str(self.root)]
        job = WindowsJob()
        try:
            directory = self.root / "var"
            directory.mkdir(exist_ok=True)
            with (directory / STARTUP_LOG).open("wb") as output:
                process = job.launch(args, cwd=self.root, stdin=subprocess.DEVNULL, stdout=output, stderr=output)
        except OSError as exc:
            job.close()
            raise VoiceError("Monitor could not launch scripts/start-codex.ps1.") from exc
        return job, process
