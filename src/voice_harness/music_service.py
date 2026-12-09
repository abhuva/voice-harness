"""Own the headless music player and its same-user command socket."""

import argparse
from pathlib import Path
import sys
from time import monotonic

from PyQt6.QtCore import QCoreApplication, QLockFile, QTimer

from .contracts import VoiceError
from .monitor_ipc import MonitorServer, socket_name
from .music_player import MusicPlayer


class MusicService:
    def __init__(self, player, quit_service):
        self.player = player
        self.quit_service = quit_service
        self.last_request = monotonic()

    def dispatch(self, command, argument):
        self.last_request = monotonic()
        if command == "snapshot":
            return self.player.snapshot()
        if command == "change":
            return self.player.change(argument)
        if command == "add" and isinstance(argument, list) and all(isinstance(path, str) for path in argument):
            return self.player.add(argument)
        if command == "shutdown":
            QTimer.singleShot(0, self.quit_service)
            return {}
        raise VoiceError("Unsupported music player command.")

    def refresh(self):
        now = monotonic()
        if self.player.current is not None:
            self.last_request = now
        elif now - self.last_request >= 60:
            self.quit_service()

    def close(self):
        self.player.close()


def run(root, output_factory):
    app = QCoreApplication(["voice-harness-music"])
    state = root / "var"
    state.mkdir(parents=True, exist_ok=True)
    owner = QLockFile(str(state / "music-player.lock"))
    owner.setStaleLockTime(0)
    if not owner.tryLock(0):
        return 0
    service = MusicService(MusicPlayer(state / "music-playlist.sqlite3", output_factory()), app.quit)
    server = MonitorServer(root, service, name=socket_name(root, "music"))
    try:
        return app.exec()
    finally:
        server.close()
        owner.unlock()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    args = parser.parse_args()
    from .qt_music_output import QtMusicOutput

    return run(args.root.resolve(), QtMusicOutput)


if __name__ == "__main__":
    sys.exit(main())
