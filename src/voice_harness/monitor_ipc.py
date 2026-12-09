"""Versioned Monitor requests over a same-user local socket."""

from hashlib import sha256
import json
import logging
import os
from sqlite3 import Error as DatabaseError
from time import monotonic

from PyQt6.QtCore import QObject, QTimer, pyqtSignal, pyqtSlot
from PyQt6.QtNetwork import QAbstractSocket, QLocalServer, QLocalSocket

from .contracts import VoiceError


VERSION = 1
MAX_REQUEST = 12 * 1024 * 1024
MAX_REPLY = 8 * 1024 * 1024
VOICE_COMMANDS = frozenset({
    "save_sst", "save_tts", "preview_voice", "import_recordings", "clone_voice", "stop_voice",
    "read_worker_sst", "save_worker_sst", "read_worker_tts", "save_worker_tts",
})
OPERATOR_COMMANDS = frozenset({
    "operator_catalog",
    "session_page", "session_select", "session_configure", "session_send", "session_play", "session_call",
    "session_stop", "session_refresh_history", "acknowledge_delivery", "save_model_profile", "save_prompt_profile",
    "tune_playback", "save_playback", "completion_settings", "completion_start", "completion_stop", "completion_clear",
    "decision_save", "decision_worker_read", "decision_worker_save", "hermes_send", "hermes_cancel",
    "hermes_check", "hermes_ack", "hermes_save", "hermes_test", "hermes_page",
})


def socket_name(root, service="monitor"):
    digest = sha256(os.path.normcase(str(root.resolve())).encode()).hexdigest()[:24]
    return f"voice-harness-{service}-{digest}"


def encode(body):
    return json.dumps({"version": VERSION, **body}, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode() + b"\n"


def decode(data):
    body = json.loads(bytes(data))
    if not isinstance(body, dict) or body.get("version") != VERSION:
        raise ValueError("Incompatible Monitor protocol.")
    return body


class LocalServiceUnavailable(ConnectionError):
    """The socket was unavailable before a command could be submitted."""


def local_exchange(name, command, argument=None, *, connect_timeout=500):
    peer = QLocalSocket()
    peer.setReadBufferSize(MAX_REPLY + 1)
    peer.connectToServer(name)
    try:
        if not peer.waitForConnected(connect_timeout):
            raise LocalServiceUnavailable
        frame = encode({"command": command, "argument": argument})
        if len(frame) > MAX_REQUEST:
            raise ValueError
        if peer.write(frame) != len(frame):
            raise ConnectionError
        peer.flush()
        deadline = monotonic() + 2.5
        data = bytearray()
        while True:
            data.extend(bytes(peer.readAll()))
            if len(data) > MAX_REPLY:
                raise ValueError
            if data.endswith(b"\n"):
                message = decode(data)
                if "error" in message:
                    raise VoiceError(message["error"])
                return message["snapshot"]
            remaining = int((deadline - monotonic()) * 1000)
            if remaining <= 0 or not peer.waitForReadyRead(remaining) and not peer.bytesAvailable():
                raise ConnectionError
    finally:
        peer.abort()


def _remove_stale_socket(name):
    probe = QLocalSocket()
    probe.connectToServer(name)
    if probe.waitForConnected(250):
        probe.abort()
        return False
    return (probe.error() == QLocalSocket.LocalSocketError.ConnectionRefusedError
            and QLocalServer.removeServer(name))


class MonitorServer(QLocalServer):
    def __init__(self, root, service, *, name=None):
        super().__init__()
        self.service = service
        self.connections = set()
        self.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
        self.newConnection.connect(self.accept)
        name = name or socket_name(root)
        if not self.listen(name) and not (
            os.name == "posix" and self.serverError() == QAbstractSocket.SocketError.AddressInUseError
            and _remove_stale_socket(name) and self.listen(name)
        ):
            raise VoiceError("Could not open the local Monitor connection.")
        self.timer = QTimer(self, interval=1000)
        self.timer.timeout.connect(self.refresh)
        self.refresh()
        self.timer.start()

    def refresh(self):
        try:
            self.service.refresh()
        except Exception:
            logging.getLogger(__name__).exception("Could not refresh the local Monitor snapshot.")
            self.service.snapshot = None

    def accept(self):
        while self.hasPendingConnections():
            peer = self.nextPendingConnection()
            peer.disconnected.connect(peer.deleteLater)
            if len(self.connections) >= 16:
                peer.abort()
                continue
            self.connections.add(peer)
            peer.destroyed.connect(lambda _, socket=peer, connections=self.connections: connections.discard(socket))
            peer.setReadBufferSize(MAX_REQUEST + 1)
            deadline = QTimer(peer, interval=3000, singleShot=True)
            deadline.timeout.connect(peer.abort)
            deadline.start()
            peer.readyRead.connect(lambda socket=peer: self.read_request(socket))
            self.read_request(peer)

    def read_request(self, peer):
        if peer.property("handled"):
            return
        if peer.bytesAvailable() > MAX_REQUEST:
            peer.abort()
            return
        if not peer.canReadLine():
            return
        peer.setProperty("handled", True)
        try:
            body = decode(peer.readLine())
            result = self.service.dispatch(body["command"], body.get("argument"))
            reply = encode({"snapshot": result})
        except VoiceError as exc:
            reply = encode({"error": str(exc)})
        except (ValueError, KeyError, TypeError, RecursionError):
            reply = encode({"error": "Invalid Monitor request."})
        except (OSError, DatabaseError):
            reply = encode({"error": "Could not save the requested settings."})
        if len(reply) > MAX_REPLY:
            reply = encode({"error": "The Monitor snapshot exceeds its size limit."})
        peer.write(reply)
        peer.flush()
        peer.disconnectFromServer()

    def close(self):
        self.timer.stop()
        super().close()
        for peer in tuple(self.connections):
            peer.abort()
        self.service.close()


class MonitorClient(QObject):
    received = pyqtSignal(object)
    failed = pyqtSignal(str, str)
    settled = pyqtSignal()

    def __init__(self, root, parent=None):
        super().__init__(parent)
        self.name = socket_name(root)
        self.peer = None
        self.command = None
        self.deadline = QTimer(self, interval=2500, singleShot=True)
        self.deadline.timeout.connect(lambda: self.fail("Monitor connection timed out."))

    def request(self, command, argument=None):
        if self.peer is not None:
            return False
        peer = self.peer = QLocalSocket(self)
        self.command = command
        frame = encode({"command": command, "argument": argument})
        peer.setReadBufferSize(MAX_REPLY + 1)
        peer.connected.connect(lambda: peer.write(frame))
        peer.readyRead.connect(self.read_reply)
        peer.disconnected.connect(self.disconnected)
        peer.errorOccurred.connect(self.disconnected)
        self.deadline.start()
        peer.connectToServer(self.name)
        return True

    def read_reply(self):
        if self.peer is None:
            return
        if self.peer.bytesAvailable() > MAX_REPLY:
            self.fail("The Monitor snapshot exceeds its size limit.")
            return
        if not self.peer.canReadLine():
            return
        try:
            body = decode(self.peer.readLine())
            if "error" in body:
                self.fail(body["error"])
            else:
                snapshot = body["snapshot"]
                self.reset()
                self.received.emit(snapshot)
                self.settled.emit()
        except (ValueError, TypeError, KeyError):
            self.fail("Incompatible reply from the harness.")

    @pyqtSlot()
    def disconnected(self):
        peer = self.sender()
        if peer is None or self.peer is not peer:
            return
        self.read_reply()
        if self.peer is peer:
            self.fail("Waiting for the local harness.")

    def fail(self, message):
        command = self.command
        self.reset()
        if command is not None:
            self.failed.emit(command, message)
            self.settled.emit()

    def reset(self):
        self.deadline.stop()
        peer, self.peer = self.peer, None
        self.command = None
        if peer is not None:
            peer.abort()
            peer.deleteLater()
