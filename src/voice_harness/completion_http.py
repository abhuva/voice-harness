"""Cancellable, direct HTTP for loopback inference and metadata."""

from http.client import HTTPConnection, HTTPSConnection, HTTPException
import json
from socket import SHUT_RDWR
from threading import Event, Thread
from time import monotonic
from urllib.parse import urlsplit

from .contracts import VoiceError


class CompletionHttpError(VoiceError):
    pass


def loopback_url(value):
    try:
        url = urlsplit(value)
        if (url.scheme in ("http", "https") and url.hostname in ("127.0.0.1", "::1", "localhost")
                and url.username is None and not url.fragment):
            _ = url.port
            return url
    except (ValueError, TypeError, AttributeError):
        pass
    raise VoiceError("Use a loopback endpoint on the execution node.")


def packets(method, endpoint, payload, stop, deadline):
    if stop.is_set():
        return
    url = loopback_url(endpoint)
    connection_type = HTTPSConnection if url.scheme == "https" else HTTPConnection
    connection = connection_type(url.hostname, url.port, timeout=max(0.1, min(3, deadline - monotonic())))
    finished = Event()
    watcher = None
    try:
        connection.connect()
        wire = connection.sock
        wire.settimeout(max(0.1, deadline - monotonic()))

        def watch():
            while not finished.wait(0.075):
                if stop.is_set() or monotonic() >= deadline:
                    try:
                        wire.shutdown(SHUT_RDWR)
                    except OSError:
                        pass
                    break

        watcher = Thread(target=watch, name="completion-cancellation", daemon=True)
        watcher.start()
        path = url.path + ("?" + url.query if url.query else "")
        body = json.dumps(payload).encode() if payload is not None else None
        if stop.is_set():
            return
        if monotonic() >= deadline:
            raise CompletionHttpError("Text completion exceeded its deadline.")
        connection.request(method, path, body, {"Content-Type": "application/json", "Accept-Encoding": "identity"})
        with connection.getresponse() as response:
            if response.status != 200:
                raise CompletionHttpError(f"The local completion server returned HTTP {response.status}.")
            while not stop.is_set() and monotonic() < deadline:
                piece = response.read1(8192)
                if not piece:
                    break
                yield piece
        if monotonic() >= deadline and not stop.is_set():
            raise CompletionHttpError("Text completion exceeded its deadline.")
    except (OSError, HTTPException):
        if not stop.is_set():
            if monotonic() >= deadline:
                raise CompletionHttpError("Text completion exceeded its deadline.") from None
            raise CompletionHttpError("The local completion server timed out or disconnected.") from None
    finally:
        finished.set()
        if watcher is not None and watcher.ident is not None:
            watcher.join()
        connection.close()
