"""Packaged panel descriptions and explicitly saved Monitor shortcuts."""

from contextlib import contextmanager
import json
from pathlib import Path
import re
from threading import Lock
from uuid import uuid4

from PyQt6.QtCore import QLockFile

from .contracts import VoiceError
from .workspace_images import image_id


CATALOG = Path(__file__).with_name("workspace_web") / "panel_catalog"
ID = re.compile(r"[A-Za-z][A-Za-z0-9-]{0,47}")
MAX_GROUPS = 32
MAX_SHORTCUTS = 128
MAX_DOCK_PINS = 16
NAVIGATION_LIMIT = 128 * 1024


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


def shortcuts_from(entries, ids, legacy):
    if not isinstance(entries, list) or len(entries) + len(ids) > MAX_SHORTCUTS:
        raise ValueError
    result = []
    for entry in entries:
        if legacy:
            entry = {"id": entry, "panel": entry}
        if not isinstance(entry, dict) or entry.keys() not in ({"id", "panel"}, {"id", "panel", "label"}):
            raise ValueError
        shortcut_id, panel = entry["id"], entry["panel"]
        if not valid_id(shortcut_id) or not valid_id(panel):
            raise ValueError
        if shortcut_id in ids:
            raise VoiceError("Each sidebar shortcut must have a unique ID.")
        shortcut = {"id": shortcut_id, "panel": panel}
        if "label" in entry:
            label = entry["label"]
            if not isinstance(label, str):
                raise ValueError
            label = label.strip()
            if not 1 <= len(label) <= 80 or not label.isprintable():
                raise VoiceError("Enter a shortcut label of up to 80 characters.")
            shortcut["label"] = label
        ids.add(shortcut_id)
        result.append(shortcut)
    return result


def groups_from(groups, *, legacy=False):
    if not isinstance(groups, list) or len(groups) > MAX_GROUPS:
        raise ValueError
    result, group_ids, names, shortcut_ids = [], set(), set(), set()
    entries_key = "panels" if legacy else "shortcuts"
    for group in groups:
        if not isinstance(group, dict) or group.keys() != {"id", "name", entries_key}:
            raise ValueError
        group_id, name = group["id"], group["name"]
        if not valid_id(group_id) or group_id in group_ids or not isinstance(name, str):
            raise ValueError
        name = name.strip()
        if not 1 <= len(name) <= 40 or not name.isprintable():
            raise VoiceError("Enter a group name of up to 40 characters.")
        if name.casefold() in names:
            raise VoiceError("Use a different name for each sidebar group.")
        shortcuts = shortcuts_from(group[entries_key], shortcut_ids, legacy)
        group_ids.add(group_id)
        names.add(name.casefold())
        result.append({"id": group_id, "name": name, "shortcuts": shortcuts})
    return result


def dock_from(pins):
    if not isinstance(pins, list) or len(pins) > MAX_DOCK_PINS:
        raise ValueError
    panels = set()
    for pin in pins:
        if (not isinstance(pin, dict) or pin.keys() not in ({"panel"}, {"panel", "icon"})
                or not valid_id(pin["panel"])
                or ("icon" in pin and not image_id(pin["icon"], "icon"))):
            raise ValueError
        if pin["panel"] in panels:
            raise VoiceError("Each module can be pinned to the Dock once.")
        panels.add(pin["panel"])
    return pins


class NavigationChanged(VoiceError):
    pass


class WorkspaceNavigation:
    def __init__(self, path, extra_panels=lambda: []):
        self.path = path
        self.extra_panels = extra_panels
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
        return [*self._catalog, *self.extra_panels()]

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
                data = source.read(NAVIGATION_LIMIT + 1)
            if len(data) > NAVIGATION_LIMIT:
                raise ValueError
            saved = json.loads(data)
            if not isinstance(saved, dict) or type(schema := saved.get("schema")) is not int or schema not in (1, 2, 3):
                raise ValueError
            keys = {"schema", "revision", "groups"} | ({"dock"} if schema == 3 else set())
            if saved.keys() != keys or type(saved["revision"]) is not int or saved["revision"] < 1:
                raise ValueError
            result = {"revision": saved["revision"], "groups": groups_from(saved["groups"], legacy=schema == 1)}
            for group in result["groups"]:
                group["shortcuts"] = [entry for entry in group["shortcuts"] if entry["panel"] != "desktopTile"]
            if schema == 3:
                result["dock"] = [pin for pin in dock_from(saved["dock"]) if pin["panel"] != "desktopTile"]
            return result
        except FileNotFoundError:
            if self._default is None:
                self._default = groups_from(catalog_json("default"), legacy=True)
            return {"revision": 0, "groups": self._default}
        except (ValueError, RecursionError, VoiceError):
            raise VoiceError("Could not read the saved sidebar navigation.") from None

    def read(self):
        # Writers replace the complete document atomically.
        return self._read()

    def read_dock(self):
        return {"dock": self._read().get("dock", [])}

    def save(self, request):
        if (not isinstance(request, dict) or request.keys() not in ({"revision", "groups"}, {"revision", "groups", "dock"})
                or type(request["revision"]) is not int or request["revision"] < 0):
            raise ValueError
        groups = groups_from(request["groups"])
        requested_dock = dock_from(request["dock"]) if "dock" in request else None
        available = {panel["id"] for panel in self.catalog() if not (panel.get("fixed") or panel.get("openFrom"))}
        with self._locked():
            current = self._read()
            previous_dock = current.get("dock", [])
            dock = previous_dock if requested_dock is None else requested_dock
            if groups == current["groups"] and dock == previous_dock:
                return current
            if request["revision"] != current["revision"]:
                raise NavigationChanged("Navigation changed in another Monitor window.")
            previous = {(entry["id"], entry["panel"]) for group in current["groups"] for entry in group["shortcuts"]}
            if any(entry["panel"] not in available and (entry["id"], entry["panel"]) not in previous
                   for group in groups for entry in group["shortcuts"]):
                raise VoiceError("Choose shortcuts from the Modules catalog.")
            saved = {"revision": current["revision"] + 1, "groups": groups}
            existing_pins = {pin["panel"] for pin in previous_dock}
            if any(pin["panel"] not in available and pin["panel"] not in existing_pins for pin in dock):
                raise VoiceError("Choose Dock pins from the Modules catalog.")
            if dock or "dock" in current:
                saved["dock"] = dock
            temporary = self.path.with_name(f".monitor-navigation-{uuid4().hex}.tmp")
            try:
                temporary.write_text(json.dumps({"schema": 3 if "dock" in saved else 2, **saved},
                                                ensure_ascii=False), encoding="utf-8")
                temporary.replace(self.path)
            finally:
                temporary.unlink(missing_ok=True)
            return saved
