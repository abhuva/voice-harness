"""Local raster images shared by saved Monitor layouts and navigation."""

import base64
from hashlib import sha256
from io import BytesIO
import re
from threading import Lock
from uuid import uuid4

from PyQt6.QtCore import QBuffer, QByteArray, QIODevice, QSize, Qt
from PyQt6.QtGui import QImageReader

from .contracts import VoiceError
from .local_files import BASES_IMAGE_TYPES


_FORMATS = {"icon": ("png", 96), "wallpaper": ("jpeg", 1920)}
_LIMIT = 2 * 1024 * 1024
_COVER_DECODE_LOCK = Lock()
IMAGE_REQUEST_LIMIT = 4 * ((_LIMIT + 2) // 3) + 128


def image_id(value, kind):
    return isinstance(value, str) and re.fullmatch(fr"{kind}-[a-f0-9]{{64}}", value) is not None


def cover_preview(path):
    # A decoder can allocate the full source image before scaling it.
    with _COVER_DECODE_LOCK:
        return _read_cover(path)


def _read_cover(path):
    with path.open("rb") as file:
        data = file.read(4 * _LIMIT + 1)
    if not 0 < len(data) <= 4 * _LIMIT:
        raise VoiceError("This image is too large for a Bases preview.")
    suffix = path.suffix.lower()
    if suffix == ".avif":
        return _avif_cover(data)
    source = QBuffer()
    source.setData(QByteArray(data))
    source.open(QIODevice.OpenModeFlag.ReadOnly)
    reader = QImageReader(source, BASES_IMAGE_TYPES[suffix].encode())
    reader.setAutoDetectImageFormat(False)
    reader.setAutoTransform(True)
    size = reader.size()
    if not size.isValid() or size.width() * size.height() > 24_000_000:
        raise VoiceError("Could not read the Bases image.")
    if max(size.width(), size.height()) > 480:
        reader.setScaledSize(size.scaled(QSize(480, 480), Qt.AspectRatioMode.KeepAspectRatio))
    image = reader.read()
    output = QBuffer()
    output.open(QIODevice.OpenModeFlag.WriteOnly)
    if image.isNull() or not image.save(output, "PNG"):
        raise VoiceError("Could not read the Bases image.")
    return {"image": "data:image/png;base64," + base64.b64encode(bytes(output.data())).decode("ascii")}


def _avif_cover(data):
    try:
        from PIL import Image, ImageOps
    except ImportError:
        raise VoiceError("Pillow is required to preview AVIF images.") from None

    try:
        with Image.open(BytesIO(data), formats=["AVIF"]) as image:
            if not 0 < image.width * image.height <= 24_000_000:
                raise VoiceError("Could not read the Bases image.")
            image.thumbnail((480, 480))
            output = BytesIO()
            ImageOps.exif_transpose(image).save(output, "PNG")
    except (KeyError, OSError, ValueError, Image.DecompressionBombError):
        raise VoiceError("Could not read the Bases image.") from None
    return {"image": "data:image/png;base64," + base64.b64encode(output.getvalue()).decode("ascii")}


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
