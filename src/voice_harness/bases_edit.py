"""Discover indexed properties and update Bases source files from Monitor."""

from codecs import BOM_UTF8
from datetime import date, datetime
from hashlib import sha256
from io import BytesIO
import json
import math
import re
import sqlite3
from time import monotonic

from .bases_query import _definition, _views, column_width, property_reference, table
from .bases_store import NOTE_ROWS
from .bases_values import FILE_FIELDS
from .bases_yaml import YAML_LIMIT, frontmatter_source, loader, mapping, property_types
from .contracts import VoiceError
from .local_file_updates import DocumentChanged, document_lock, replace_document_bytes
from .local_files import MARKDOWN_TYPES, document_bytes


PROPERTY_SCAN = f"""FROM entries AS entry, json_each(entry.properties) AS prop
                    WHERE entry.root=:root AND {NOTE_ROWS} AND entry.error IS NULL"""
KEY_PATTERN = re.compile(r"[\x00-\x1f\x7f]")
ISO_DATE = re.compile(r"\d{4}-\d{2}-\d{2}\Z")
ISO_DATETIME = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2}(?:\.\d{1,6})?)?(?:Z|[+-]\d{2}:\d{2})?\Z")
NUMBER = re.compile(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?\Z")


def _key(value):
    if not isinstance(value, str) or not value.strip() or len(value) > 2048 or KEY_PATTERN.search(value):
        raise VoiceError("Choose a supported note property.")
    return value


def _scan(store, root, statement, params, rank=None):
    with store.connect() as db:
        deadline = monotonic() + 4
        db.set_progress_handler(lambda: monotonic() > deadline, 2000)
        if rank:
            db.create_function("suggestion_rank", 1, rank, deterministic=True)
        try:
            return db.execute(statement, dict(params, root=root)).fetchall()
        except sqlite3.OperationalError as exc:
            if getattr(exc, "sqlite_errorcode", None) == sqlite3.SQLITE_INTERRUPT:
                raise VoiceError("Looking up indexed properties took too long.") from None
            raise


def properties(store, root, base, view):
    definition, _ = _definition(store, root, base)
    spec = table(definition, view)
    labels = definition.get("properties", {})
    options = dict(zip(spec.columns, spec.labels))
    displayed = {property_reference(prop) for prop in spec.columns}
    keys = [("note", row[0]) for row in _scan(store, root, f"SELECT DISTINCT prop.key {PROPERTY_SCAN}", {})]
    keys.extend(("file", name) for name in FILE_FIELDS)
    keys.extend(("formula", name) for name in definition.get("formulas", {}))
    for prop in labels:
        _, namespace, name = property_reference(prop)
        if namespace == "note":
            keys.append((namespace, name))
    for namespace, name in keys:
        prop = f"{namespace}.{name}"
        if (len(prop) <= 2048 and name.strip() and not KEY_PATTERN.search(name)
                and ("property", namespace, name) not in displayed):
            meta = labels.get(prop, labels.get(name, {}) if namespace == "note" else {})
            label = meta.get("displayName") if isinstance(meta, dict) else None
            options.setdefault(prop, label if isinstance(label, str) else name if namespace == "note" else prop)
    return {"properties": [{"property": prop, "label": label} for prop, label in
                           sorted(options.items(), key=lambda item: (item[1].casefold(), item[0]))]}


def _flow(value):
    if isinstance(value, datetime):
        return value.isoformat(sep=" ")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, list):
        return "[" + ", ".join(map(_flow, value)) + "]"
    if isinstance(value, dict):
        return "{" + ", ".join(f"{_flow(key)}: {_flow(item)}" for key, item in value.items()) + "}"
    if type(value) is float:
        mantissa, exponent, power = repr(value).partition("e")
        return mantissa + (".0" if "." not in mantissa else "") + exponent + power
    text = json.dumps(value, ensure_ascii=False, allow_nan=False)
    return re.sub(r"[\x7f-\x9f\u2028\u2029\ufffe\uffff]", lambda match: f"\\u{ord(match[0]):04x}", text)


def _source(data, label):
    parsed = mapping(data, label)
    source = data.decode("utf-8-sig")
    yaml, safe_loader = loader()
    return source, parsed, yaml.compose(source, Loader=safe_loader)


def _member(node, key):
    if node is not None and node.tag == "tag:yaml.org,2002:map":
        return next(((name, value) for name, value in node.value if name.value == key), (None, None))
    return None, None


def _content_end(node):
    if hasattr(node, "flow_style") and not node.flow_style and node.value:
        child = node.value[-1]
        return _content_end(child[-1] if isinstance(child, tuple) else child)
    return node.end_mark.index


def _patch_yaml(source, node, key, value, newline):
    """Replace one value span or insert a member, preserving the surrounding source."""
    formatted = _flow(value)
    name, previous = _member(node, key)
    if previous is not None:
        start, end = previous.start_mark.index, _content_end(previous)
        if start == end:
            formatted = " " + formatted
        elif hasattr(previous, "flow_style") and not previous.flow_style and (
                previous.start_mark.column <= name.start_mark.column):
            formatted = " " * (name.start_mark.column + 2 - previous.start_mark.column) + formatted
        if source[start:end].endswith(("\r", "\n")):
            formatted += newline
        return source[:start] + formatted + source[end:]

    member = f"{_flow(key)}: {formatted}"
    if node is None:
        separator = "" if not source or source.endswith(("\r", "\n")) else newline
        return source + separator + member + newline
    if node.tag != "tag:yaml.org,2002:map":
        start, end = node.start_mark.index, node.end_mark.index
        return source[:start] + "{" + member + "}" + source[end:]
    if node.flow_style:
        index = _content_end(node.value[-1][1]) if node.value else node.start_mark.index + 1
        prefix = ", " if node.value else ""
        return source[:index] + prefix + member + source[index:]
    end = _content_end(node)
    indent = " " * node.value[0][0].start_mark.column
    if source[:end].endswith(("\r", "\n")):
        return source[:end] + indent + member + newline + source[end:]
    line = source.find("\n", end)
    if line == -1:
        return source + newline + indent + member + newline
    return source[:line + 1] + indent + member + newline + source[line + 1:]


def _newline(source):
    match = re.search(r"\r\n|\n", source)
    return match[0] if match else "\n"


def change_layout(store, root, base, view, request):
    directory, parts, path = store.entry_path(root, base, {".base"})
    with document_lock(path):
        raw = document_bytes(path)
        revision = sha256(raw).hexdigest()
        if revision != request.get("revision"):
            raise DocumentChanged
        source, definition, node = _source(raw, "Base definition")
        spec = table(definition, view)
        if spec.layout["type"] != "table":
            raise VoiceError("Column controls apply to table views.")
        views = _views(definition)
        settings = views[view]
        width_key = None
        if "order" in request:
            key, value = "order", request["order"]
            if not isinstance(value, list):
                raise VoiceError("Choose a column order.")
        else:
            key = "columnSize"
            prop = request.get("property")
            width = request.get("width")
            if prop not in spec.columns or type(width) is not int or column_width(width) != width:
                raise VoiceError("Choose a valid width for a visible column.")
            sizes = settings.get(key)
            value = sizes.copy() if isinstance(sizes, dict) else {}
            width_key = next((name for name in reversed(value) if name.strip()
                              and property_reference(name) == property_reference(prop)), prop)
            value[width_key] = width
        settings[key] = value
        newline = _newline(source)
        _, views_node = _member(node, "views")
        if views_node is None:
            updated = _patch_yaml(source, node, "views", views, newline)
            definition["views"] = views
        else:
            view_node = views_node.value[view]
            _, size_node = _member(view_node, key)
            if width_key and size_node is not None and size_node.tag == "tag:yaml.org,2002:map":
                updated = _patch_yaml(source, size_node, width_key, width, newline)
            else:
                updated = _patch_yaml(source, view_node, key, value, newline)
        data = (BOM_UTF8 if raw.startswith(BOM_UTF8) else b"") + updated.encode("utf-8")
        if len(data) > YAML_LIMIT:
            raise VoiceError("A .base definition must fit within 64 KiB.")
        parsed = mapping(data, "Base definition")
        if parsed != definition:
            raise VoiceError("Could not preserve the surrounding Base definition.")
        table(parsed, view)
        if data != raw:
            revision = replace_document_bytes((directory, parts), revision, data)
        return {"revision": revision}


def _kind(node, value):
    if value is None:
        return None
    if node.tag == "tag:yaml.org,2002:timestamp":
        return "date" if ISO_DATE.fullmatch(value) else "datetime"
    if isinstance(value, list) and any(item.tag == "tag:yaml.org,2002:timestamp" for item in node.value):
        return None
    return {str: "text", bool: "checkbox", int: "number", float: "number", list: "list"}.get(type(value))


def _indexed_kind(store, root, name):
    rows = _scan(store, root, f"""SELECT prop.type, prop.value {PROPERTY_SCAN}
        AND prop.key=:key AND prop.type<>'null' LIMIT 1""", {"key": name})
    if rows:
        kind, value = rows[0]
        if kind == "text":
            if ISO_DATE.fullmatch(value):
                return "date"
            if ISO_DATETIME.fullmatch(value):
                return "datetime"
        return {"true": "checkbox", "false": "checkbox", "integer": "number", "real": "number",
                "array": "list"}.get(kind, "text")
    return "text"


def _note(raw, name):
    stream = BytesIO(raw)
    frontmatter = frontmatter_source(stream)
    source, parsed, node = _source(frontmatter, "Frontmatter")
    _, field = _member(node, name)
    value = parsed.get(name)
    return stream.tell(), frontmatter, source, parsed, node, value, _kind(field, value)


def _property_revision(parsed, name, value, kind):
    return sha256(_flow([name in parsed, kind, value]).encode("utf-8")).hexdigest()


def _editable_list(value):
    return isinstance(value, list) and all(
        type(item) in (str, bool) or (type(item) is int and abs(item) < 2**53)
        or (type(item) is float and math.isfinite(item)) for item in value)


def _edit_kind(store, root, directory, name, value, kind):
    if value is not None:
        if kind is None or (kind == "list" and not _editable_list(value)):
            raise VoiceError("Open the note in the editor to change this property.")
        return kind
    if name in ("tags", "aliases", "cssclasses"):
        return "list"
    configured = property_types(directory).get(name)
    return {"text": "text", "multitext": "list", "list": "list", "number": "number",
            "checkbox": "checkbox", "date": "date", "datetime": "datetime", "tags": "list"}.get(
                configured) or _indexed_kind(store, root, name)


def note_property(store, root, relative, name):
    name = _key(name)
    directory, _, path = store.entry_path(root, relative, MARKDOWN_TYPES)
    _, _, _, parsed, _, value, kind = _note(document_bytes(path), name)
    kind = _edit_kind(store, root, directory, name, value, kind)
    return {"kind": kind, "value": str(value) if kind == "number" and value is not None else value,
            "revision": _property_revision(parsed, name, value, kind)}


def _typed_value(kind, value):
    if value is None:
        return None
    if kind == "text" and isinstance(value, str):
        return value
    if kind == "checkbox" and type(value) is bool:
        return value
    if kind == "number" and (type(value) is int or (type(value) is float and math.isfinite(value))):
        return value
    if kind == "list" and _editable_list(value):
        return value
    if isinstance(value, str):
        try:
            if kind == "number" and NUMBER.fullmatch(value):
                number = float(value) if any(char in value for char in ".eE") else int(value)
                if type(number) is int or math.isfinite(number):
                    return number
            if kind == "date" and ISO_DATE.fullmatch(value):
                return date.fromisoformat(value)
            if kind == "datetime" and ISO_DATETIME.fullmatch(value):
                return datetime.fromisoformat(value)
        except ValueError:
            pass
    raise VoiceError("Enter a value that matches this property type.")


def change_note_property(store, root, relative, name, request, readonly):
    name = _key(name)
    directory, parts, path = store.entry_path(root, relative, MARKDOWN_TYPES)
    if readonly is not None and path.is_relative_to(readonly):
        raise VoiceError("Edit the brief or add a progress note in Tasks.")
    with document_lock(path):
        raw = document_bytes(path)
        end, frontmatter, source, parsed, node, old_value, kind = _note(raw, name)
        kind = _edit_kind(store, root, directory, name, old_value, kind)
        if request.get("revision") != _property_revision(parsed, name, old_value, kind):
            raise DocumentChanged
        value = _typed_value(kind, request["value"])
        if _flow(old_value) == _flow(value) or (isinstance(value, date) and value.isoformat() == old_value):
            return {"value": old_value}
        first_line = raw[:raw.find(b"\n") + 1]
        newline = "\r\n" if first_line.endswith(b"\r\n") else "\n"
        header_bytes = first_line
        if not end:
            header_bytes = (BOM_UTF8 if raw.startswith(BOM_UTF8) else b"") + b"---" + newline.encode()
        closing = raw[len(header_bytes) + len(frontmatter):end] if end else b"---" + newline.encode()
        body = raw[end:] if end else raw.removeprefix(BOM_UTF8)
        updated = _patch_yaml(source, node, name, value, newline).encode("utf-8")
        if frontmatter.startswith(BOM_UTF8):
            updated = BOM_UTF8 + updated
        if len(updated) > YAML_LIMIT:
            raise VoiceError("Frontmatter must fit within 64 KiB.")
        result = mapping(updated, "Frontmatter")
        parsed[name] = value.isoformat() if isinstance(value, date) else value
        if result != parsed:
            raise VoiceError("Could not preserve the surrounding frontmatter.")
        data = header_bytes + updated + closing + body
        if data != raw:
            replace_document_bytes((directory, parts), sha256(raw).hexdigest(), data)
        return {"value": result[name]}


def suggestions(store, root, name, kind, search):
    name = _key(name)
    if (kind not in ("text", "number", "list") or not isinstance(search, str) or len(search) > 2048
            or root not in store.roots()):
        raise VoiceError("Choose a property in an approved Bases folder.")
    search = search.strip().casefold()

    def rank(value):
        text = str(value).casefold()
        if text == search:
            return 0
        if text.startswith(search):
            return 1
        if search in text:
            return 2
        index = 0
        for char in search:
            index = text.find(char, index) + 1
            if not index:
                return None
        return 3 + index

    if kind == "list":
        values = """SELECT item.type, item.value
                    FROM property_values AS prop, json_each(CASE WHEN prop.type='array' THEN prop.value END) AS item
                    WHERE item.type IN ('text', 'integer', 'real')"""
    else:
        types = "'text'" if kind == "text" else "'integer', 'real'"
        values = f"SELECT type, value FROM property_values WHERE type IN ({types})"
    output = "CAST(value AS TEXT)" if kind == "number" else "value"
    rows = _scan(store, root, f"""WITH property_values AS (
        SELECT prop.type, prop.value {PROPERTY_SCAN} AND prop.key=:key
    ), matching AS (
        SELECT type, value, suggestion_rank(value) AS rank FROM ({values})
    )
    SELECT {output} FROM matching WHERE rank IS NOT NULL AND value<>'' GROUP BY type, value
    ORDER BY rank, count(*) DESC, value COLLATE NOCASE, value LIMIT 30""", {"key": name}, rank)
    return {"values": [row[0] for row in rows]}
