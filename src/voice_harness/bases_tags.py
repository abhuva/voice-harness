"""Extract and normalize the tags used by Bases filters."""

import re
from unicodedata import category

from .bases_links import ESCAPE, LINK, link_text


FENCE = re.compile(r"(?: {0,3}>[ \t]?)* {0,3}(`{3,}|~{3,})(.*)")
INLINE = re.compile(
    ESCAPE + r"|(?P<comment><!--|%%)|"
    r"(?<!`)(?P<ticks>`+)(?!`).*?(?<!`)(?P=ticks)(?!`)|" + LINK +
    r"|</?[A-Za-z][^<>\n]*>|"
    r"(?P<tag>(?<![\w/#])#)"
)
COMMENTS = {"<!--": "-->", "%%": "%%"}


def tag_character(char):
    return char.isalnum() or char in "_-/\u200d" or (
        not char.isascii() and category(char) in {"Mn", "Mc", "Me", "So", "Sk"})


def tag_key(value):
    if not isinstance(value, str):
        return None
    name = value.removeprefix("#")
    if (all(name.split("/")) and not name.isdecimal() and all(map(tag_character, name))):
        return name.casefold()
    return None


def scan_markdown(lines, interrupted):
    """Scan note text line by line for tags and internal link text."""
    tags = set()
    links = {}
    fence = comment = None
    for line in lines:
        if interrupted():
            raise InterruptedError
        marker = FENCE.match(line) if comment is None else None
        if fence:
            if marker:
                run, rest = marker.groups()
                if run[0] == fence[0] and len(run) >= len(fence) and not rest.strip():
                    fence = None
            continue
        if marker:
            run, rest = marker.groups()
            if run[0] == "~" or "`" not in rest:
                fence = run
                continue
        if comment is None and not any(marker in line for marker in ("#", "[[", "](", "%%", "<!--")):
            continue

        cursor = 0
        while cursor < len(line):
            if comment:
                end = line.find(comment, cursor)
                if end < 0:
                    break
                cursor, comment = end + len(comment), None
            match = INLINE.search(line, cursor)
            if not match:
                break
            cursor = match.end()
            if opener := match["comment"]:
                comment = COMMENTS[opener]
            elif match["tag"]:
                start = cursor
                while cursor < len(line) and tag_character(line[cursor]):
                    cursor += 1
                if tag := tag_key(line[start:cursor]):
                    tags.add(tag)
            elif link := link_text(match):
                links.setdefault(link, None)
    return tags, links
