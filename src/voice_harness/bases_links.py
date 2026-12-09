"""Extract internal note references and derive index keys without opening link targets."""

import posixpath
import re
from unicodedata import normalize
from urllib.parse import unquote

from .local_files import MARKDOWN_TYPES, RASTER_TYPES


ESCAPE = r"\\[^\w\s]"
REFERENCE_TYPES = MARKDOWN_TYPES | RASTER_TYPES.keys() | frozenset({
    ".base", ".canvas", ".pdf", ".svg", ".avif", ".apng", ".flac", ".m4a", ".mp3", ".ogg",
    ".wav", ".webm", ".3gp", ".mkv", ".mov", ".mp4", ".ogv",
})
LINK = (
    r"(?P<embed>!)?(?:\[\[(?P<wiki>[^\]\n]+)\]\]|"
    r"\[(?:\\.|[^\\\[\]\n]|\[(?:\\.|[^\\\[\]\n])*\])*\]"
    r"\([ \t]*(?P<markdown><[^<>\n]+>|(?:\\.|[^\\\s()]|\([^()\n]*\))+)"
    r"""(?:[ \t]+(?:"[^"\n]*"|'[^'\n]*'|\([^()\n]*\)))?[ \t]*\))"""
)
LINKS = re.compile(ESCAPE + "|" + LINK)


def path_key(path):
    return normalize("NFC", path).casefold()


def link_text(match):
    """Return decoded destination, fragment, label, and embed status."""
    if wiki := match["wiki"]:
        address, _, label = wiki.replace(r"\|", "|").partition("|")
        destination, _, fragment = address.strip().partition("#")
    elif markdown := match["markdown"]:
        address = markdown.removeprefix("<").removesuffix(">")
        destination, _, fragment = address.partition("#")
        label = match[0].removeprefix("!")[1:].rsplit("](", 1)[0]
        try:
            destination = unquote(re.sub(r"\\([^\w])", r"\1", destination), errors="strict")
            fragment = unquote(fragment, errors="strict")
        except UnicodeError:
            return None
    else:
        return None
    if (destination or fragment) and not re.match(r"^(?:[A-Za-z][A-Za-z0-9+.-]*:|//)", destination):
        return destination, fragment, label, bool(match["embed"])
    return None


def yaml_links(value):
    pending = [value]
    while pending:
        item = pending.pop()
        if isinstance(item, dict):
            pending.extend(reversed(item.values()))
        elif isinstance(item, list):
            pending.extend(reversed(item))
        elif isinstance(item, str):
            for match in LINKS.finditer(item):
                if link := link_text(match):
                    yield link


def target_keys(source, target, *, note=True):
    folder = posixpath.dirname(source)
    if (not target or target.endswith("/") or target.startswith("//")
            or any(char in target for char in "\\:\x00?")):
        return None
    if note and posixpath.splitext(target)[1].lower() not in MARKDOWN_TYPES:
        target += ".md"
    bare = "/" not in target
    if bare or target.startswith(("./", "../")):
        target = posixpath.join(folder, target)
    target = posixpath.normpath(target.lstrip("/"))
    if target in (".", "..") or target.startswith("../"):
        return None
    key = path_key(target)
    return key, posixpath.basename(key) if bare else ""


def link_keys(source, links):
    return sorted({keys for target, _, _, _ in links
                   if (keys := target_keys(source, target, note=posixpath.splitext(target)[1].lower()
                                           not in REFERENCE_TYPES))})
