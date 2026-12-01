"""Local Monitor layout snapshots and the autosaved working layout."""

from contextlib import contextmanager
import json
from uuid import uuid4

from PyQt6.QtCore import QLockFile

from .contracts import VoiceError


LAYOUT_LIMIT = 128 * 1024
MAX_WORKSPACES = 24
NAME_LIMIT = 40
REQUEST_LIMIT = LAYOUT_LIMIT + 1024
FILE_LIMIT = (MAX_WORKSPACES + 1) * REQUEST_LIMIT
DEFAULT = "Default"


def encode(value):
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode()


def check_schema(layout):
    if not isinstance(layout, dict) or type(layout.get("schema")) is not int or layout["schema"] != 1:
        raise ValueError


def validate_layout(layout):
    check_schema(layout)
    if len(encode(layout)) > LAYOUT_LIMIT:
        raise VoiceError("This layout is too large to save.")


def workspace_name(value):
    if not isinstance(value, str):
        raise ValueError
    name = value.strip()
    if not 1 <= len(name) <= NAME_LIMIT or not name.isprintable():
        raise VoiceError("Enter a workspace name of up to 40 characters.")
    return name


class WorkspaceLayouts:
    def __init__(self, path):
        self.path = path

    def _read(self):
        legacy = None
        try:
            with self.path.open("rb") as file:
                data = file.read(FILE_LIMIT + 1)
            if len(data) > FILE_LIMIT:
                raise ValueError
            saved = json.loads(data)
            if saved["schema"] == 2:
                layouts = saved["layouts"]
                if (not isinstance(layouts, dict) or DEFAULT not in layouts or len(layouts) > MAX_WORKSPACES
                        or saved["active"] not in layouts
                        or type(saved["revision"]) is not int or saved["revision"] < 0):
                    raise ValueError
                for name, layout in layouts.items():
                    if workspace_name(name) != name or (layout is None and name != DEFAULT):
                        raise ValueError
                    if layout is not None:
                        check_schema(layout)
                if saved["layout"] is not None:
                    check_schema(saved["layout"])
                return saved
            validate_layout(saved)
            legacy = saved
        except FileNotFoundError:
            pass
        except (OSError, ValueError, KeyError, TypeError, RecursionError, VoiceError):
            raise VoiceError("Could not read the saved workspaces.") from None
        return {"schema": 2, "active": DEFAULT, "revision": 0, "layout": legacy, "layouts": {DEFAULT: legacy}}

    @staticmethod
    def _summary(saved):
        return {key: saved[key] for key in ("active", "revision", "layout")} | {"names": list(saved["layouts"])}

    def read(self):
        with self._locked():
            return self._summary(self._read())

    @contextmanager
    def _locked(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        lock = QLockFile(str(self.path.with_suffix(".lock")))
        lock.setStaleLockTime(0)
        if not lock.tryLock(500):
            raise VoiceError("The workspace settings are busy. Try again.")
        try:
            yield
        finally:
            lock.unlock()

    def _write(self, edit, revision):
        with self._locked():
            saved = self._read()
            if (0 if revision is None else revision) != saved["revision"]:
                raise VoiceError("The active workspace changed in another window. Reopen Monitor to load it.")
            edit(saved)
            temporary = self.path.with_name(f".workspace-{uuid4().hex}.tmp")
            try:
                temporary.write_bytes(encode(saved))
                temporary.replace(self.path)
            finally:
                temporary.unlink(missing_ok=True)
            return self._summary(saved)

    def save_draft(self, layout, revision=None):
        if revision is not None and type(revision) is not int:
            raise ValueError
        validate_layout(layout)
        self._write(lambda saved: saved.update(layout=layout), revision)

    def change(self, request):
        if not isinstance(request, dict) or type(request.get("revision")) is not int:
            raise ValueError
        if request.keys() == {"revision", "name", "layout"}:
            name, layout = workspace_name(request["name"]), request["layout"]
            validate_layout(layout)

            def edit(saved):
                layouts = saved["layouts"]
                if any(existing.casefold() == name.casefold() for existing in layouts):
                    raise VoiceError("A workspace already uses that name.")
                if len(layouts) >= MAX_WORKSPACES:
                    raise VoiceError("The workspace list is full.")
                layouts[name] = layout
                saved.update(active=name, layout=layout, revision=saved["revision"] + 1)

        elif request.keys() == {"revision", "select"}:
            name = workspace_name(request["select"])

            def edit(saved):
                if name not in saved["layouts"]:
                    raise VoiceError("That workspace is unavailable.")
                saved.update(active=name, layout=saved["layouts"][name], revision=saved["revision"] + 1)

        else:
            raise ValueError
        return self._write(edit, request["revision"])
