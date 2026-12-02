"""Discover local folders and publish paged snapshots independently of the UI."""

from collections import OrderedDict
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
from secrets import token_urlsafe
import sqlite3
from stat import IO_REPARSE_TAG_MOUNT_POINT
from threading import Condition, Event, Thread
from time import time
from uuid import uuid4

from .contracts import VoiceError
from .explorer_cache import ExplorerCache


MARKDOWN_SUFFIXES = {".md", ".markdown", ".mdown", ".mkd"}
TEXT_SUFFIXES = {
    ".txt", ".text", ".log", ".csv", ".tsv", ".ini", ".cfg", ".conf", ".json", ".yaml", ".yml",
    ".toml", ".xml", ".rst", ".adoc", ".py", ".js", ".css", ".html", ".ps1", ".bat", ".sh",
}
TEXT_NAMES = {"readme", "license", "licence", "copying", "changelog", "authors", "makefile", "dockerfile"}
WINDOWS_DEVICES = {"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"} | {
    f"{port}{number}" for port in ("COM", "LPT") for number in "123456789¹²³"
}


def document_kind(name):
    suffix = Path(name).suffix.lower()
    if suffix in MARKDOWN_SUFFIXES:
        return "markdown"
    if suffix in TEXT_SUFFIXES or name.lower() in TEXT_NAMES:
        return "text"
    return None


def path_parts(parts):
    if not isinstance(parts, list) or any(
            not isinstance(part, str) or part in ("", ".", "..")
            or any(char in part for char in "/\\:\x00") for part in parts):
        raise VoiceError("Choose an entry under the explorer root.")
    return tuple(parts)


def local_path(root, parts):
    candidate = root.joinpath(*parts)
    try:
        path = candidate.resolve(strict=True)
        if str(root).startswith(("\\\\", "//")) or path != candidate or not path.is_relative_to(root):
            raise OSError
        return path
    except (OSError, ValueError, RuntimeError):
        raise VoiceError("The selected entry is unavailable under the explorer root.") from None


def local_file(root, parts):
    path = local_path(root, parts)
    if not path.is_file():
        raise VoiceError("Choose a file to open.")
    return path


def scan_directory(path, *, probe, cancelled):
    folders, files = [], []
    has_children, file_count = False, 0
    with os.scandir(path) as entries:
        for entry in entries:
            if cancelled():
                return
            if entry.is_symlink():
                continue
            if entry.is_dir(follow_symlinks=False):
                if getattr(entry.stat(follow_symlinks=False), "st_reparse_tag", 0) != IO_REPARSE_TAG_MOUNT_POINT:
                    if probe:
                        has_children = True
                    else:
                        folders.append(entry.name)
            elif entry.is_file(follow_symlinks=False):
                if probe:
                    file_count += 1
                else:
                    files.append(entry.name)
    return (has_children, file_count) if probe else (folders, files)


@dataclass
class ExplorerView:
    selected: tuple = ()
    expanded: set = field(default_factory=lambda: {()})
    folder_pages: dict = field(default_factory=dict)
    file_page: int = 0

    @classmethod
    def restore(cls, saved):
        return cls(path_parts(saved["selected"]), {path_parts(parts) for parts in saved["expanded"]})

    def navigation(self):
        return {"selected": self.selected, "expanded": sorted(self.expanded)}


class WorkspaceExplorer:
    def __init__(self, root):
        self.navigation = root / "var" / "explorer-navigation.json"
        self.cache_path = root / "var" / "explorer.sqlite3"
        self.cache = None
        self.condition = Condition()
        self.closed = False
        self.revision = 0
        self.workers = []
        self.foreground = OrderedDict()
        self.background = {}
        self.running = set()
        try:
            saved = json.loads(self.navigation.read_bytes())
            chosen = Path(saved["location"])
            if not chosen.is_absolute() or str(chosen).startswith(("\\\\", "//")):
                raise ValueError
            views = {name: ExplorerView.restore(view) for name, view in saved["views"].items()}
        except (OSError, ValueError, KeyError, TypeError, AttributeError, VoiceError):
            chosen, views = root.resolve(), {}
        self._use_root(chosen, views)

    def _use_root(self, root, views):
        self.selection = token_urlsafe(16), root
        self.saved_views = views
        self.views = {}
        self.verified_since = time()
        self.cancel_root = Event()
        self.failures = set()
        self.refresh_after_scan = set()
        self.save_error = ""

    def _changed(self):
        self.revision += 1
        self.condition.notify_all()

    def _save_navigation(self):
        temporary = self.navigation.with_name(f".explorer-{uuid4().hex}.tmp")
        try:
            self.navigation.parent.mkdir(parents=True, exist_ok=True)
            temporary.write_text(json.dumps({
                "location": str(self.selection[1]),
                "views": {name: view.navigation() for name, view in self.saved_views.items()},
            }), encoding="utf-8")
            temporary.replace(self.navigation)
            self.save_error = ""
        except OSError:
            self.save_error = "Could not save explorer navigation."
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass

    def select_root(self, path):
        try:
            root = Path(path).resolve(strict=True)
            if str(root).startswith(("\\\\", "//")) or not root.is_dir():
                raise OSError
        except (OSError, RuntimeError, ValueError):
            raise VoiceError("Choose an available folder on this machine.") from None
        with self.condition:
            self.cancel_root.set()
            self.foreground.clear()
            self.background.clear()
            self._use_root(root, {})
            self._queue(())
            self._save_navigation()
            self._changed()

    def _start(self):
        if self.closed:
            raise VoiceError("The explorer is closing.")
        if self.cache is None:
            try:
                self.cache = ExplorerCache(self.cache_path)
            except (OSError, sqlite3.Error):
                raise VoiceError("Could not open the explorer cache.") from None
            for background in (False, True):
                worker = Thread(target=self._work, args=(background,), daemon=True, name="Explorer discovery")
                self.workers.append(worker)
                worker.start()

    def _view(self, name):
        if name not in self.views:
            if name not in self.saved_views:
                self.saved_views[name] = ExplorerView()
            self.views[name] = self.saved_views[name]
            self._plan_visible()
        return self.views[name]

    def _queue(self, parts):
        self.background.pop(parts, None)
        self.failures.discard((parts, False))
        if (self.selection[0], parts, False) not in self.running:
            self.foreground[parts] = False
            self.foreground.move_to_end(parts, last=False)

    def _work(self, background):
        while True:
            with self.condition:
                self.condition.wait_for(lambda: self.closed or (self.background if background else self.foreground))
                if self.closed:
                    return
                queue = self.background if background else self.foreground
                parts = next(iter(queue))
                probe = queue.pop(parts)
                token, root = self.selection
                cancelled = self.cancel_root.is_set
                job = token, parts, probe
                self.running.add(job)
            failed = False
            try:
                started = time()
                path = local_path(root, parts)
                result = scan_directory(path, probe=probe, cancelled=cancelled)
                if not cancelled():
                    if probe:
                        self.cache.save_probe(root, json.dumps(parts), *result, started)
                    else:
                        self.cache.save_listing(root, json.dumps(parts), *result, cancelled)
            except (OSError, ValueError, VoiceError, sqlite3.Error):
                failed = True
            finally:
                with self.condition:
                    self.running.remove(job)
                    if not cancelled():
                        if not probe and parts in self.refresh_after_scan:
                            self.refresh_after_scan.remove(parts)
                            self._queue(parts)
                        elif failed:
                            self.failures.add((parts, probe))
                        elif not probe:
                            self.failures.discard((parts, True))
                            try:
                                self._plan_visible()
                            except VoiceError:
                                pass
                        self._changed()

    def current(self):
        with self.condition:
            self._start()
            return self._snapshot(self._view(""))

    def change(self, data):
        if not isinstance(data, dict):
            raise VoiceError("Choose an explorer action.")
        name = data.get("view", "")
        if not isinstance(name, str) or len(name) > 160:
            raise VoiceError("Choose an explorer view.")
        with self.condition:
            self._start()
            action = data.get("action")
            if action == "open":
                return self._snapshot(self._view(name))
            if action == "wait":
                revision = data.get("revision")
                self.condition.wait_for(lambda: self.closed or self.revision != revision, timeout=2)
                if self.closed:
                    raise VoiceError("The explorer is closing.")
                if self.revision == revision:
                    return {"revision": revision}
                # Combine quick probe completions before projecting the tree again.
                self.condition.wait_for(lambda: self.closed, timeout=.05)
                return self._snapshot(self._view(name))
            if data.get("root") != self.selection[0]:
                raise VoiceError("The explorer root changed. Select the folder again.")
            view = self._view(name)
            if action == "createFile":
                return self._create_file(view, data)
            if action == "select":
                parts = path_parts(data.get("path"))
                if view.selected != parts:
                    view.selected, view.file_page = parts, 0
                    self._save_navigation()
                self._queue(parts)
            elif action == "toggle":
                parts = path_parts(data.get("path"))
                if parts in view.expanded:
                    view.expanded.remove(parts)
                else:
                    view.expanded.add(parts)
                    self._queue(parts)
                self._save_navigation()
            elif action == "refresh":
                self._queue(view.selected)
            elif action in ("filePage", "folderPage"):
                page = data.get("page")
                if type(page) is not int or page < 0:
                    raise VoiceError("Choose a valid explorer page.")
                if action == "filePage":
                    view.file_page = page
                else:
                    view.folder_pages[path_parts(data.get("path"))] = page
            else:
                raise VoiceError("Choose an explorer action.")
            self._plan_visible()
            self._changed()
            return self._snapshot(view)

    def _create_file(self, view, data):
        parts = path_parts(data.get("path"))
        if parts != view.selected:
            raise VoiceError("The selected folder changed. Open Create file again.")
        name = data.get("name")
        if (not isinstance(name, str) or not name or name.endswith((".", " "))
                or any(char in '/\\:*?"<>|' or ord(char) < 32 for char in name)
                or name.partition(".")[0].rstrip(" ").upper() in WINDOWS_DEVICES):
            raise VoiceError("Enter a valid filename for this folder.")
        try:
            name.encode("utf-8")
        except UnicodeError:
            raise VoiceError("Enter a valid filename for this folder.") from None

        token, root = self.selection
        folder = local_path(root, parts)
        if not folder.is_dir():
            raise VoiceError("The selected folder is unavailable.")
        try:
            with (folder / name).open("xb"):
                pass
        except FileExistsError:
            raise VoiceError("An entry with that name already exists in this folder.") from None
        except OSError:
            raise VoiceError("Could not create the file in this folder.") from None

        if (token, parts, False) in self.running:
            # The running directory scan may have already passed the new file.
            self.refresh_after_scan.add(parts)
        else:
            self._queue(parts)
        self._changed()
        return {"created": name}

    def _plan_visible(self):
        token, root = self.selection
        pending = {}

        def verify_listing(parts, listing):
            if ((not listing or listing[0] < self.verified_since)
                    and parts not in self.foreground and (token, parts, False) not in self.running
                    and (parts, False) not in self.failures):
                pending[parts] = False

        def visit(cache, view, parts):
            key = json.dumps(parts)
            listing = cache.listing(key)
            if parts in view.expanded:
                verify_listing(parts, listing)
                if listing:
                    names, page = cache.page(key, 0, listing[1], view.folder_pages.get(parts, 0))
                    view.folder_pages[parts] = page["index"]
                    for name in names:
                        visit(cache, view, (*parts, name))
            elif (parts not in pending and parts not in self.foreground
                  and (token, parts, False) not in self.running and (token, parts, True) not in self.running
                  and (parts, True) not in self.failures and (parts, False) not in self.failures):
                probe = cache.probe(key)
                listing_fresh = listing is not None and listing[0] >= self.verified_since
                probe_fresh = probe is not None and probe[2] is not None and probe[0] >= self.verified_since
                if not (listing_fresh or probe_fresh):
                    pending[parts] = True

        try:
            with self.cache.read(root) as cache:
                for view in self.views.values():
                    verify_listing(view.selected, cache.listing(json.dumps(view.selected)))
                    visit(cache, view, ())
        except sqlite3.Error:
            raise VoiceError("Could not read the explorer cache.") from None
        self.background = pending
        self.condition.notify_all()

    def _checking(self, parts, probe):
        return (self.background.get(parts) is probe or (not probe and parts in self.foreground)
                or (self.selection[0], parts, probe) in self.running)

    def _snapshot(self, view):
        token, root = self.selection

        def folder(cache, parts):
            key = json.dumps(parts)
            listing = cache.listing(key)
            probe = cache.probe(key)
            checked, has_children = (listing[0], bool(listing[1])) if listing else (None, None)
            count_checked, file_count = (listing[0], listing[2]) if listing else (None, None)
            if probe and (checked is None or probe[0] > checked):
                checked, has_children, probed_count = probe
                if probed_count is not None:
                    count_checked, file_count = checked, probed_count
            expanded = parts in view.expanded
            checking = self._checking(parts, False) or self._checking(parts, True)
            failed = (parts, False) in self.failures or (parts, True) in self.failures
            branch_status = ""
            children, page = [], None
            if expanded and failed:
                branch_status = "Could not check subfolders."
            elif expanded and checking and not listing:
                branch_status = "Checking subfolders…"
            if expanded and listing:
                names, page = cache.page(key, 0, listing[1], view.folder_pages.get(parts, 0))
                children = [folder(cache, (*parts, name)) for name in names]
            return {
                "name": parts[-1] if parts else (root.name or str(root)), "path": parts,
                "selected": parts == view.selected, "expanded": expanded,
                "expandable": has_children is None or bool(has_children) or checked < self.verified_since,
                "childrenState": "unknown" if has_children is None else "branch" if has_children else "leaf",
                "checked": checked, "cached": checked is not None and (checked < self.verified_since or failed),
                "fileCount": file_count,
                "countCached": count_checked is not None and (count_checked < self.verified_since or failed),
                "checking": checking, "failed": failed, "children": children, "page": page,
                "status": branch_status,
            }

        try:
            with self.cache.read(root) as cache:
                tree = folder(cache, ())
                key = json.dumps(view.selected)
                listing = cache.listing(key)
                files, page = cache.page(key, 1, listing[2] if listing else 0, view.file_page)
                view.file_page = page["index"]
        except sqlite3.Error:
            raise VoiceError("Could not read the explorer cache.") from None
        checking = self._checking(view.selected, False)
        failed = (view.selected, False) in self.failures
        if failed:
            status = "Could not check this folder. Showing saved files." if listing else "Could not check this folder."
        elif checking:
            status = "Checking folder. Showing saved files." if listing else "Checking folder…"
        elif listing and listing[0] < self.verified_since:
            status = "Showing saved files."
        else:
            status = "" if files else "No files in this folder."
        return {
            "root": token, "revision": self.revision, "tree": tree, "path": view.selected,
            "name": view.selected[-1] if view.selected else tree["name"],
            "location": str(root.joinpath(*view.selected)), "files": files, "page": page,
            "editable": [name for name in files if document_kind(name)],
            "status": status, "checking": checking, "notice": self.save_error,
            "checked": listing[0] if listing else None,
        }

    def file_entry(self, data):
        token, root = self.selection
        if not isinstance(data, dict) or data.get("root") != token:
            raise VoiceError("The explorer root changed. Select the folder again.")
        return root, path_parts(data.get("path"))

    def file(self, data):
        return local_file(*self.file_entry(data))

    def close(self):
        with self.condition:
            self.closed = True
            self.cancel_root.set()
            self.condition.notify_all()
        for worker in self.workers:
            worker.join(timeout=.25)
