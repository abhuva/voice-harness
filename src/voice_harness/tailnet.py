"""Read local Tailscale presence without a desktop window."""

from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import shutil
import subprocess
from threading import Lock


def tailscale_binary():
    binary = shutil.which("tailscale")
    if binary is None and os.name == "nt":
        installed = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Tailscale/tailscale.exe"
        if installed.is_file():
            return str(installed)
    return binary


def read_presence(binary):
    try:
        result = subprocess.run([binary, "status", "--json"], capture_output=True, check=True, timeout=4,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        data = json.loads(result.stdout)
        local, peers = data["Self"], data.get("Peer") or {}
        if (data["BackendState"] != "Running" or not isinstance(local, dict)
                or not isinstance(peers, dict) or any(not isinstance(peer, dict) for peer in peers.values())):
            return None
        return ((True, local), *((False, peer) for peer in peers.values()))
    except (KeyError, TypeError, ValueError, AttributeError, OSError, subprocess.SubprocessError):
        return None


class TailnetPresence:
    def __init__(self):
        self.binary = tailscale_binary()
        self._lock = Lock()
        self._reader = None
        self._pending = None
        self._closed = False
        self._available = False
        self._nodes = ()

    def refresh(self):
        with self._lock:
            self._collect()
            if not self._closed and self.binary and self._pending is None:
                if self._reader is None:
                    self._reader = ThreadPoolExecutor(max_workers=1, thread_name_prefix="tailnet-presence")
                self._pending = self._reader.submit(read_presence, self.binary)

    def _collect(self):
        if self._pending is not None and self._pending.done():
            nodes = self._pending.result()
            self._pending = None
            self._available = nodes is not None
            if self._available:
                self._nodes = nodes

    def snapshot(self):
        with self._lock:
            self._collect()
            return self._available, self._nodes

    def close(self):
        with self._lock:
            self._closed = True
            if self._reader is not None:
                self._reader.shutdown(wait=False, cancel_futures=True)
                self._reader = None
            self._pending = None
