from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep
import unittest
from unittest.mock import Mock

from voice_harness.contracts import VoiceError
from voice_harness.music_player import MusicPlayer


@unittest.skipUnless(sys.platform == "win32", "Verify the detached Windows service")
class DetachedMusicTests(unittest.TestCase):
    def test_service_survives_its_launching_client(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        bootstrap = """
import sys
from pathlib import Path
sys.path.insert(0, "src")
from PyQt6.QtCore import QCoreApplication
from voice_harness.monitor_ipc import local_exchange, socket_name
from voice_harness.workspace_music import WorkspaceMusic
app = QCoreApplication(["music-test-client"])
root, command = Path(sys.argv[1]), sys.argv[2]
if command == "start":
    client = WorkspaceMusic(root)
    assert client.read()["tracks"] == []
    selection = client.select([str(root / "Fixture.mp3")])
    assert client.change({"action": "add", "selection": selection})["tracks"][0]["name"] == "Fixture.mp3"
else:
    snapshot = local_exchange(socket_name(root, "music"), command)
    if command == "snapshot":
        assert snapshot["tracks"][0]["name"] == "Fixture.mp3"
"""

        def client(command):
            return subprocess.run([sys.executable, "-c", bootstrap, str(root), command],
                                  capture_output=True, timeout=8, creationflags=subprocess.CREATE_NO_WINDOW)

        def shutdown():
            owner = root / "var" / "music-player.lock"
            if owner.exists():
                client("shutdown")
                deadline = monotonic() + 3
                while owner.exists() and monotonic() < deadline:
                    sleep(.05)
            self.assertFalse(owner.exists(), "The fixture service did not release its owner lock.")

        self.addCleanup(shutdown)
        for action in ("start", "snapshot"):
            result = client(action)
            self.assertEqual(result.returncode, 0, result.stderr.decode(errors="replace"))


class MusicPlayerTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.database = self.root / "playlist.sqlite3"
        self.output = Mock()
        self.output.state.return_value = "playing"
        self.player = MusicPlayer(self.database, self.output)
        self.addCleanup(self.player.close)
        self.first = self.root / "First.MP3"
        self.second = self.root / "Second.mp3"
        self.tracks = self.player.add([self.first, self.second])["tracks"]

    def test_batch_is_mp3_only_and_saved_without_duplicate_entries_or_autoplay(self):
        with self.assertRaisesRegex(VoiceError, "only local MP3"):
            self.player.add([self.root / "Third.mp3", self.root / "Not a track.wav"])
        self.assertEqual(self.player.add([self.first])["tracks"], self.tracks)
        self.assertEqual([track["name"] for track in self.tracks], [self.first.name, self.second.name])
        self.output.start.assert_not_called()
        self.player.close()
        reopened = MusicPlayer(self.database, self.output)
        self.addCleanup(reopened.close)
        self.assertEqual(reopened.snapshot(),
                         {"tracks": self.tracks, "state": "stopped", "current": None, "error": None})

    def test_play_pause_resume_and_advance_to_end(self):
        self.assertEqual(self.player.change({"action": "play"})["current"], self.tracks[0]["id"])
        path, complete = self.output.start.call_args.args
        self.assertEqual(path, self.first)
        self.player.change({"action": "pause"})
        self.output.pause.assert_called_once()
        self.player.change({"action": "play"})
        self.output.play.assert_called_once()
        complete()
        self.assertEqual(self.player.snapshot()["current"], self.tracks[1]["id"])
        path, complete = self.output.start.call_args.args
        self.assertEqual(path, self.second)
        complete()
        self.assertEqual(self.player.snapshot()["state"], "stopped")

    def test_replacing_and_removing_a_track_invalidates_delayed_callbacks(self):
        first, second = [track["id"] for track in self.tracks]
        self.player.change({"action": "play", "id": first})
        stale = self.output.start.call_args.args[1]
        self.player.change({"action": "play", "id": second})
        complete = self.output.start.call_args.args[1]
        stale("Stale error")
        stale()
        self.assertEqual(self.player.snapshot()["current"], second)
        self.assertIsNone(self.player.snapshot()["error"])
        snapshot = self.player.change({"action": "remove", "id": second})
        self.assertEqual(snapshot["tracks"], self.tracks[:1])
        self.assertEqual(snapshot["state"], "stopped")
        complete("Stale error")
        self.assertIsNone(self.player.snapshot()["error"])

    def test_playback_error_is_reported_and_stop_clears_it(self):
        self.player.change({"action": "play"})
        self.output.start.call_args.args[1]("Could not read the MP3.")
        snapshot = self.player.snapshot()
        self.assertEqual(snapshot["state"], "stopped")
        self.assertEqual(snapshot["tracks"], self.tracks)
        self.assertEqual(snapshot["error"], "Could not read the MP3.")
        self.assertIsNone(self.player.change({"action": "stop"})["error"])
