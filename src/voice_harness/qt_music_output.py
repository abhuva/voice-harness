"""Play local music through Qt Multimedia with a Qt Core event loop."""

from PyQt6.QtCore import QLoggingCategory, QObject, Qt, QUrl
from PyQt6.QtMultimedia import QAudioOutput, QMediaDevices, QMediaPlayer

from .contracts import VoiceError


class QtMusicOutput(QObject):
    def __init__(self):
        super().__init__()
        # Keep track paths and embedded tags out of diagnostics.
        QLoggingCategory.setFilterRules("qt.multimedia.ffmpeg.*=false")
        self.player = None

    def start(self, path, complete):
        device = QMediaDevices.defaultAudioOutput()
        if device.isNull():
            raise VoiceError("Connect an audio output to play music.")
        player = self.player = QMediaPlayer(self)
        player.setAudioOutput(QAudioOutput(device, player))

        def ended(status):
            if status == QMediaPlayer.MediaStatus.EndOfMedia:
                complete()

        def error(*_):
            complete(f"Could not play {path.name}. Check that the MP3 is available and readable.")

        # Commands can cause synchronous media signals. Deliver callbacks after
        # the command returns.
        player.mediaStatusChanged.connect(ended, Qt.ConnectionType.QueuedConnection)
        player.errorOccurred.connect(error, Qt.ConnectionType.QueuedConnection)
        player.setSource(QUrl.fromLocalFile(str(path)))
        player.play()

    def state(self):
        if self.player.mediaStatus() == QMediaPlayer.MediaStatus.LoadingMedia:
            return "loading"
        match self.player.playbackState():
            case QMediaPlayer.PlaybackState.PlayingState:
                return "playing"
            case QMediaPlayer.PlaybackState.PausedState:
                return "paused"
        return "loading"

    def play(self):
        self.player.play()

    def pause(self):
        self.player.pause()

    def stop(self):
        if self.player is not None:
            player, self.player = self.player, None
            player.stop()
            player.setSource(QUrl())
            player.deleteLater()
