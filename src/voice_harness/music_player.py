"""Own a saved MP3 playlist and advance it through a replaceable audio output."""

from pathlib import Path
import sqlite3

from .contracts import VoiceError


class MusicPlayer:
    """Run commands and output callbacks on the same thread."""

    def __init__(self, path, output):
        self.path = path
        self.output = output
        self._db = None
        self._playback = None
        self.current = None
        self.error = None

    def _database(self):
        if self._db is None:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            db = sqlite3.connect(self.path, timeout=1)
            try:
                db.execute("CREATE TABLE IF NOT EXISTS tracks ("
                           "id INTEGER PRIMARY KEY AUTOINCREMENT, path TEXT NOT NULL UNIQUE)")
            except sqlite3.Error:
                db.close()
                raise
            self._db = db
        return self._db

    def _playlist(self):
        return self._database().execute("SELECT id, path FROM tracks ORDER BY id").fetchall()

    def snapshot(self):
        return {
            "tracks": [{"id": track, "name": Path(path).name} for track, path in self._playlist()],
            "current": self.current,
            "state": self.output.state() if self.current is not None else "stopped",
            "error": self.error,
        }

    def add(self, paths):
        """Append files explicitly selected by the operator, in selection order."""
        files = [Path(path) for path in paths]
        if any(not path.is_absolute() or path.suffix.lower() != ".mp3" for path in files):
            raise VoiceError("Choose only local MP3 files.")
        db = self._database()
        with db:
            db.executemany("INSERT INTO tracks (path) VALUES (?) ON CONFLICT(path) DO NOTHING",
                           ((str(path),) for path in files))
        return self.snapshot()

    def change(self, request):
        if not isinstance(request, dict):
            raise ValueError
        action, track = request.get("action"), request.get("id")
        if request.keys() == {"action"} and action == "stop":
            self._stop()
        elif request.keys() == {"action"} and action == "pause":
            if self.current is not None and self.output.state() == "playing":
                self.output.pause()
        elif action == "play" and request.keys() == {"action"}:
            if self.current is not None:
                self.output.play()
            elif playlist := self._playlist():
                self._start(*playlist[0])
        elif (request.keys() == {"action", "id"} and action in ("play", "remove")
              and type(track) is int):
            path = next((path for ident, path in self._playlist() if ident == track), None)
            if path is None:
                raise VoiceError("That track is no longer in the playlist.")
            if action == "remove":
                with self._database() as db:
                    db.execute("DELETE FROM tracks WHERE id = ?", (track,))
                if self.current == track:
                    self._stop()
            elif self.current == track:
                self.output.play()
            else:
                self._start(track, path)
        else:
            raise ValueError
        return self.snapshot()

    def _start(self, track, path):
        self._stop()
        self.current = track
        playback = self._playback = object()
        try:
            self.output.start(Path(path), lambda error=None: self._completed(playback, error))
        except VoiceError as exc:
            self._failed(str(exc))

    def _stop(self):
        self._playback = None
        self.current = self.error = None
        self.output.stop()

    def _failed(self, message):
        self._stop()
        self.error = message

    def _completed(self, playback, error):
        if playback is not self._playback:
            return
        if error:
            self._failed(error)
            return
        try:
            next_track = next(((track, path) for track, path in self._playlist() if track > self.current), None)
        except sqlite3.Error:
            self._failed("Could not read the next track from the playlist.")
            return
        if next_track is None:
            self._stop()
        else:
            self._start(*next_track)

    def close(self):
        self._stop()
        if self._db is not None:
            self._db.close()
            self._db = None
