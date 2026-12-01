"""Qt transport for the local Hermes Runs API."""

import json
import re
from urllib.parse import urlsplit

from PyQt6.QtCore import QByteArray, QObject, QUrl
from PyQt6.QtNetwork import QNetworkAccessManager, QNetworkProxy, QNetworkRequest

from .contracts import VoiceError


DEFAULT_ORIGIN = "http://127.0.0.1:8642"
RUN_ID = re.compile(r"run_[a-zA-Z0-9_-]{1,100}")


def local_origin(value):
    try:
        url = urlsplit(value.strip())
        if (url.scheme == "http" and url.hostname in {"localhost", "127.0.0.1", "::1"}
                and url.port and url.username is None and url.password is None
                and url.path in ("", "/") and not url.query and not url.fragment):
            host = "[::1]" if url.hostname == "::1" else url.hostname
            return f"http://{host}:{url.port}"
    except ValueError:
        pass
    raise VoiceError("Enter a local HTTP origin with a port, such as http://127.0.0.1:8642.")


class HermesApi(QObject):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.network = QNetworkAccessManager(self)
        self.network.setProxy(QNetworkProxy(QNetworkProxy.ProxyType.NoProxy))

    def _request(self, origin, key, path, timeout):
        request = QNetworkRequest(QUrl(local_origin(origin) + path))
        request.setAttribute(QNetworkRequest.Attribute.RedirectPolicyAttribute,
                             QNetworkRequest.RedirectPolicy.ManualRedirectPolicy)
        request.setRawHeader(b"Authorization", b"Bearer " + key.encode("ascii"))
        request.setTransferTimeout(timeout)
        return request

    def json(self, origin, key, path, finished, *, body=None, claim=None):
        request = self._request(origin, key, path, 8000)
        if body is None:
            reply = self.network.get(request)
        else:
            request.setHeader(QNetworkRequest.KnownHeaders.ContentTypeHeader, "application/json")
            if claim:
                request.setRawHeader(b"Idempotency-Key", claim.encode("ascii"))
            reply = self.network.post(request, QByteArray(json.dumps(body).encode("utf-8")))

        def done():
            status = reply.attribute(QNetworkRequest.Attribute.HttpStatusCodeAttribute) or 0
            try:
                data = json.loads(bytes(reply.readAll()))
            except (ValueError, UnicodeError):
                data = None
            reply.deleteLater()
            finished(status, data if isinstance(data, dict) else {})

        reply.finished.connect(done)

    def events(self, origin, key, run, received, closed):
        request = self._request(origin, key, f"/v1/runs/{run}/events", 30000)
        request.setRawHeader(b"Accept", b"text/event-stream")
        reply = self.network.get(request)
        pending = bytearray()

        def read():
            if reply.attribute(QNetworkRequest.Attribute.HttpStatusCodeAttribute) != 200:
                return
            pending.extend(bytes(reply.readAll()).replace(b"\r", b""))
            while (end := pending.find(b"\n\n")) >= 0:
                frame = bytes(pending[:end])
                del pending[:end + 2]
                lines = frame.splitlines()
                event = next((line[6:].strip() for line in lines if line.startswith(b"event:")), b"")
                payload = b"\n".join(line[5:].lstrip(b" ") for line in lines if line.startswith(b"data:"))
                try:
                    data = json.loads(payload)
                except (ValueError, UnicodeError):
                    continue
                if isinstance(data, dict):
                    received(event, data)
            if len(pending) > 1024 * 1024:
                reply.abort()

        def done():
            reply.deleteLater()
            closed(reply)

        reply.readyRead.connect(read)
        reply.finished.connect(done)
        return reply
