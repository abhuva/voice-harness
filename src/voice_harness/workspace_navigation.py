"""Packaged panel descriptions and explicitly saved Monitor shortcuts."""

from contextlib import contextmanager
import json
from pathlib import Path
import re
from threading import Lock
from uuid import uuid4

from PyQt6.QtCore import QLockFile

from .contracts import VoiceError


CATALOG = Path(__file__).with_name("workspace_web") / "panel_catalog"
ID = re.compile(r"[A-Za-z][A-Za-z0-9-]{0,47}")
MAX_GROUPS = 32
MAX_SHORTCUTS = 128
FILE_LIMIT = 64 * 1024


def valid_id(value):
    return isinstance(value, str) and ID.fullmatch(value) is not None


def catalog_json(name):
    return json.loads((CATALOG / f"{name}.json").read_bytes())


def describe_panel(panel_id):
    panel = catalog_json(panel_id)
    if (not isinstance(panel, dict) or panel.get("id") != panel_id
            or not all(isinstance(panel.get(field), str) and panel[field]
                       for field in ("title", "category", "summary"))
            or not isinstance(panel.get("tags"), list)
            or not all(isinstance(tag, str) and tag for tag in panel["tags"])):
        raise ValueError("Invalid panel description.")
    return panel


def groups_from(groups):
    if not isinstance(groups, list) or len(groups) > MAX_GROUPS:
        raise ValueError
    result, ids, names, shortcuts = [], set(), set(), set()
    for group in groups:
        if not isinstance(group, dict) or group.keys() != {"id", "name", "panels"}:
            raise ValueError
        group_id, name, panels = (group[key] for key in ("id", "name", "panels"))
        if not valid_id(group_id) or group_id in ids or not isinstance(name, str):
            raise ValueError
        name = name.strip()
        if not 1 <= len(name) <= 40 or not name.isprintable():
            raise VoiceError("Enter a group name of up to 40 characters.")
        if name.casefold() in names:
            raise VoiceError("Use a different name for each sidebar group.")
        if (not isinstance(panels, list) or len(panels) > MAX_SHORTCUTS
                or not all(map(valid_id, panels))):
            raise ValueError
        for panel in panels:
            if panel in shortcuts:
                raise VoiceError("Use each panel shortcut only once.")
            shortcuts.add(panel)
        ids.add(group_id)
        names.add(name.casefold())
        result.append({"id": group_id, "name": name, "panels": panels})
    if len(shortcuts) > MAX_SHORTCUTS:
        raise ValueError
    return result


class NavigationChanged(VoiceError):
    pass


class WorkspaceNavigation:
    def __init__(self, path):
        self.path = path
        self._catalog_lock = Lock()
        self._catalog = None
        self._default = None

    def catalog(self):
        with self._catalog_lock:
            if self._catalog is None:
                index = catalog_json("index")
                if (not isinstance(index, list) or not all(map(valid_id, index))
                        or len(set(index)) != len(index)):
                    raise ValueError("Invalid panel catalog index.")
                self._catalog = [describe_panel(panel_id) for panel_id in index]
            return self._catalog

    @contextmanager
    def _locked(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        lock = QLockFile(str(self.path.with_suffix(".lock")))
        lock.setStaleLockTime(0)
        if not lock.tryLock(500):
            raise VoiceError("Sidebar navigation is busy. Try again.")
        try:
            yield
        finally:
            lock.unlock()

    def _read(self):
        try:
            with self.path.open("rb") as source:
                data = source.read(FILE_LIMIT + 1)
            if len(data) > FILE_LIMIT:
                raise ValueError
            saved = json.loads(data)
            if (not isinstance(saved, dict) or saved.keys() != {"schema", "revision", "groups"}
                    or type(saved["schema"]) is not int or saved["schema"] != 1
                    or type(saved["revision"]) is not int or saved["revision"] < 1):
                raise ValueError
            return {"revision": saved["revision"], "groups": groups_from(saved["groups"])}
        except FileNotFoundError:
            if self._default is None:
                self._default = groups_from(catalog_json("default"))
            return {"revision": 0, "groups": self._default}
        except (ValueError, RecursionError, VoiceError):
            raise VoiceError("Could not read the saved sidebar navigation.") from None

    def read(self):
        # Writers replace the complete document atomically.
        return self._read()

    def save(self, request):
        if (not isinstance(request, dict) or request.keys() != {"revision", "groups"}
                or type(request["revision"]) is not int or request["revision"] < 0):
            raise ValueError
        groups = groups_from(request["groups"])
        available = {panel["id"] for panel in self.catalog() if not (panel.get("fixed") or panel.get("openFrom"))}
        with self._locked():
            current = self._read()
            if groups == current["groups"]:
                return current
            if request["revision"] != current["revision"]:
                raise NavigationChanged("Navigation changed in another Monitor window.")
            previous = {panel for group in current["groups"] for panel in group["panels"]}
            if any(panel not in available and panel not in previous for group in groups for panel in group["panels"]):
                raise VoiceError("Choose shortcuts from the Modules catalog.")
            saved = {"revision": current["revision"] + 1, "groups": groups}
            temporary = self.path.with_name(f".monitor-navigation-{uuid4().hex}.tmp")
            try:
                temporary.write_text(json.dumps({"schema": 1, **saved}, ensure_ascii=False), encoding="utf-8")
                temporary.replace(self.path)
            finally:
                temporary.unlink(missing_ok=True)
            return saved
