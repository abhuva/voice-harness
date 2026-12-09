"""Connect Monitor to the independent music service and relay native selections."""

import os
from pathlib import Path
from secrets import token_urlsafe
import subprocess
import sys
from threading import Lock
from time import monotonic, sleep

from .contracts import VoiceError
from .monitor_ipc import LocalServiceUnavailable, local_exchange, socket_name


def launch_music(root):
    python = Path(sys.executable)
    if os.name == "nt" and python.with_name("pythonw.exe").is_file():
        python = python.with_name("pythonw.exe")
    command = [str(python), "-c", "import runpy, sys; sys.path.insert(0, sys.argv.pop(1)); "
               "runpy.run_module('voice_harness.music_service', run_name='__main__')",
               str(Path(__file__).resolve().parents[1]), "--root", str(root)]
    environment = os.environ.copy()
    environment.pop("VOICE_HARNESS_TAILNET_TOKEN", None)
    options = ({"creationflags": subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP}
               if os.name == "nt" else {"start_new_session": True})
    return subprocess.Popen(command, env=environment, stdin=subprocess.DEVNULL,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **options)


class WorkspaceMusic:
    def __init__(self, root, *, launch=launch_music):
        self.root = root
        self.name = socket_name(root, "music")
        self.launch = launch
        self.lock = Lock()
        self.next_launch = 0
        self.process = None
        self.selection = None

    def read(self):
        return self._request("snapshot")

    def select(self, paths):
        token = token_urlsafe(24)
        with self.lock:
            self.selection = (token, paths, monotonic() + 60)
        return token

    def change(self, data):
        if isinstance(data, dict) and data.keys() == {"action", "selection"} and data["action"] == "add":
            with self.lock:
                selection = self.selection
                if selection is None or data["selection"] != selection[0] or monotonic() > selection[2]:
                    raise VoiceError("Choose the MP3 files again to add them.")
                self.selection = None
            return self._request("add", selection[1])
        return self._request("change", data)

    def _request(self, command, argument=None):
        deadline = monotonic() + 1.5
        while True:
            try:
                return local_exchange(self.name, command, argument, connect_timeout=75)
            except LocalServiceUnavailable:
                if monotonic() >= deadline:
                    raise VoiceError("The music service is starting. Try again shortly.") from None
                with self.lock:
                    if monotonic() >= self.next_launch and (not self.process or self.process.poll() is not None):
                        self.next_launch = monotonic() + 3
                        try:
                            self.process = self.launch(self.root)
                        except OSError:
                            raise VoiceError("Could not start the local music service.") from None
                sleep(.05)
            except ConnectionError:
                raise VoiceError("The music service disconnected. Check the playlist state.") from None
