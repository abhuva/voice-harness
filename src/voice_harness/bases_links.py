"""Extract internal note references and derive index keys without opening link targets."""

import posixpath
import re
from unicodedata import normalize
from urllib.parse import unquote

from .local_files import MARKDOWN_TYPES


ESCAPE = r"\\[^\w\s]"
LINK = (
    r"\[\[(?P<wiki>[^\]\n]+)\]\]|"
    r"\[(?:\\.|[^\\\[\]\n]|\[(?:\\.|[^\\\[\]\n])*\])*\]"
    r"\([ \t]*(?P<markdown><[^<>\n]+>|(?:\\.|[^\\\s()]|\([^()\n]*\))+)"
    r"""(?:[ \t]+(?:"[^"\n]*"|'[^'\n]*'|\([^()\n]*\)))?[ \t]*\)"""
)
LINKS = re.compile(ESCAPE + "|" + LINK)


def path_key(path):
    return normalize("NFC", path).casefold()


def link_text(match):
    if wiki := match["wiki"]:
        return wiki.split("|", 1)[0].split("#", 1)[0].strip()
    if markdown := match["markdown"]:
        destination = markdown.removeprefix("<").removesuffix(">").split("#", 1)[0]
        try:
            return unquote(re.sub(r"\\([^\w])", r"\1", destination), errors="strict")
        except UnicodeError:
            return None
    return None


def yaml_links(value):
    pending = [value]
    while pending:
        item = pending.pop()
        if isinstance(item, dict):
            pending.extend(item.values())
        elif isinstance(item, list):
            pending.extend(item)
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
    return sorted({keys for target in links if (keys := target_keys(source, target))})
