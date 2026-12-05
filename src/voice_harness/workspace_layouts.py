"""Monitor working layout, named snapshots, and spatial map."""

from contextlib import contextmanager
import json
from uuid import uuid4

from PyQt6.QtCore import QLockFile

from .contracts import VoiceError
from .workspace_images import image_id


LAYOUT_LIMIT = 128 * 1024
MAX_WORKSPACES = 24
NAME_LIMIT = 40
REQUEST_LIMIT = LAYOUT_LIMIT + 1024
FILE_LIMIT = (2 * MAX_WORKSPACES + 1) * REQUEST_LIMIT
DEFAULT = "Default"


def encode(value):
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode()


def check_schema(layout):
    if not isinstance(layout, dict) or type(layout.get("schema")) is not int or layout["schema"] != 1:
        raise ValueError
    if "monitorWallpaper" in layout and not image_id(layout["monitorWallpaper"], "wallpaper"):
        raise ValueError
    if "monitorDesktop" in layout and type(layout["monitorDesktop"]) is not bool:
        raise ValueError


def validate_layout(layout):
    check_schema(layout)
    if len(encode(layout)) > LAYOUT_LIMIT:
        raise VoiceError("This layout is too large to save.")
    return without_theme(layout)


def without_theme(layout):
    if layout is None or "monitorTheme" not in layout:
        return layout
    return {key: value for key, value in layout.items() if key != "monitorTheme"}


def workspace_name(value):
    if not isinstance(value, str):
        raise ValueError
    name = value.strip()
    if not 1 <= len(name) <= NAME_LIMIT or not name.isprintable():
        raise VoiceError("Enter a workspace name of up to 40 characters.")
    return name


def layout_preview(layout):
    """Describe docked panels with normalized rectangles and no view data."""
    if layout is None:
        return None
    panels = []

    def visit(node, x, y, width, height, depth):
        if not isinstance(node, dict) or depth > 24 or len(panels) >= 24:
            return
        kind = node.get("kind")
        if kind == "panel":
            panels.append([round(value, 3) for value in (x, y, width, height)])
        elif kind == "stage":
            visit(node.get("child"), x, y, width, height, depth + 1)
        elif kind == "split":
            children, weights = node.get("children"), node.get("weights")
            if not isinstance(children, list) or not children:
                return
            children = children[:24]
            if (not isinstance(weights, list) or len(weights) < len(children)
                    or not all(type(weight) in (int, float) and 0 < weight <= 1e6
                               for weight in weights[:len(children)])):
                weights = [1] * len(children)
            total = sum(weights[:len(children)])
            for child, weight in zip(children, weights):
                share = weight / total
                if node.get("axis") == "y":
                    visit(child, x, y, width, height * share, depth + 1)
                    y += height * share
                else:
                    visit(child, x, y, width * share, height, depth + 1)
                    x += width * share

    visit(layout.get("root"), 0, 0, 1, 1, 0)
    return panels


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
            if saved["schema"] in (2, 3, 4, 5):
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
                if saved["schema"] == 2:
                    saved["map"] = None
                if saved["map"] is not None:
                    check_schema(saved["map"])
                if saved["schema"] != 5:
                    saved["resume"] = None
                elif saved["resume"] is not None:
                    check_schema(saved["resume"])
                return saved
            validate_layout(saved)
            legacy = saved
        except FileNotFoundError:
            pass
        except (OSError, ValueError, KeyError, TypeError, RecursionError, VoiceError):
            raise VoiceError("Could not read the saved workspaces.") from None
        return {"schema": 5, "active": DEFAULT, "revision": 0, "layouts": {DEFAULT: legacy},
                "map": None, "resume": None}

    @staticmethod
    def _summary(saved):
        active = saved["active"]
        layouts = saved["layouts"]
        return {
            "active": active, "revision": saved["revision"],
            "layout": without_theme(layouts[active]),
            "resume": without_theme(saved["resume"]),
            "names": list(layouts), "map": without_theme(saved["map"]),
            "previews": {name: layout_preview(layout) for name, layout in layouts.items()},
        }

    def read(self):
        with self._locked():
            return self._summary(self._read())

    def legacy_theme(self):
        with self._locked():
            try:
                saved = self._read()
            except VoiceError:
                return None
            active = saved["active"]
            layout = saved["layouts"][active]
            if saved["schema"] == 2:
                layout = saved.get("layout") or layout
            elif saved["schema"] == 3 and isinstance(saved.get("drafts"), dict):
                layout = saved["drafts"].get(active) or layout
            return layout.get("monitorTheme") if isinstance(layout, dict) else None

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

    def _write(self, edit, revision, *, checkpoint=False):
        with self._locked():
            saved = self._read()
            if revision != saved["revision"]:
                raise VoiceError("The saved workspaces changed in another window. Reopen Monitor to load them.")
            edit(saved)
            saved = {"schema": 5, "active": saved["active"], "revision": revision if checkpoint else revision + 1,
                     "layouts": saved["layouts"], "map": saved["map"], "resume": saved["resume"]}
            temporary = self.path.with_name(f".workspace-{uuid4().hex}.tmp")
            try:
                temporary.write_bytes(encode(saved))
                temporary.replace(self.path)
            finally:
                temporary.unlink(missing_ok=True)
            return saved

    def change(self, request):
        if not isinstance(request, dict) or type(request.get("revision")) is not int:
            raise ValueError
        if request.keys() == {"revision", "resume"}:
            layout = validate_layout(request["resume"])

            def edit(saved):
                saved["resume"] = layout

            self._write(edit, request["revision"], checkpoint=True)
            return {}

        if request.keys() == {"revision", "name", "layout"}:
            name, layout = workspace_name(request["name"]), validate_layout(request["layout"])

            def edit(saved):
                layouts = saved["layouts"]
                if any(existing.casefold() == name.casefold() for existing in layouts):
                    raise VoiceError("A workspace already uses that name.")
                if len(layouts) >= MAX_WORKSPACES:
                    raise VoiceError("The workspace list is full.")
                layouts[name] = layout
                saved["active"] = name
                saved["resume"] = None

        elif request.keys() == {"revision", "layout"}:
            layout = validate_layout(request["layout"])

            def edit(saved):
                saved["layouts"][saved["active"]] = layout
                saved["resume"] = None

        elif request.keys() == {"revision", "select"}:
            name = workspace_name(request["select"])

            def edit(saved):
                if name not in saved["layouts"]:
                    raise VoiceError("That workspace is unavailable.")
                saved["active"] = name
                saved["resume"] = None

        elif request.keys() == {"revision", "save_map"}:
            layout = validate_layout(request["save_map"])

            def edit(saved):
                saved["map"] = layout

        else:
            raise ValueError
        return self._summary(self._write(edit, request["revision"]))
