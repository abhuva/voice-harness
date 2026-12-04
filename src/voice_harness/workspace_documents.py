"""Read and update explicitly opened local text files."""

from codecs import BOM_UTF8
from dataclasses import dataclass
from hashlib import sha256
import os
from pathlib import Path
import re
from secrets import token_urlsafe
from stat import S_IMODE, S_IWRITE
from tempfile import NamedTemporaryFile
from threading import Lock
from urllib.parse import unquote, urlsplit

from PyQt6.QtCore import QLockFile

from .contracts import VoiceError
from .workspace_explorer import document_kind, local_file, path_parts


TEXT_LIMIT = 1024 * 1024
EDITOR_REQUEST_LIMIT = 6 * TEXT_LIMIT + 1024
LINE_ENDING = re.compile(r"\r\n|\r|\n")


class DocumentChanged(VoiceError):
    def __init__(self):
        super().__init__("The file changed on disk. Your edits are still in the editor.")


@dataclass(frozen=True)
class DocumentVersion:
    text: str
    revision: str
    encoding: str
    newline: str

    @classmethod
    def read(cls, path):
        try:
            with path.open("rb") as file:
                data = file.read(TEXT_LIMIT + 1)
        except OSError:
            raise VoiceError("Could not read the file.") from None
        if len(data) > TEXT_LIMIT:
            raise VoiceError("The editor supports files up to 1 MiB.")
        encoding = "utf-8-sig" if data.startswith(BOM_UTF8) else "utf-8"
        try:
            text = data.decode(encoding)
            if "\x00" in text:
                raise ValueError
        except ValueError:
            raise VoiceError("The editor supports UTF-8 text files.") from None
        newline = LINE_ENDING.search(text)
        return cls(LINE_ENDING.sub("\n", text), sha256(data).hexdigest(),
                   encoding, newline[0] if newline else "\n")

    def encode(self, text):
        try:
            data = text.replace("\n", self.newline).encode(self.encoding)
        except UnicodeError:
            raise VoiceError("The edits contain invalid Unicode.") from None
        if len(data) > TEXT_LIMIT:
            raise VoiceError("The editor supports files up to 1 MiB.")
        return data


class WorkspaceDocuments:
    def __init__(self, explorer, *, readonly=None):
        self.explorer = explorer
        self.readonly = readonly
        self.lock = Lock()
        self.opened = {}
        self.handles = {}

    def _handle(self, root, path):
        relative = path.relative_to(root)
        key = root, relative
        if key not in self.handles:
            handle = token_urlsafe(24)
            self.handles[key] = handle
            self.opened[handle] = root, relative.parts
        return self.handles[key]

    def entry_for(self, handle):
        if not isinstance(handle, str) or handle not in self.opened:
            raise VoiceError("Open the file from File Explorer first.")
        return self.opened[handle]

    def _open(self, root, path, kind):
        version = DocumentVersion.read(path)
        result = {"document": self._handle(root, path), "name": path.name, "kind": kind,
                  "text": version.text, "revision": version.revision}
        if self.readonly is not None and path.is_relative_to(self.readonly):
            result["readOnly"] = True
        return result

    def open_managed(self, root, parts):
        with self.lock:
            return self._open(root, local_file(root, parts), "markdown")

    def _follow(self, entry, destination):
        if (not isinstance(destination, str) or not 1 <= len(destination) <= 8192
                or any(ord(char) < 32 or char == "\\" for char in destination)):
            raise VoiceError("This link has an invalid destination.")
        try:
            link = urlsplit(destination.strip())
            if link.scheme in ("http", "https"):
                if not link.hostname or link.username is not None or link.port == 0:
                    raise ValueError
                return {"route": "web", "url": link.geturl()}
            path = unquote(link.path, errors="strict")
            fragment = unquote(link.fragment, errors="strict")
        except ValueError:
            raise VoiceError("This link has an invalid destination.") from None
        if link.scheme or link.netloc:
            raise VoiceError("This link uses an unsupported address.")
        if link.query or path.startswith("/") or "\\" in path:
            raise VoiceError("Use a relative link within the note’s explorer root.")
        if not path and fragment:
            return {"route": "anchor", "fragment": fragment}
        if not path:
            raise VoiceError("This link has no destination.")

        root, source = entry
        parts = list(source[:-1])
        for part in path.split("/"):
            if part == "..":
                if not parts:
                    raise VoiceError("This link leaves the note’s explorer root.")
                parts.pop()
            elif part not in ("", "."):
                parts.append(part)
        target = local_file(root, path_parts(parts))
        kind = document_kind(target.name)
        if kind:
            return {"route": "editor", "fragment": fragment, **self._open(root, target, kind)}
        return {"route": "document", "document": self._handle(root, target),
                "name": target.name, "extension": target.suffix.lower(), "fragment": fragment}

    def open_codex_link(self, root, destination, wiki):
        if (not isinstance(destination, str) or not 1 <= len(destination) <= 8192
                or any(ord(char) < 32 for char in destination) or type(wiki) is not bool):
            raise VoiceError("This link has an invalid destination.")
        address, _, anchor = destination.partition("#")
        try:
            path = unquote(address, errors="strict").replace("\\", "/")
            fragment = unquote(anchor, errors="strict")
            if not path or path.startswith("//"):
                raise ValueError
            if os.name == "nt" and re.match(r"^/[a-zA-Z]:/", path):
                path = path[1:]
            candidate = Path(path)
            if wiki and (not candidate.suffix or document_kind(candidate.name) is None):
                candidate = candidate.with_name(f"{candidate.name}.md")
            root = Path(root)
            relative = candidate.relative_to(root) if candidate.is_absolute() else candidate
            if candidate.anchor and not candidate.is_absolute():
                raise ValueError
            parts = path_parts(list(relative.parts))
        except (ValueError, VoiceError):
            raise VoiceError("Use a file link within this Codex session’s project.") from None
        kind = document_kind(relative.name)
        if kind is None:
            raise VoiceError("Choose a supported Markdown or text file in this Codex project.")
        with self.lock:
            target = local_file(root, parts)
            return {**self._open(root, target, kind), "fragment": fragment}

    def change(self, request):
        if not isinstance(request, dict):
            raise ValueError
        action = request.get("action")
        with self.lock:
            if action == "open":
                root, parts = self.explorer.file_entry(request.get("entry"))
                path = local_file(root, parts)
                kind = document_kind(path.name)
                if kind is None:
                    raise VoiceError("Choose a Markdown or plain-text file.")
                return self._open(root, path, kind)
            entry = self.entry_for(request.get("document"))
            if document_kind(entry[1][-1]) is None:
                raise VoiceError("Choose a Markdown or plain-text file.")
            if action == "follow":
                return self._follow(entry, request.get("destination"))
            if action == "read":
                version = DocumentVersion.read(local_file(*entry))
                return {"text": version.text, "revision": version.revision}
            if action == "save":
                return self._save(entry, request.get("revision"), request.get("text"))
            raise ValueError

    def _save(self, entry, revision, text):
        if not isinstance(revision, str) or not isinstance(text, str) or "\x00" in text or "\r" in text:
            raise ValueError
        path = local_file(*entry)
        if self.readonly is not None and path.is_relative_to(self.readonly):
            raise VoiceError("Edit the brief or add a progress note in Tasks.")
        # A sibling lock is shared across Monitor instances and installations.
        key = sha256(os.path.normcase(path.name).encode("utf-8")).hexdigest()
        lock = QLockFile(str(path.with_name(f".monitor-edit-{key}.lock")))
        lock.setStaleLockTime(0)
        if not lock.tryLock(500):
            raise VoiceError("Another Monitor window is saving this file. Retry shortly.")
        try:
            return self._replace(entry, path, revision, text)
        finally:
            lock.unlock()

    @staticmethod
    def _replace(entry, path, revision, text):
        current = DocumentVersion.read(path)
        if current.text == text:
            return {"revision": current.revision}
        if current.revision != revision:
            raise DocumentChanged
        data = current.encode(text)
        temporary = None
        try:
            mode = path.stat().st_mode
            if not mode & S_IWRITE:
                raise VoiceError("The file is read-only. Your edits are still in the editor.")
            with NamedTemporaryFile(dir=path.parent, prefix=".monitor-edit-", suffix=".tmp", delete=False) as file:
                temporary = Path(file.name)
                file.write(data)
                file.flush()
                os.fsync(file.fileno())
            temporary.chmod(S_IMODE(mode))
            if DocumentVersion.read(local_file(*entry)).revision != revision:
                raise DocumentChanged
            temporary.replace(path)
        except OSError:
            raise VoiceError("Could not save the file. Your edits are still in the editor.") from None
        finally:
            if temporary is not None:
                try:
                    temporary.unlink(missing_ok=True)
                except OSError:
                    pass
        return {"revision": sha256(data).hexdigest()}
