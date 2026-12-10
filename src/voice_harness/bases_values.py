"""Value helpers for saved Base links, covers, and named summaries."""

from dataclasses import dataclass
from datetime import date, datetime, timezone
from functools import lru_cache
import json
import math
import posixpath
import re
from statistics import median, pstdev
from urllib.parse import unquote, urlsplit

from .bases_dates import Duration, parse_date
from .bases_links import LINKS, REFERENCE_TYPES, link_text, target_keys
from .bases_store import NOTE_ROWS
from .contracts import VoiceError
from .local_files import BASES_IMAGE_TYPES, MARKDOWN_TYPES


def decode(value):
    return json.loads(value) if value is not None else None


FILE_FIELDS = ("name", "basename", "path", "file", "folder", "ext", "size", "mtime", "ctime",
               "tags", "links", "backlinks", "embeds", "properties")
BACKLINK_SOURCES = """
    SELECT source FROM note_links
    WHERE root=entry.root AND target=entry.link_path AND source<>entry.path
      AND NOT EXISTS (
          SELECT 1 FROM entries AS twin
          WHERE twin.root=entry.root AND twin.link_path=entry.link_path AND twin.path<>entry.path
      )
    UNION
    SELECT link.source FROM note_links AS link
    WHERE link.root=entry.root AND link.fallback=entry.link_name AND link.fallback<>''
      AND link.source<>entry.path
      AND NOT EXISTS (
          SELECT 1 FROM entries AS exact
          WHERE exact.root=entry.root AND exact.link_path=link.target
      )
      AND NOT EXISTS (
          SELECT 1 FROM entries AS sibling
          WHERE sibling.root=entry.root AND sibling.link_name=entry.link_name AND sibling.path<>entry.path
      )
    ORDER BY source
"""


@dataclass(frozen=True)
class FileValue:
    path: str


@dataclass(frozen=True)
class LinkValue:
    target: str | None
    key: str
    label: "str | DisplayValue"
    fragment: str = ""
    external: bool = False


@dataclass(frozen=True)
class DisplayValue:
    kind: str
    content: object


class Tags(list):
    """Tags have hierarchical membership in addition to list operations."""


def join_text(parts, separator):
    size = 0
    result = []
    for part in parts:
        size += len(part) + (len(separator) if result else 0)
        if size > 65536:
            raise VoiceError("This Bases formula produced too much text.")
        result.append(part)
    return separator.join(result)


def stringify(value):
    if value is None:
        return ""
    if isinstance(value, FileValue):
        return value.path
    if isinstance(value, LinkValue):
        return value.target if value.external else stringify(value.label)
    if isinstance(value, DisplayValue):
        return str(value.content)
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, Duration):
        return f"{value.total_seconds():g}s"
    if isinstance(value, list):
        return join_text(map(stringify, value), ", ")
    if isinstance(value, (bool, dict)):
        return json.dumps(wire(value), ensure_ascii=False)
    if type(value) is float and value.is_integer():
        return str(int(value))
    return str(value)


def wire(value, rich=False, remaining=None, depth=0):
    if remaining is None:
        remaining = [256 * 1024]
    remaining[0] -= len(value) + 2 if isinstance(value, str) else 4
    if remaining[0] < 0 or depth > 64:
        raise VoiceError("This Bases formula produced too much data.")
    if isinstance(value, FileValue):
        if rich:
            return wire(LinkValue(value.path, value.path, posixpath.basename(value.path)), remaining=remaining)
        return value.path
    if isinstance(value, LinkValue):
        kind = "url" if value.external else "note"
        result = {"$link": kind, "target": value.target, "key": value.key, "label": value.label}
        if value.fragment:
            result["fragment"] = value.fragment
        return {key: wire(item, rich, remaining, depth + 1) for key, item in result.items()}
    if isinstance(value, DisplayValue):
        return {"$bases": value.kind, "value": wire(value.content, rich, remaining, depth + 1)}
    if isinstance(value, datetime):
        return value.isoformat(timespec="milliseconds" if value.microsecond % 1000 == 0 else "microseconds").replace(
            "+00:00", "Z")
    if isinstance(value, (date, Duration)):
        return stringify(value)
    if isinstance(value, list):
        return [wire(item, rich, remaining, depth + 1) for item in value]
    if isinstance(value, dict):
        encoded = {wire(key, rich, remaining, depth + 1): wire(item, rich, remaining, depth + 1)
                   for key, item in value.items()}
        if "$bases" in value or "$link" in value:
            return {"$bases": "object", "value": encoded}
        return encoded
    if type(value) is float and not math.isfinite(value):
        return None
    return value if value is None or isinstance(value, (str, bool, int, float)) else None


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
    def __init__(self, db, root, property_types=None):
        self.db = db
        self.root = root
        self.property_types = property_types or {}
        self.ready_fields = set()
        self.resolve = lru_cache(maxsize=2048)(self.resolve)
        self.entry = lru_cache(maxsize=256)(self.entry)
        self.properties = lru_cache(maxsize=256)(self.properties)
        self.outgoing = lru_cache(maxsize=256)(self.outgoing)
        self.backlinks = lru_cache(maxsize=256)(self.backlinks)

    def entry(self, path):
        row = self.db.execute("SELECT * FROM entries WHERE root=? AND path=?", (self.root, path)).fetchone()
        return dict(row) if row is not None else {}

    def require_index(self, column, label):
        if column in self.ready_fields:
            return
        if (not self.db.execute("SELECT 1 FROM pragma_table_info('entries') WHERE name=?", (column,)).fetchone()
                or self.db.execute(f"""SELECT 1 FROM entries WHERE root=? AND {NOTE_ROWS}
                                      AND {column} IS NULL LIMIT 1""", (self.root,)).fetchone()):
            raise VoiceError(f"{label} indexing is pending. Run the harness to finish checking this Bases folder.")
        self.ready_fields.add(column)

    def resolve(self, exact, fallback):
        matches = self.db.execute("""SELECT path FROM entries WHERE root=? AND link_path=? LIMIT 2""",
                                  (self.root, exact)).fetchall()
        if not matches and fallback:
            matches = self.db.execute("""SELECT path FROM entries WHERE root=? AND link_name=? LIMIT 2""",
                                      (self.root, fallback)).fetchall()
        return matches[0][0] if len(matches) == 1 else None

    def properties(self, source):
        entry = self.entry(source)
        if entry.get("ext") not in MARKDOWN_TYPES:
            return {}
        return {name: self.property_value(source, value, self.property_types.get(name), name)
                for name, value in decode(entry["properties"]).items()}

    def property_value(self, source, value, kind=None, name=None):
        if isinstance(value, str):
            date_value = parse_date(value) if kind in (None, "date", "datetime") else None
            if date_value is not None:
                return date_value
            if match := LINKS.fullmatch(value):
                if reference := link_text(match):
                    return self.reference(source, *reference[:3]) or value
            if web_url(value):
                return self.link(source, value)
        if isinstance(value, list):
            if kind == "tags" or name == "tags":
                return Tags(value)
            return [self.property_value(source, item, "text" if kind == "multitext" else None) for item in value]
        if isinstance(value, dict):
            return {key: self.property_value(source, item) for key, item in value.items()}
        return value

    def file_field(self, file, field):
        path = file.path
        if field in ("path", "file"):
            return file if field == "file" else path
        if field == "name":
            return posixpath.basename(path)
        if field == "basename":
            return posixpath.splitext(posixpath.basename(path))[0]
        if field == "ext":
            return posixpath.splitext(path)[1].lower().lstrip(".")
        if field == "folder":
            return posixpath.dirname(path)
        if field == "properties":
            return self.properties(path)
        if field == "backlinks":
            return list(self.backlinks(path))
        if field in ("links", "embeds"):
            return [link for link, embedded in self.outgoing(path) if field == "links" or embedded]
        entry = self.entry(path)
        if field == "tags":
            self.require_index("tags", "Tag")
            return Tags(decode(entry.get("tags")) or ())
        if field in ("mtime", "ctime") and entry:
            return datetime.fromtimestamp(entry[field] // 1_000_000 / 1000, tz=timezone.utc)
        return entry.get(field) if field == "size" else None

    def backlinks(self, path):
        self.require_index("link_digest", "Backlink")
        row = self.db.execute(f"""SELECT (SELECT json_group_array(source) FROM ({BACKLINK_SOURCES}))
                                 FROM entries AS entry WHERE root=? AND path=?""", (self.root, path)).fetchone()
        return tuple(FileValue(source) for source in decode(row[0])) if row else ()

    def outgoing(self, path):
        self.require_index("outgoing", "Link")
        raw = self.entry(path).get("outgoing")
        found = {}
        for target, fragment, label, embedded in decode(raw) or ():
            if link := self.reference(path, target, fragment, label):
                previous = found.get(link.key)
                found[link.key] = (previous[0] if previous else link, bool(embedded or previous and previous[1]))
        return tuple(found.values())

    def reference(self, source, name, fragment="", label=""):
        if name == source or not name and fragment:
            target, key = source, source
        else:
            suffix = posixpath.splitext(name)[1].lower()
            keys = target_keys(source, name, note=suffix not in REFERENCE_TYPES)
            if keys is None:
                return None
            target = self.resolve(*keys)
            key = target or keys[0]
        if fragment:
            key += "#" + fragment
        label = label or posixpath.basename(name or source) + (f"#{fragment}" if fragment else "")
        return LinkValue(target, key, label, fragment)

    def link(self, source, value, display=None):
        if display is not None and not (isinstance(display, DisplayValue) and display.kind == "icon"):
            display = stringify(display)
        if isinstance(value, FileValue):
            return LinkValue(value.path, value.path, display if display is not None else
                             posixpath.basename(value.path))
        if isinstance(value, LinkValue):
            return LinkValue(value.target, value.key, display if display is not None else value.label,
                             value.fragment, value.external)
        raw = value.strip() if isinstance(value, str) else ""
        if not raw:
            return None
        if url := web_url(raw):
            return LinkValue(url, url, display if display is not None else url, external=True)
        if match := LINKS.fullmatch(raw):
            if reference := link_text(match):
                return self.reference(source, reference[0], reference[1],
                                      display if display is not None else reference[2])
        try:
            name, _, fragment = raw.partition("#")
            return self.reference(source, unquote(name, errors="strict"), unquote(fragment, errors="strict"),
                                  display if display is not None else "")
        except UnicodeError:
            return None

    def as_file(self, source, value):
        if isinstance(value, FileValue):
            return value
        link = self.link(source, value)
        return FileValue(link.target) if link and not link.external and link.target else None

    def equal(self, source, left, right):
        if isinstance(left, FileValue) or isinstance(right, FileValue):
            left, right = self.as_file(source, left), self.as_file(source, right)
            return left is not None and left == right
        if isinstance(left, LinkValue) or isinstance(right, LinkValue):
            left, right = self.link(source, left), self.link(source, right)
            return bool(left and right and left.external == right.external
                        and (left.target or left.key) == (right.target or right.key))
        return None

    def cover(self, source, value):
        if isinstance(value, dict):
            if value.get("$bases") == "image" and isinstance(value.get("value"), dict):
                return value["value"]
            if value.get("$link") in ("note", "url"):
                path = value.get("target")
                if value["$link"] == "url":
                    return {"url": path} if isinstance(path, str) and web_url(path) else None
                return self.image_path(path)
        if isinstance(value, DisplayValue) and value.kind == "image":
            return value.content
        if isinstance(value, LinkValue):
            if value.external:
                return {"url": value.target}
            return self.image_path(value.target)
        if isinstance(value, FileValue):
            return self.image_path(value.path)
        if isinstance(value, str) and web_url(value):
            return {"url": value}
        raw = target_text(value)
        if re.fullmatch(r"#(?:[0-9a-f]{3}|[0-9a-f]{6})", raw, re.I):
            return {"color": raw}
        try:
            name = unquote(raw.split("#", 1)[0], errors="strict")
        except UnicodeError:
            return None
        if posixpath.splitext(name)[1].lower() not in BASES_IMAGE_TYPES:
            return None
        if name == source:
            return {"path": source}
        keys = target_keys(source, name, note=False)
        path = self.resolve(*keys) if keys else None
        return self.image_path(path)

    @staticmethod
    def image_path(path):
        if isinstance(path, str) and posixpath.splitext(path)[1].lower() in BASES_IMAGE_TYPES:
            return {"path": path}
        return None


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
