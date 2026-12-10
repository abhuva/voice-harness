"""Discover indexed properties and update Bases source files from Monitor."""

from codecs import BOM_UTF8
from datetime import date, datetime
from hashlib import sha256
from io import BytesIO
import json
import math
import os
from pathlib import Path
import posixpath
import re
import sqlite3
from tempfile import NamedTemporaryFile
from time import monotonic

from .bases_expression import expression
from .bases_functions import equal
from .bases_links import REFERENCE_TYPES, target_keys
from .bases_query import VIEW_SETTINGS, VIEW_TYPES, _definition, _views, column_width, property_reference, table, view_index
from .bases_store import NOTE_ROWS
from .bases_values import FILE_FIELDS, ViewValues
from .bases_yaml import YAML_LIMIT, frontmatter_source, loader, mapping, property_types
from .contracts import VoiceError
from .local_file_updates import DocumentChanged, document_lock, replace_document_bytes
from .local_files import MARKDOWN_TYPES, document_bytes, local_path, valid_filename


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


def _remove_yaml(source, node, key):
    members = node.value
    index = next(index for index, (member, _) in enumerate(members) if member.value == key)
    member, value = members[index]
    start, end = member.start_mark.index, _content_end(value)
    if node.flow_style:
        if index + 1 < len(members):
            end = members[index + 1][0].start_mark.index
        elif index > 0:
            start = _content_end(members[index - 1][1])
        else:
            end = node.end_mark.index - 1
    else:
        start = source.rfind("\n", 0, start) + 1
        if end == start or source[end - 1] != "\n":
            line_end = source.find("\n", end)
            end = len(source) if line_end < 0 else line_end + 1
    return source[:start] + source[end:]


def _newline(source):
    match = re.search(r"\r\n|\n", source)
    return match[0] if match else "\n"


def change_layout(store, root, base, view, request, readonly=None):
    directory, parts, path = store.entry_path(root, base, {".base"})
    _writable(path, readonly)
    with document_lock(path):
        raw = document_bytes(path)
        revision = sha256(raw).hexdigest()
        if revision != request.get("revision"):
            raise DocumentChanged
        source, definition, node = _source(raw, "Base definition")
        spec = table(definition, view)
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
            if (spec.layout["type"] != "table" or prop not in spec.columns
                    or type(width) is not int or column_width(width) != width):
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


def configuration(store, root, base):
    definition, revision = _definition(store, root, base)
    return {"definition": {**definition, "views": _views(definition)}, "revision": revision}


def document_context(store, path):
    candidates = [(len(directory.parts), root, path.relative_to(directory).as_posix())
                  for root, directory in store.roots().items() if path.is_relative_to(directory)]
    if not candidates:
        raise VoiceError("Approve this note's folder in Bases to load its embedded views.")
    _, root, relative = max(candidates)
    store.entry_path(root, relative, MARKDOWN_TYPES | {".canvas"})
    return root, relative


def embedded_base(store, root, context, destination):
    if not isinstance(destination, str) or len(destination) > 2048:
        raise VoiceError("Use a local .base path or name.")
    name, _, view = destination.partition("#")
    if not name.lower().endswith(".base") or not (keys := target_keys(context, name, note=False)):
        raise VoiceError("Use a local .base path or name.")
    with store.connect() as db:
        relative = ViewValues(db, root).resolve(*keys)
    if not relative:
        raise VoiceError("The embedded Base is missing or still being indexed.")
    return relative, view or 0


def _edit_text(source, key, value):
    _, _, node = _source(source.encode("utf-8"), "Base definition")
    return _patch_yaml(source, node, key, value, _newline(source))


def _saved_group(value):
    if isinstance(value, dict) and value.get("$link") == "note" and isinstance(value.get("key"), str):
        return "[[/" + value["key"].lstrip("/") + "]]"
    if isinstance(value, dict) and value.get("$link") == "url" and isinstance(value.get("target"), str):
        return value["target"]
    if isinstance(value, list):
        return [_saved_group(item) for item in value]
    return value


def change_configuration(store, root, base, request, readonly=None):
    directory, parts, path = store.entry_path(root, base, {".base"})
    _writable(path, readonly)
    with document_lock(path):
        raw = document_bytes(path)
        revision = sha256(raw).hexdigest()
        if revision != request.get("revision"):
            raise DocumentChanged
        source, definition, node = _source(raw, "Base definition")
        views = _views(definition)
        action = request.get("operation")
        view = view_index(views, request.get("view", 0))
        if action == "sections":
            sections = request.get("sections")
            if not isinstance(sections, dict) or sections.keys() - {"filters", "formulas", "properties", "summaries"}:
                raise VoiceError("Choose Base filters, formulas, properties, or summaries to edit.")
            for key, value in sections.items():
                if key == "filters" and value is None:
                    value = {"and": []}
                source = _edit_text(source, key, value)
                definition[key] = value
        elif action == "settings":
            changes = request.get("settings")
            if not isinstance(changes, dict) or changes.keys() - VIEW_SETTINGS:
                raise VoiceError("Choose supported view settings.")
            if isinstance(changes.get("groupOrder"), list):
                changes = {**changes, "groupOrder": [_saved_group(item) for item in changes["groupOrder"]]}
            current = views[view]
            _, views_node = _member(node, "views")
            if views_node and all(value is not None for value in changes.values()):
                for key, value in changes.items():
                    _, _, node = _source(source.encode("utf-8"), "Base definition")
                    _, views_node = _member(node, "views")
                    source = _patch_yaml(source, views_node.value[view], key, value, _newline(source))
                    current[key] = value
            else:
                views[view] = {key: value for key, value in (current | changes).items() if value is not None}
                source = _edit_text(source, "views", views)
            definition["views"] = views
        elif action in ("add", "duplicate", "remove", "move"):
            if action in ("add", "duplicate"):
                name = _key(request.get("name")).strip()
                kind = request.get("type", "table")
                if kind not in VIEW_TYPES or any(item.get("name", "Table") == name for item in views):
                    raise VoiceError("Choose a supported view type and an unused name.")
                view, template = len(views), views[view] if action == "duplicate" else {"type": kind}
                views.append({**template, "name": name})
            elif action == "remove":
                if len(views) < 2:
                    raise VoiceError("Keep at least one view in the Base.")
                views.pop(view)
                view = min(view, len(views) - 1)
            else:
                to = view_index(views, request.get("to"))
                views.insert(to, views.pop(view))
                view = to
            definition["views"] = views
            source = _edit_text(source, "views", views)
        else:
            raise VoiceError("Choose a Base configuration operation.")
        data = (BOM_UTF8 if raw.startswith(BOM_UTF8) else b"") + source.encode("utf-8")
        if len(data) > YAML_LIMIT:
            raise VoiceError("A .base definition must fit within 64 KiB.")
        if mapping(data, "Base definition") != definition:
            raise VoiceError("Could not preserve the surrounding Base definition.")
        if action == "settings" and "name" in changes:
            names = [item.get("name", "Table") for item in views]
            if (not isinstance(names[view], str) or not names[view].strip()
                    or names[view] in names[:view] + names[view + 1:]):
                raise VoiceError("Choose an unused view name.")
        indexes = range(len(views)) if action == "sections" else (view,)
        for index in indexes:
            spec = table(definition, index)
            if action == "sections":
                for name in definition.get("formulas", {}):
                    spec.compiler.language.formula(name)
                for value in definition.get("summaries", {}).values():
                    spec.compiler.slot(expression(value))
        if data != raw:
            revision = replace_document_bytes((directory, parts), revision, data)
        return {"revision": revision, "view": view}


def _writable(path, readonly):
    if readonly is not None and path.is_relative_to(readonly):
        raise VoiceError("Edit the brief or add a progress note in Tasks.")


def _target(store, root, relative, suffixes, readonly):
    directory, parts = store.scoped_entry(root, relative, suffixes)
    parent = local_path(directory, parts[:-1])
    target = parent / valid_filename(parts[-1])
    _writable(target, readonly)
    return target


def _create(path, data):
    temporary = None
    try:
        with document_lock(path):
            with NamedTemporaryFile(dir=path.parent, prefix=".monitor-edit-", suffix=".tmp", delete=False) as file:
                temporary = Path(file.name)
                file.write(data)
                file.flush()
                os.fsync(file.fileno())
            if os.name == "nt":
                temporary.rename(path)
            else:
                os.link(temporary, path)
    except FileExistsError:
        raise VoiceError("A file already exists at that path.") from None
    except OSError:
        raise VoiceError("Could not create the file in the approved folder.") from None
    finally:
        if temporary is not None:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass


def create_base(store, root, relative, readonly=None):
    target = _target(store, root, relative, {".base"}, readonly)
    _create(target, b"views:\n  - type: table\n    name: Table\n    order: [file.name]\n")
    return {"path": relative}


def _default_properties(filters, properties):
    """Extract editable defaults from the clauses that every matching note must satisfy."""
    folder = None
    for item in filters:
        if isinstance(item, dict):
            folder = _default_properties(item.get("and", []), properties) or folder
        else:
            node = expression(item)
            if node[:3] == ("method", ("name", "file"), "inFolder") and len(node[3]) == 1:
                argument = node[3][0]
                if argument[0] == "value" and isinstance(argument[1], str):
                    folder = argument[1].strip("/")
            if node[:3] == ("method", ("name", "file"), "hasTag") and node[3]:
                tag = node[3][0]
                if tag[0] == "value" and isinstance(tag[1], str):
                    tags = properties.setdefault("tags", [])
                    if isinstance(tags, list) and tag[1].lstrip("#") not in tags:
                        tags.append(tag[1].lstrip("#"))
            if node[:2] != ("binary", "=="):
                continue
            prop, value = node[2:]
            if prop[0] == "value":
                prop, value = value, prop
            if prop[0] == "name":
                prop = ("property", "note", prop[1])
            if prop[:2] == ("property", "note") and value[0] == "value":
                properties[prop[2]] = value[1]
    return folder


def create_note(store, root, base, request, readonly=None):
    definition, revision = _definition(store, root, base)
    if revision != request.get("revision"):
        raise DocumentChanged
    spec = table(definition, request.get("view", 0))
    view = _views(definition)[spec.view]
    props = {}
    filters = [item["filters"] for item in (definition, view) if "filters" in item]
    folder = _default_properties(filters, props)
    if "group" in request:
        _, namespace, name = property_reference(spec.group_property)
        group = _saved_group(request["group"])
        if namespace == "file" and name == "folder":
            folder = group
        elif namespace == "note":
            props[name] = group
        else:
            raise VoiceError("Choose an editable grouping property to create notes in a group.")
    if not isinstance(folder, str) and folder is not None:
        raise VoiceError("Choose a folder for the new note.")
    name = valid_filename(request.get("name"))
    if not name.lower().endswith(".md"):
        name += ".md"
    relative = posixpath.join(folder if folder is not None else posixpath.dirname(base), name)
    target = _target(store, root, relative, MARKDOWN_TYPES, readonly)
    data = "".join(f"{_flow(key)}: {_flow(value)}\n" for key, value in props.items() if value is not None).encode("utf-8")
    if len(data) > YAML_LIMIT:
        raise VoiceError("Frontmatter must fit within 64 KiB.")
    _create(target, b"---\n" + data + b"---\n" if data else b"")
    return {"path": relative}


def move_card(store, root, base, request, readonly=None):
    definition, revision = _definition(store, root, base)
    if revision != request.get("revision"):
        raise DocumentChanged
    spec = table(definition, request.get("view", 0))
    if spec.layout["type"] != "kanban" or not spec.group_property:
        raise VoiceError("Choose a grouped Kanban view.")
    _, namespace, name = property_reference(spec.group_property)
    relative = request.get("path")
    if namespace == "file" and name == "folder":
        suffixes = REFERENCE_TYPES
    elif namespace == "note":
        suffixes = MARKDOWN_TYPES
    else:
        raise VoiceError("Choose an editable grouping property to move cards.")
    _, _, path = store.entry_path(root, relative, suffixes)
    _writable(path, readonly)
    old, new = request.get("from"), request.get("to")
    if namespace == "note":
        prop = note_property(store, root, relative, name)
        if isinstance(old, (dict, list)):
            with store.connect() as db:
                values = ViewValues(db, root)
                previous = values.property_value(relative, prop["value"])
                expected = values.property_value(relative, _saved_group(old))
                same = equal(values, relative, previous, expected)
        else:
            same = prop["value"] == old or prop["kind"] == "number" and prop["value"] == str(old)
        if not same:
            raise DocumentChanged
        change_note_property(store, root, relative, name, {**prop, "value": _saved_group(new)}, readonly)
        return {"path": relative}
    if namespace != "file" or name != "folder" or not isinstance(new, str):
        raise VoiceError("Choose an editable grouping property to move cards.")
    if old != posixpath.dirname(relative):
        raise DocumentChanged
    destination = posixpath.join(new, path.name)
    target = _target(store, root, destination, suffixes, readonly)
    if target == path:
        return {"path": relative}
    with document_lock(path), document_lock(target):
        try:
            if os.name == "nt":
                path.rename(target)
            else:
                os.link(path, target)
                try:
                    path.unlink()
                except OSError:
                    target.unlink()
                    raise
        except OSError:
            raise VoiceError("Could not move the note. Check that the destination does not already exist.") from None
    return {"path": destination}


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
        present = name in parsed
        remove = request.get("remove") is True
        value = _typed_value(kind, request["value"])
        before = {"previous": old_value, "previouslyPresent": present}
        if (remove and not present or not remove
                and (_flow(old_value) == _flow(value) or isinstance(value, date) and value.isoformat() == old_value)):
            return {"value": old_value, "revision": request["revision"], "present": present, **before}
        first_line = raw[:raw.find(b"\n") + 1]
        newline = "\r\n" if first_line.endswith(b"\r\n") else "\n"
        header_bytes = first_line
        if not end:
            header_bytes = (BOM_UTF8 if raw.startswith(BOM_UTF8) else b"") + b"---" + newline.encode()
        closing = raw[len(header_bytes) + len(frontmatter):end] if end else b"---" + newline.encode()
        body = raw[end:] if end else raw.removeprefix(BOM_UTF8)
        updated_text = _remove_yaml(source, node, name) if remove else _patch_yaml(source, node, name, value, newline)
        updated = updated_text.encode("utf-8")
        if frontmatter.startswith(BOM_UTF8):
            updated = BOM_UTF8 + updated
        if len(updated) > YAML_LIMIT:
            raise VoiceError("Frontmatter must fit within 64 KiB.")
        result = mapping(updated, "Frontmatter")
        if remove:
            parsed.pop(name)
        else:
            parsed[name] = value.isoformat() if isinstance(value, date) else value
        if result != parsed:
            raise VoiceError("Could not preserve the surrounding frontmatter.")
        current = result.get(name)
        next_kind = kind if current is not None else _edit_kind(store, root, directory, name, None, None)
        data = header_bytes + updated + closing + body
        if data != raw:
            replace_document_bytes((directory, parts), sha256(raw).hexdigest(), data)
        return {"value": current, "revision": _property_revision(result, name, current, next_kind),
                "present": name in result, **before}


def _clipboard_value(kind, text):
    if not isinstance(text, str):
        raise VoiceError("Clipboard cells must contain text.")
    if not text:
        return None
    if kind == "checkbox":
        if text.strip().casefold() not in ("true", "false"):
            raise VoiceError("A checkbox clipboard value must be true or false.")
        return text.strip().casefold() == "true"
    if kind == "list":
        if text.startswith("["):
            try:
                return json.loads(text)
            except ValueError:
                raise VoiceError("Paste list values as a JSON list or one entry per line.") from None
        return text.splitlines()
    return text if kind == "text" else text.strip()


def change_cells(store, root, edits, readonly=None):
    if not isinstance(edits, list) or not 1 <= len(edits) <= 256:
        raise VoiceError("Choose up to 256 editable cells.")
    prepared = {}
    for edit in edits:
        if not isinstance(edit, dict):
            raise VoiceError("Choose a note property to edit.")
        path, prop = edit.get("path"), _key(edit.get("property"))
        _, _, file = store.entry_path(root, path, MARKDOWN_TYPES)
        _writable(file, readonly)
        current = note_property(store, root, path, prop)
        if "revision" in edit and current["revision"] != edit["revision"]:
            raise DocumentChanged
        if (path, prop) in prepared:
            raise VoiceError("Choose each cell only once.")
        value = _clipboard_value(current["kind"], edit["text"]) if "text" in edit else edit.get("value")
        _typed_value(current["kind"], value)
        prepared[path, prop] = {**current, "value": value, "remove": edit.get("remove") is True}
    applied = []
    for (path, prop), edit in prepared.items():
        try:
            result = change_note_property(store, root, path, prop, edit, readonly)
        except VoiceError as exc:
            if not applied:
                raise
            return {"applied": applied, "error": str(exc)}
        applied.append({"path": path, "property": prop, **result})
    return {"applied": applied}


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
