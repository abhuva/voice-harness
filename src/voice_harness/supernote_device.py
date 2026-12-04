"""Read-only adapter for the Nomad's local Browse & Access server."""

from dataclasses import dataclass
from http.client import HTTPConnection, HTTPException
from ipaddress import IPv4Address, IPv4Network
import json
import re
from select import select
from socket import socket
from time import monotonic
from unicodedata import normalize
from urllib.parse import quote, unquote, unquote_plus, urlsplit

from .contracts import VoiceError


_LAN = tuple(map(IPv4Network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")))
_LISTING = re.compile(r"\bconst\s+json\s*=\s*'")
_LISTING_LIMIT = 4 * 1024 * 1024
NOTE_LIMIT = 64 * 1024 * 1024


class TransferCancelled(Exception):
    pass


def _check_transfer(cancelled, deadline):
    if cancelled.is_set():
        raise TransferCancelled
    if monotonic() >= deadline:
        raise VoiceError("The Supernote transfer timed out. Check Wi-Fi and try again.")


class _TransferSocket(socket):
    """Keep HTTPConnection's parser and make its underlying I/O cancellable."""

    def __init__(self, wire, cancelled, deadline):
        super().__init__(wire.family, wire.type, wire.proto, fileno=wire.detach())
        self.setblocking(False)
        self._cancelled = cancelled
        self._deadline = deadline

    def _wait(self, idle, *, write=False):
        while True:
            _check_transfer(self._cancelled, self._deadline)
            remaining = min(idle, self._deadline) - monotonic()
            if remaining <= 0:
                raise TimeoutError
            readable, writable, _ = select([] if write else [self], [self] if write else [], [],
                                           min(.05, remaining))
            if readable or writable:
                return

    def recv_into(self, buffer, nbytes=0, flags=0):
        idle = monotonic() + 4
        while True:
            self._wait(idle)
            try:
                return super().recv_into(buffer, nbytes, flags)
            except BlockingIOError:
                continue

    def sendall(self, data, flags=0):
        remaining = memoryview(data)
        while remaining:
            self._wait(monotonic() + 4, write=True)
            try:
                sent = self.send(remaining, flags)
            except BlockingIOError:
                continue
            if not sent:
                raise ConnectionError
            remaining = remaining[sent:]


def device_address(value):
    try:
        if not isinstance(value, str) or len(value) > 80:
            raise ValueError
        url = urlsplit(value.strip() if "://" in value else "http://" + value.strip())
        host = IPv4Address(url.netloc.removesuffix(":8089"))
        if url.scheme != "http" or url.path not in ("", "/") or url.query or url.fragment:
            raise ValueError
        if any(host in network for network in _LAN):
            return str(host)
    except ValueError:
        pass
    raise VoiceError("Enter the Supernote’s private Wi-Fi IPv4 address or its Browse & Access URL.")


@dataclass(frozen=True)
class DeviceEntry:
    name: str
    path: tuple[str, ...]
    directory: bool
    trailing_slash: bool = False


def _entry(item, parent):
    if not isinstance(item, dict):
        return None
    name, uri, directory = item.get("name"), item.get("uri"), item.get("isDirectory")
    if (not isinstance(name, str) or not name or not name.isprintable() or len(name) > 255
            or not isinstance(uri, str) or len(uri) > 4096 or type(directory) is not bool
            or any(char in uri for char in "?#\\") or uri.startswith("//")):
        return None
    pieces = uri.removeprefix("/").removesuffix("/").split("/")
    if len(pieces) != len(parent) + 1:
        return None
    path = []
    try:
        for raw, expected in zip(pieces, (*parent, name)):
            if expected in (".", "..") or any(char in expected for char in "/\\\0"):
                return None
            variants = (unquote(raw, errors="strict"), unquote_plus(raw, errors="strict"))
            normalized = normalize("NFC", expected)
            part = next((value for value in variants if normalize("NFC", value) == normalized), None)
            if part is None:
                return None
            path.append(part)
    except UnicodeError:
        return None
    if directory or name.casefold().endswith(".note") and not uri.endswith("/"):
        return DeviceEntry(name, tuple(path), directory, uri.endswith("/"))
    return None


class BrowseAccess:
    def __init__(self, connect=HTTPConnection, *, transfer_timeout=15):
        self._connect = connect
        self._transfer_timeout = transfer_timeout

    def _get(self, address, path, limit, cancelled, trailing_slash=False):
        url = "/" + "/".join(quote(part, safe="") for part in path)
        if path and trailing_slash:
            url += "/"
        deadline = monotonic() + self._transfer_timeout
        connection = self._connect(device_address(address), 8089, timeout=min(4, self._transfer_timeout))
        try:
            _check_transfer(cancelled, deadline)
            connection.connect()
            _check_transfer(cancelled, deadline)
            connection.sock = _TransferSocket(connection.sock, cancelled, deadline)
            connection.request("GET", url, headers={"Accept-Encoding": "identity", "Connection": "close"})
            with connection.getresponse() as response:
                return self._read(response, limit, cancelled, deadline)
        except (OSError, ValueError, HTTPException):
            _check_transfer(cancelled, deadline)
            raise VoiceError("Could not read from Supernote. Check Wi-Fi and enable Browse & Access.") from None
        finally:
            connection.close()

    def _read(self, response, limit, cancelled, deadline):
        _check_transfer(cancelled, deadline)
        if response.status != 200:
            raise VoiceError("Supernote did not provide the requested folder or note. Browse again.")
        length = response.getheader("Content-Length")
        if length is not None and not 0 <= int(length) <= limit:
            raise VoiceError("The Supernote response exceeds the import size limit.")
        data = bytearray()
        while True:
            chunk = response.read1(min(65536, limit + 1 - len(data)))
            _check_transfer(cancelled, deadline)
            if not chunk:
                break
            data.extend(chunk)
            if len(data) > limit:
                raise VoiceError("The Supernote response exceeds the import size limit.")
        if length is not None and len(data) != int(length):
            raise VoiceError("The Supernote transfer ended early. Try again.")
        return bytes(data)

    def list_folder(self, address, path, cancelled, *, trailing_slash=False):
        raw = self._get(address, path, _LISTING_LIMIT, cancelled, trailing_slash)
        try:
            html = raw.decode("utf-8-sig")
            match = _LISTING.search(html)
            if match is None:
                raise ValueError
            data, end = json.JSONDecoder().raw_decode(html, match.end())
            items = data["fileList"]
            if not isinstance(items, list) or not html[end:].lstrip().startswith("'"):
                raise ValueError
        except (ValueError, KeyError, TypeError, RecursionError):
            raise VoiceError("Supernote returned an unreadable Browse & Access listing.") from None
        entries = {}
        for item in items:
            if entry := _entry(item, path):
                entries.setdefault(entry.path, entry)
        return sorted(entries.values(), key=lambda entry: (not entry.directory, entry.name.casefold()))

    def download(self, address, entry, cancelled):
        return self._get(address, entry.path, NOTE_LIMIT, cancelled)
