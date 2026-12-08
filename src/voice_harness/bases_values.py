"""Value helpers for saved Base links, covers, and named summaries."""

from functools import lru_cache
import json
import math
import posixpath
import re
from statistics import median, pstdev
from urllib.parse import unquote, urlsplit

from .bases_links import target_keys
from .local_files import MARKDOWN_TYPES, RASTER_TYPES


def decode(value):
    return json.loads(value) if value is not None else None


def link_value(value):
    return isinstance(value, dict) and value.get("$link") in ("note", "url") and isinstance(value.get("key"), str)


def target_text(value):
    if not isinstance(value, str):
        return ""
    value = value.strip()
    if value.startswith("![["):
        value = value[1:]
    if value.startswith("[[") and value.endswith("]]"):
        value = value[2:-2].split("|", 1)[0].strip()
    return value


def web_url(value):
    try:
        parts = urlsplit(value)
        if (parts.scheme in ("https", "http") and parts.hostname and not parts.username
                and parts.password is None and not any(char.isspace() or char == "\\" for char in value)):
            return parts.geturl()
    except ValueError:
        pass
    return None


class ViewValues:
    def __init__(self, db, root):
        self.db = db
        self.root = root
        self.resolve = lru_cache(maxsize=2048)(self.resolve)

    def resolve(self, exact, fallback):
        matches = self.db.execute("""SELECT path FROM entries WHERE root=? AND link_path=? LIMIT 2""",
                                  (self.root, exact)).fetchall()
        if not matches and fallback:
            matches = self.db.execute("""SELECT path FROM entries WHERE root=? AND link_name=? LIMIT 2""",
                                      (self.root, fallback)).fetchall()
        return matches[0][0] if len(matches) == 1 else None

    def link(self, source, value, display=None):
        raw = target_text(value)
        if not raw:
            return None
        if url := web_url(raw):
            return {"$link": "url", "target": url, "key": url, "label": str(display if display is not None else url)}
        try:
            name = unquote(raw.split("#", 1)[0], errors="strict")
        except UnicodeError:
            return None
        if name == source and posixpath.splitext(source)[1].lower() in MARKDOWN_TYPES:
            label = display if display is not None else posixpath.basename(source)
            return {"$link": "note", "target": source, "key": source, "label": str(label)}
        keys = target_keys(source, name)
        if keys is None:
            return None
        target = self.resolve(*keys)
        if target and posixpath.splitext(target)[1].lower() not in MARKDOWN_TYPES:
            target = None
        label = display if display is not None else posixpath.basename(name)
        return {"$link": "note", "target": target, "key": keys[0] if not target else target, "label": str(label)}

    def equal(self, source, left, right):
        if not (link_value(left) or link_value(right)):
            return None
        if not link_value(left):
            left = self.link(source, left)
        if not link_value(right):
            right = self.link(source, right)
        return bool(left and right and (left["$link"], left["key"]) == (right["$link"], right["key"]))

    def cover(self, source, value):
        raw = target_text(value)
        if re.fullmatch(r"#(?:[0-9a-f]{3}|[0-9a-f]{6})", raw, re.I):
            return {"color": raw}
        try:
            name = unquote(raw.split("#", 1)[0], errors="strict")
        except UnicodeError:
            return None
        if posixpath.splitext(name)[1].lower() not in RASTER_TYPES:
            return None
        if name == source:
            return {"path": source}
        keys = target_keys(source, name, note=False)
        path = self.resolve(*keys) if keys else None
        return {"path": path} if path else None


_NUMBER = "CASE WHEN json_type({v}) IN ('integer','real') THEN json_extract({v}, '$') END"
_EMPTY = "({v} IS NULL OR {v} IN ('null','\"\"','[]'))"
_SQL = {
    "sum": "total({n})", "average": "avg({n})", "min": "min({n})", "max": "max({n})",
    "median": "base_stat('median', {n})", "stddev": "base_stat('stddev', {n})",
    "range": "max({n}) - min({n})",
    "earliest": "min(CASE WHEN json_type({v})='text' THEN json_extract({v}, '$') END)",
    "latest": "max(CASE WHEN json_type({v})='text' THEN json_extract({v}, '$') END)",
    "empty": "count(*) FILTER (WHERE " + _EMPTY + ")",
    "filled": "count(*) FILTER (WHERE NOT " + _EMPTY + ")",
    "unique": "count(DISTINCT {v}) FILTER (WHERE NOT " + _EMPTY + ")",
    "checked": "count(*) FILTER (WHERE {v}='true')",
    "unchecked": "count(*) FILTER (WHERE {v}='false')",
}


def summary_sql(name, field):
    template = _SQL.get(name.casefold())
    return template.format(v=field, n=_NUMBER.format(v=field)) if template else None


class Statistics:
    def __init__(self):
        self.values = []
        self.mode = ""

    def step(self, mode, value):
        if value is not None and math.isfinite(value):
            self.values.append(value)
            self.mode = mode

    def finalize(self):
        if not self.values:
            return None
        return median(self.values) if self.mode == "median" else pstdev(self.values)
