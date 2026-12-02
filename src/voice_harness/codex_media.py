"""Validate the inline images carried by a Codex submission."""

import base64

from .contracts import VoiceError


MAX_IMAGES = 4
MAX_IMAGE_BYTES = 2 * 1024 * 1024
MEDIA_BODY_LIMIT = 4 * ((MAX_IMAGE_BYTES + 2) // 3) + 64 * 1024
IMAGE_HEADERS = {
    "data:image/png;base64": b"\x89PNG\r\n\x1a\n",
    "data:image/jpeg;base64": b"\xff\xd8\xff",
    "data:image/webp;base64": b"RIFF",
}


def image_inputs(images):
    if not isinstance(images, list) or not 1 <= len(images) <= MAX_IMAGES:
        raise VoiceError(f"Attach between 1 and {MAX_IMAGES} images.")
    inputs = []
    total = 0
    for url in images:
        if not isinstance(url, str):
            raise VoiceError("Attach PNG, JPEG, or WebP images.")
        header, _, encoded = url.partition(",")
        signature = IMAGE_HEADERS.get(header)
        if signature is None:
            raise VoiceError("Attach PNG, JPEG, or WebP images.")
        try:
            contents = base64.b64decode(encoded, validate=True)
        except ValueError:
            raise VoiceError("An attached image could not be read.") from None
        if not contents.startswith(signature) or (signature == b"RIFF" and contents[8:12] != b"WEBP"):
            raise VoiceError("An attached image does not match its format.")
        total += len(contents)
        if total > MAX_IMAGE_BYTES:
            raise VoiceError("Attach up to 2 MiB of images per message.")
        inputs.append({"type": "image", "url": url})
    return inputs
