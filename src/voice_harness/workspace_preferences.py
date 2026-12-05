"""Local Monitor presentation preferences."""

from contextlib import contextmanager
import json
import re
from uuid import uuid4

from PyQt6.QtCore import QLockFile

from .contracts import VoiceError


_SLUG = re.compile(r"[a-z][a-z0-9-]{0,31}")
_COLOR = re.compile(r"#[a-fA-F0-9]{6}")
_LIMIT = 64 * 1024


def _slug(value):
    return isinstance(value, str) and _SLUG.fullmatch(value) is not None


def _colors(values):
    return isinstance(values, dict) and len(values) <= 32 and all(
        _slug(key) and isinstance(value, str) and _COLOR.fullmatch(value)
        for key, value in values.items()
    )


def _navigation_split(value):
    return type(value) is int and 10 <= value <= 90


class WorkspacePreferences:
    def __init__(self, path, legacy_theme):
        self.path = path
        self.legacy_theme = legacy_theme

    def _read(self):
        try:
            with self.path.open("rb") as source:
                data = source.read(_LIMIT + 1)
            if len(data) > _LIMIT:
                raise ValueError
            settings = json.loads(data)
            if (not isinstance(settings, dict)
                    or settings.keys() - {"theme", "zoom", "navigationSplit", "minimap"} != {"quick", "colors"}):
                raise ValueError
            settings.pop("zoom", None)
            quick, colors = settings["quick"], settings["colors"]
            if ("theme" in settings and not _slug(settings["theme"])
                    or "navigationSplit" in settings and not _navigation_split(settings["navigationSplit"])
                    or "minimap" in settings and type(settings["minimap"]) is not bool
                    or not isinstance(quick, list) or not all(map(_slug, quick))
                    or len(quick) > 24 or len(set(quick)) != len(quick)
                    or not isinstance(colors, dict) or len(colors) > 24
                    or not all(_slug(key) and _colors(value) for key, value in colors.items())):
                raise ValueError
            return settings
        except FileNotFoundError:
            return {"quick": ["dark", "light"], "colors": {}}
        except (ValueError, RecursionError):
            raise VoiceError("Could not read the Monitor settings.") from None

    @contextmanager
    def _locked(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        lock = QLockFile(str(self.path.with_suffix(".lock")))
        lock.setStaleLockTime(0)
        if not lock.tryLock(500):
            raise VoiceError("The Monitor settings are busy. Try again.")
        try:
            yield
        finally:
            lock.unlock()

    def _save(self, settings):
        temporary = self.path.with_name(f".monitor-settings-{uuid4().hex}.tmp")
        try:
            temporary.write_text(json.dumps(settings, separators=(",", ":")), encoding="utf-8")
            temporary.replace(self.path)
        finally:
            temporary.unlink(missing_ok=True)

    def _set_initial_theme(self, settings):
        theme = self.legacy_theme()
        settings["theme"] = theme if _slug(theme) else "dark"

    def read(self):
        settings = self._read()
        if "theme" not in settings:
            with self._locked():
                settings = self._read()
                if "theme" not in settings:
                    self._set_initial_theme(settings)
                    self._save(settings)
        return settings

    def change(self, patch):
        if not isinstance(patch, dict):
            raise ValueError
        with self._locked():
            settings = self._read()
            if patch.keys() == {"navigationSplit"} and _navigation_split(patch["navigationSplit"]):
                settings.update(patch)
            elif patch.keys() == {"minimap"} and type(patch["minimap"]) is bool:
                settings.update(patch)
            elif patch.keys() == {"theme", "quick"} and _slug(patch["theme"]) and type(patch["quick"]) is bool:
                theme = patch["theme"]
                quick = settings["quick"]
                if patch["quick"] and theme not in quick:
                    quick.append(theme)
                elif not patch["quick"] and theme in quick:
                    quick.remove(theme)
                if len(quick) > 24:
                    raise ValueError
            elif patch.keys() in ({"theme"}, {"theme", "colors"}) and _slug(patch["theme"]):
                settings["theme"] = patch["theme"]
                if "colors" in patch:
                    overrides = patch["colors"]
                    if not _colors(overrides):
                        raise ValueError
                    colors = settings["colors"]
                    if overrides:
                        colors[patch["theme"]] = overrides
                    else:
                        colors.pop(patch["theme"], None)
                    if len(colors) > 24:
                        raise ValueError
            else:
                raise ValueError
            if "theme" not in settings:
                self._set_initial_theme(settings)
            self._save(settings)
            return settings
