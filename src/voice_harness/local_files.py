"""Validate local paths and read versioned UTF-8 files."""

from codecs import BOM_UTF8
from dataclasses import dataclass
from hashlib import sha256
import re
import stat

from .contracts import VoiceError


TEXT_LIMIT = 1024 * 1024
MARKDOWN_TYPES = frozenset({".md", ".markdown", ".mdown", ".mkd"})
RASTER_TYPES = {".png": "png", ".jpg": "jpeg", ".jpeg": "jpeg", ".gif": "gif",
                ".webp": "webp", ".bmp": "bmp"}
BASES_IMAGE_TYPES = RASTER_TYPES | {".svg": "svg", ".avif": "avif", ".apng": "png"}
LINE_ENDING = re.compile(r"\r\n|\r|\n")
WINDOWS_DEVICES = {"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"} | {
    f"{port}{number}" for port in ("COM", "LPT") for number in "123456789¹²³"
}


def valid_filename(name):
    if (not isinstance(name, str) or not name or name.endswith((".", " "))
            or any(char in '/\\:*?"<>|' or ord(char) < 32 for char in name)
            or name.partition(".")[0].rstrip(" ").upper() in WINDOWS_DEVICES):
        raise VoiceError("Enter a valid filename for this folder.")
    try:
        name.encode("utf-8")
    except UnicodeError:
        raise VoiceError("Enter a valid filename for this folder.") from None
    return name


def is_link_or_junction(info):
    junction = getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", None)
    return stat.S_ISLNK(info.st_mode) or (junction is not None and getattr(info, "st_reparse_tag", None) == junction)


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


@dataclass(frozen=True)
class DocumentVersion:
    text: str
    revision: str
    encoding: str
    newline: str

    @classmethod
    def read(cls, path):
        data = document_bytes(path)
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


def document_bytes(path):
    try:
        with path.open("rb") as file:
            data = file.read(TEXT_LIMIT + 1)
    except OSError:
        raise VoiceError("Could not read the file.") from None
    if len(data) > TEXT_LIMIT:
        raise VoiceError("The editor supports files up to 1 MiB.")
    return data
