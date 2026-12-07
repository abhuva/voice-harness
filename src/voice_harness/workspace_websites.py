"""Validate local Web Viewer destinations and store named shortcuts."""

import json
import re
from threading import Lock
from urllib.parse import urlsplit, urlunsplit
from uuid import uuid4

from PyQt6.QtCore import QLockFile

from .contracts import VoiceError


LOCAL_HOSTS = ("127.0.0.1", "localhost")
FRAME_SOURCES = " ".join(f"{scheme}://{host}:*" for scheme in ("http", "https") for host in LOCAL_HOSTS)
_AUTHORITY = re.compile(r"(127\.0\.0\.1|localhost)(?::([0-9]{1,5}))?", re.IGNORECASE | re.ASCII)
_ID = re.compile(r"web-site-[0-9a-f]{32}")
_LIMIT = 128 * 1024
_MAX_SHORTCUTS = 32


class WorkspaceWebsites:
    def __init__(self, path, monitor_port):
        self.path = path
        self.monitor_port = monitor_port
        self._origins = set()
        self._lock = Lock()

    def _destination(self, url, *, entered=False):
        if (not isinstance(url, str) or not url.isprintable() or len(url.encode("utf-8")) > 2048
                or any(char.isspace() for char in url) or "\\" in url):
            raise VoiceError("Enter a local web address without spaces or credentials.")
        try:
            parts = urlsplit(url)
        except ValueError:
            raise VoiceError("Enter a valid local web address.") from None
        authority = _AUTHORITY.fullmatch(parts.netloc)
        if parts.scheme not in ("http", "https") or authority is None:
            raise VoiceError("Enter an HTTP or HTTPS address on localhost or 127.0.0.1.")
        host, explicit_port = authority.groups()
        default_port = 80 if parts.scheme == "http" else 443
        port = int(explicit_port) if explicit_port else default_port
        if not 1 <= port <= 65535:
            raise VoiceError("Enter a local web address with a valid port.")
        if entered and port == self.monitor_port:
            raise VoiceError("Choose a local site outside this Monitor window.")
        host = host.lower()
        netloc = host if port == default_port else f"{host}:{port}"
        normalized = urlunsplit((parts.scheme, netloc, parts.path or "/", parts.query, parts.fragment))
        return normalized, (parts.scheme, host, port)

    def _shortcut(self, entry, *, entered=False):
        if not isinstance(entry, dict) or entry.keys() != {"id", "title", "url"} or not self._valid_id(entry["id"]):
            raise ValueError
        title = entry["title"]
        if not isinstance(title, str) or not 1 <= len(title := title.strip()) <= 80 or not title.isprintable():
            raise VoiceError("Enter a shortcut name of up to 80 characters.")
        url, _ = self._destination(entry["url"], entered=entered)
        return {"id": entry["id"], "title": title, "url": url}

    @staticmethod
    def _valid_id(value):
        return isinstance(value, str) and _ID.fullmatch(value) is not None

    def read(self):
        try:
            with self.path.open("rb") as source:
                body = source.read(_LIMIT + 1)
            if len(body) > _LIMIT:
                raise ValueError
            data = json.loads(body)
            if (not isinstance(data, dict) or data.keys() != {"shortcuts"}
                    or not isinstance(data["shortcuts"], list) or len(data["shortcuts"]) > _MAX_SHORTCUTS):
                raise ValueError
            shortcuts = [self._shortcut(entry) for entry in data["shortcuts"]]
            if len({entry["id"] for entry in shortcuts}) != len(shortcuts):
                raise ValueError
            return {"shortcuts": shortcuts}
        except FileNotFoundError:
            return {"shortcuts": []}
        except (ValueError, RecursionError, VoiceError):
            raise VoiceError("Could not read the saved Web Viewer shortcuts.") from None

    def catalog(self):
        try:
            shortcuts = self.read()["shortcuts"]
        except (OSError, VoiceError):
            return []
        return [{"id": entry["id"], "title": entry["title"], "category": "Web",
                 "summary": "Open a saved local site in Web Viewer.", "tags": ["web", "local site"]}
                for entry in shortcuts]

    def allows_frame(self, scheme, host, port):
        with self._lock:
            return (scheme, host, port) in self._origins

    def change(self, request):
        if not isinstance(request, dict):
            raise ValueError
        action = request.get("action")
        if action == "open" and request.keys() == {"action", "url"}:
            url, origin = self._destination(request["url"], entered=True)
            with self._lock:
                self._origins.add(origin)
            return {"url": url}
        if action == "save" and request.keys() in ({"action", "title", "url"}, {"action", "id", "title", "url"}):
            shortcut = self._shortcut({"id": request.get("id", f"web-site-{uuid4().hex}"),
                                       "title": request["title"], "url": request["url"]}, entered=True)
            return self._write(shortcut["id"], shortcut, update="id" in request)
        if action == "remove" and request.keys() == {"action", "id"} and self._valid_id(request["id"]):
            return self._write(request["id"], None, update=True)
        raise ValueError

    def _write(self, identifier, shortcut, *, update):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        lock = QLockFile(str(self.path.with_suffix(".lock")))
        lock.setStaleLockTime(0)
        if not lock.tryLock(500):
            raise VoiceError("Web Viewer shortcuts are busy. Try again.")
        try:
            shortcuts = self.read()["shortcuts"]
            index = next((index for index, entry in enumerate(shortcuts) if entry["id"] == identifier), None)
            if update and index is None:
                raise VoiceError("This shortcut was removed. Reload the shortcuts.")
            if shortcut is None:
                del shortcuts[index]
            elif index is not None:
                shortcuts[index] = shortcut
            elif len(shortcuts) < _MAX_SHORTCUTS:
                shortcuts.append(shortcut)
            else:
                raise VoiceError(f"Save up to {_MAX_SHORTCUTS} Web Viewer shortcuts.")
            data = {"shortcuts": shortcuts}
            contents = json.dumps(data, ensure_ascii=False).encode("utf-8")
            if len(contents) > _LIMIT:
                raise VoiceError("The saved sites exceed the storage limit. Use a shorter URL or remove a shortcut.")
            temporary = self.path.with_name(f".monitor-websites-{uuid4().hex}.tmp")
            try:
                temporary.write_bytes(contents)
                temporary.replace(self.path)
            finally:
                temporary.unlink(missing_ok=True)
            return {**data, "shortcut": shortcut}
        finally:
            lock.unlock()
