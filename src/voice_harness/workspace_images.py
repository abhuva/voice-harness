"""Local raster images shared by saved Monitor layouts and navigation."""

import base64
from hashlib import sha256
import re
from uuid import uuid4

from PyQt6.QtCore import QBuffer, QByteArray, QIODevice
from PyQt6.QtGui import QImageReader

from .contracts import VoiceError


_FORMATS = {"icon": ("png", 96), "wallpaper": ("jpeg", 1920)}
_LIMIT = 2 * 1024 * 1024
IMAGE_REQUEST_LIMIT = 4 * ((_LIMIT + 2) // 3) + 128


def image_id(value, kind):
    return isinstance(value, str) and re.fullmatch(fr"{kind}-[a-f0-9]{{64}}", value) is not None


class WorkspaceImages:
    def __init__(self, path):
        self.path = path

    def save(self, request):
        if not isinstance(request, dict) or request.keys() != {"kind", "image"}:
            raise ValueError
        kind, encoded = request["kind"], request["image"]
        if not isinstance(kind, str) or kind not in _FORMATS or not isinstance(encoded, str):
            raise ValueError
        data = base64.b64decode(encoded, validate=True)
        if not 0 < len(data) <= _LIMIT:
            raise ValueError
        format_name, edge = _FORMATS[kind]
        source = QBuffer()
        source.setData(QByteArray(data))
        source.open(QIODevice.OpenModeFlag.ReadOnly)
        reader = QImageReader(source, format_name.encode())
        reader.setAutoDetectImageFormat(False)
        if not reader.canRead():
            raise VoiceError("Could not read the selected image.")
        size = reader.size()
        if (not size.isValid() or max(size.width(), size.height()) > edge or reader.read().isNull()):
            raise VoiceError("Could not read the selected image.")

        reference = f"{kind}-{sha256(data).hexdigest()}"
        self.path.mkdir(parents=True, exist_ok=True)
        target = self.path / reference
        if not target.is_file():
            temporary = self.path / f".image-{uuid4().hex}.tmp"
            try:
                temporary.write_bytes(data)
                try:
                    temporary.replace(target)
                except PermissionError:
                    if not target.is_file():
                        raise
            finally:
                temporary.unlink(missing_ok=True)
        return {"id": reference}

    def read(self, reference):
        kind = reference.partition("-")[0]
        if kind not in _FORMATS or not image_id(reference, kind):
            raise ValueError
        with (self.path / reference).open("rb") as source:
            data = source.read(_LIMIT + 1)
        if not 0 < len(data) <= _LIMIT:
            raise ValueError
        return {"image": f"data:image/{_FORMATS[kind][0]};base64,{base64.b64encode(data).decode('ascii')}"}
