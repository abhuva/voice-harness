"""List entries beneath the folder selected in Monitor."""

import os
from pathlib import Path
from secrets import token_urlsafe
from stat import IO_REPARSE_TAG_MOUNT_POINT

from .contracts import VoiceError


class WorkspaceExplorer:
    def __init__(self, root):
        self.selection = token_urlsafe(16), Path(root).resolve()

    def select_root(self, path):
        try:
            root = Path(path).resolve(strict=True)
            if str(root).startswith(("\\\\", "//")) or not root.is_dir():
                raise OSError
        except (OSError, RuntimeError, ValueError):
            raise VoiceError("Choose an available folder on this machine.") from None
        self.selection = token_urlsafe(16), root

    def current(self):
        token, root = self.selection
        return {"root": token, "location": str(root), **self.list_folder({"root": token, "path": []})}

    def resolve(self, data):
        token, root = self.selection
        if not isinstance(data, dict) or data.get("root") != token:
            raise VoiceError("The explorer root changed. Select the folder again.")
        parts = data.get("path")
        if not isinstance(parts, list) or any(
                not isinstance(part, str) or part in ("", ".", "..")
                or any(char in part for char in "/\\:\x00") for part in parts):
            raise VoiceError("Choose an entry under the explorer root.")
        candidate = root.joinpath(*parts)
        try:
            path = candidate.resolve(strict=True)
            if str(root).startswith(("\\\\", "//")) or path != candidate or not path.is_relative_to(root):
                raise OSError
            return path
        except (OSError, ValueError, RuntimeError):
            raise VoiceError("The selected entry is unavailable under the explorer root.") from None

    def list_folder(self, data):
        path = self.resolve(data)
        folders, files = [], []
        try:
            with os.scandir(path) as entries:
                for entry in entries:
                    if entry.is_symlink():
                        continue
                    if entry.is_dir(follow_symlinks=False):
                        if getattr(entry.stat(follow_symlinks=False), "st_reparse_tag", 0) != IO_REPARSE_TAG_MOUNT_POINT:
                            folders.append(entry.name)
                    elif entry.is_file(follow_symlinks=False):
                        files.append(entry.name)
        except OSError:
            raise VoiceError("Could not list the selected folder.") from None
        return {"folders": sorted(folders, key=str.casefold), "files": sorted(files, key=str.casefold)}

    def file(self, data):
        path = self.resolve(data)
        if not path.is_file():
            raise VoiceError("Choose a file to open.")
        return path
