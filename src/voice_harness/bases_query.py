"""Validate the supported .base language and execute paged, read-only queries."""

from dataclasses import dataclass
from datetime import datetime
from functools import lru_cache
from hashlib import sha256
import json
import math
from pathlib import Path
import re
from secrets import token_hex
import sqlite3
from time import monotonic

from .bases_evaluator import Evaluation, FormulaLanguage
from .bases_expression import expression, property_reference
from .bases_functions import RegexValue, order_key, truth
from .bases_store import NOTE_ROWS
from .bases_values import Statistics, ViewValues, decode as _decode, summary_sql, wire
from .bases_yaml import base_source, mapping, property_types
from .contracts import VoiceError
from .local_files import MARKDOWN_TYPES, RASTER_TYPES, local_file


PAGE_SIZE = 50
MAX_COLUMNS = 32
_SIMPLE_FIELDS = {"name": "name", "path": "path", "folder": "folder", "ext": "substr(ext, 2)", "size": "size"}
_GALLERY_ROWS = NOTE_ROWS + " OR ext IN (" + ", ".join(f"'{ext}'" for ext in sorted(RASTER_TYPES)) + ")"


def _json(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


class Compiler:
    """Keep row selection in SQLite and bind only validated expression trees."""

    def __init__(self, formulas):
        self.params = {}
        self.language = FormulaLanguage(formulas)
        self.nodes = []
        self.slots = {}

    def bind(self, value):
        key = f"v{len(self.params)}"
        self.params[key] = value
        return f":{key}"

    def slot(self, node):
        key = _json(node)
        if key not in self.slots:
            self.language.validate(node)
            self.slots[key] = str(len(self.nodes))
            self.nodes.append(node)
        return self.slots[key]

    def folder_predicate(self, node):
        if node[:2] != ("method", ("name", "file")) or node[2] != "inFolder":
            return None
        args = node[3]
        if len(args) == 1 and args[0][0] == "value" and isinstance(args[0][1], str):
            folder = args[0][1].strip("/")
            if not folder:
                return "1"
            exact, start, end = (self.bind(value) for value in (folder, folder + "/", folder + "0"))
            return f"(folder={exact} OR (folder>={start} AND folder<{end}))"
        return None

    def compile(self, node, *, sort=False):
        if node[0] == "property" and node[1] == "file" and node[2] in _SIMPLE_FIELDS:
            field = _SIMPLE_FIELDS[node[2]]
            return field if sort else f"json_quote({field})"
        function = "base_sort" if sort else "base_value"
        return f"{function}({self.slot(node)}, path)"

    def condition(self, filters, depth=0):
        if depth > 16:
            raise VoiceError("Bases filter groups can nest up to 16 levels.")
        if isinstance(filters, str):
            node = expression(filters)
            if sql := self.folder_predicate(node):
                return sql
            return f"base_test({self.slot(node)}, path)"
        if isinstance(filters, dict) and len(filters) == 1:
            key, values = next(iter(filters.items()))
            if key in ("and", "or", "not") and isinstance(values, list) and 1 <= len(values) <= 64:
                children = [self.condition(value, depth + 1) for value in values]
                result = (" AND " if key == "and" else " OR ").join(children)
                return f"({'NOT ' if key == 'not' else ''}({result}))"
        raise VoiceError("Use a Bases expression or an and, or, or not filter group.")

    def column(self, node):
        if node[0] != "property":
            raise VoiceError("Choose a note, file or formula property for the column.")
        return self.compile(node)


def _mapping(value, label, keys=None):
    if not isinstance(value, dict):
        raise VoiceError(f"{label} must be a YAML mapping.")
    if keys is not None and (extra := value.keys() - keys):
        raise VoiceError(f"Unsupported {label.lower()} field {sorted(extra)[0]!r}.")
    return value


@dataclass(frozen=True)
class Table:
    names: list
    view: int
    columns: list
    labels: list
    fields: list
    where: str
    order: str
    limit: int | None
    params: dict
    compiler: Compiler
    layout: dict
    group: str | None
    summaries: list
    image: str | None
    attachments: bool


def _views(definition):
    views = definition.get("views", [{"type": "table", "name": "Table"}])
    if (not isinstance(views, list) or not 1 <= len(views) <= 50
            or any(not isinstance(item, dict) or not isinstance(item.get("name", "Table"), str) for item in views)):
        raise VoiceError("Use one or more named views in a YAML list.")
    return views


def _definition(store, root, base):
    directory, parts = store.scoped_entry(root, base, {".base"})
    try:
        path = local_file(directory, parts)
        stream = path.open("rb")
    except (OSError, VoiceError):
        with store.connect() as db:
            saved = db.execute("""SELECT entries.properties, entries.error FROM entries
                                  WHERE root=? AND path=? AND ext='.base'""", (root, base)).fetchone()
        if saved is not None:
            if saved["error"]:
                raise VoiceError(saved["error"]) from None
            return _decode(saved["properties"]), None
        raise VoiceError("The .base file is unavailable.") from None
    try:
        with stream:
            source = base_source(stream)
            return mapping(source, "Base definition"), sha256(source).hexdigest()
    except OSError:
        raise VoiceError("The .base file is unavailable.") from None


def list_views(store, root, base):
    definition, _ = _definition(store, root, base)
    return [view.get("name", "Table") for view in _views(definition)]


def column_width(value):
    return min(2000, max(48, round(value))) if type(value) in (float, int) else None


def table(definition, view=0, sort=None):
    _mapping(definition, "Base", {"filters", "formulas", "properties", "views", "summaries"})
    formulas = _mapping(definition.get("formulas", {}), "Formulas")
    if len(formulas) > 24:
        raise VoiceError("A base can define up to 24 formulas.")
    compiler = Compiler(formulas)
    views = _views(definition)
    if type(view) is not int or not 0 <= view < len(views):
        raise VoiceError("Choose a view in this base.")
    settings = _mapping(views[view], "View", {
        "type", "name", "filters", "order", "sort", "limit", "columnSize", "cardSize",
        "groupBy", "summaries", "image", "imageFit", "imageAspectRatio", "indentProperties",
    })
    layout_type = settings.get("type", "table")
    if layout_type not in ("table", "list", "cards"):
        raise VoiceError("Bases supports table, list, and cards views.")
    properties = _mapping(definition.get("properties", {}), "Properties")
    columns = settings.get("order", ["file.name", "file.folder"] if layout_type == "table" else ["file.name"])
    if columns == [] and layout_type in ("list", "cards"):
        columns = ["file.name"]
    if (not isinstance(columns, list) or len(columns) > MAX_COLUMNS
            or any(not isinstance(item, str) for item in columns) or len(set(columns)) != len(columns)):
        raise VoiceError("Use up to 32 distinct properties in the table's column order.")
    labels, fields = [], []
    for column in columns:
        node = property_reference(column)
        fields.append(compiler.column(node))
        _, namespace, name = node
        shorthand = properties.get(name, {}) if namespace == "note" else {}
        meta = properties.get(column, properties.get(f"{namespace}.{name}", shorthand))
        meta = _mapping(meta, "Column properties", {"displayName"})
        label = meta.get("displayName", name if namespace == "note" else column)
        if not isinstance(label, str):
            raise VoiceError("A column display name must be text.")
        labels.append(label)
    where = " AND ".join(compiler.condition(item["filters"]) for item in (definition, settings) if "filters" in item)
    sorts = [sort] if sort is not None else settings.get("sort", [])
    if not isinstance(sorts, list) or len(sorts) > 32:
        raise VoiceError("A view can sort by up to 32 properties.")
    ordering = []
    group = None
    if "groupBy" in settings:
        grouping = _mapping(settings["groupBy"], "Group", {"property", "direction"})
        direction = grouping.get("direction", "ASC")
        if direction not in ("ASC", "DESC"):
            raise VoiceError("A group direction must be ASC or DESC.")
        group_node = property_reference(grouping.get("property"))
        group = f"base_group({compiler.column(group_node)})"
        ordering.extend((f"{compiler.compile(group_node, sort=True)} {direction} NULLS LAST", group))
    for item in sorts:
        order = _mapping(item, "Sort", {"property", "direction"})
        direction = order.get("direction", "ASC")
        if direction not in ("ASC", "DESC"):
            raise VoiceError("A sort direction must be ASC or DESC.")
        field = compiler.compile(property_reference(order.get("property")), sort=True)
        ordering.append(f"{field} {direction} NULLS LAST")
    limit = settings.get("limit")
    if limit is not None and (type(limit) is not int or not 1 <= limit <= 2**31 - 1):
        raise VoiceError("A table limit must be a positive integer.")
    summary_settings = _mapping(settings.get("summaries", {}), "Summaries")
    named_summaries = {}
    for prop, name in summary_settings.items():
        named_summaries[property_reference(prop)] = name
    summaries = []
    for index, column in enumerate(columns):
        if (node := property_reference(column)) not in named_summaries:
            continue
        name = named_summaries[node]
        if not isinstance(name, str) or not (aggregate := summary_sql(name, f"s{index}")):
            raise VoiceError("Choose a built-in Bases summary for the column.")
        summaries.append((index, name, aggregate))
    image_property = settings.get("image")
    image = compiler.column(property_reference(image_property)) if image_property is not None else None
    ratio = settings.get("imageAspectRatio", 1)
    size = settings.get("cardSize", 185)
    layout = {
        "type": layout_type, "imageFit": "contain" if settings.get("imageFit") == "contain" else "cover",
        "imageAspectRatio": min(4, max(0.25, ratio)) if type(ratio) in (float, int) else 1,
        "cardSize": min(500, max(100, size)) if type(size) in (float, int) else 185,
        "indentProperties": settings.get("indentProperties") is True
    }
    if layout_type == "table" and isinstance(settings.get("columnSize"), dict):
        sizes = {property_reference(prop): width for prop, width in settings["columnSize"].items() if prop.strip()}
        layout["columnSize"] = {prop: width for prop in columns
                                if (width := column_width(sizes.get(property_reference(prop)))) is not None}
    return Table([item.get("name", "Table") for item in views], view, columns, labels, fields, where,
                 ", ".join([*ordering, "path"]), limit, compiler.params, compiler,
                 layout, group, summaries, image, layout_type in ("list", "cards") and image_property == "file.file")


def _summaries(db, spec, where, params, buckets):
    if not spec.summaries or not buckets:
        return []
    bucket = spec.group or "'null'"
    fields = ", ".join(f"{spec.fields[index]} AS s{index}" for index, _, _ in spec.summaries)
    aggregates = ", ".join(sql for _, _, sql in spec.summaries)
    limit = f"ORDER BY {spec.order} LIMIT :view_limit" if spec.limit else ""
    names = [f"bucket{i}" for i in range(len(buckets))]
    bindings = dict(params, **dict(zip(names, buckets)), view_limit=spec.limit)
    wanted = ", ".join(f":{name}" for name in names)
    rows = db.execute(f"""WITH matching AS (
                              SELECT {bucket} AS bucket, {fields}
                              FROM entries AS entry WHERE {where} {limit}
                          )
                          SELECT bucket, {aggregates} FROM matching
                          WHERE bucket IN ({wanted}) GROUP BY bucket""", bindings)
    return [{"group": _decode(row[0]), "values": [
        {"index": index, "label": label,
         "value": value if not isinstance(value, float) or math.isfinite(value) else None}
        for (index, label, _), value in zip(spec.summaries, tuple(row)[1:])
    ]} for row in rows]


def _group_key(encoded):
    value = _decode(encoded)
    if isinstance(value, dict) and value.get("$link") in ("note", "url") and isinstance(value.get("key"), str):
        value["label"] = value["key"]
    return _json(value)


class _QueryEvaluation:
    def __init__(self, compiler, values, context, seed, deadline, rich):
        self.compiler = compiler
        self.values = values
        self.context = context
        self.seed = seed
        self.deadline = deadline
        self.rich = rich
        self.now = datetime.now().astimezone()
        self.error = None
        self.row = lru_cache(maxsize=32)(self.row)
        self.value = lru_cache(maxsize=256)(self.value)

    def row(self, path):
        return Evaluation(self.compiler.language, self.values, path, self.context, self.now, self.seed, self.deadline)

    def value(self, slot, path):
        if self.error:
            raise self.error
        try:
            return self.row(path).value(self.compiler.nodes[slot], {})
        except TimeoutError:
            self.error = VoiceError("A regular expression in this Base took too long.")
            raise self.error from None
        except VoiceError as exc:
            self.error = exc
            raise
        except (ArithmeticError, ValueError, OSError):
            return None

    def encode(self, slot, path):
        value = self.value(slot, path)
        if isinstance(value, RegexValue):
            return _json(str(value))
        try:
            return _json(wire(value, self.rich))
        except VoiceError as exc:
            self.error = exc
            raise

    def sort(self, slot, path):
        value = self.value(slot, path)
        return order_key(value)[1] if value is not None else None

    def test(self, slot, path):
        return truth(self.value(slot, path))


def query(store, root, base, *, view=0, page=0, sort=None, editing=False, context=None, seed=None):
    if type(page) is not int or not 0 <= page <= 2**31 - 1:
        raise VoiceError("Choose a valid results page.")
    try:
        definition, base_revision = _definition(store, root, base)
        spec = table(definition, view, sort)
    except (RecursionError, ValueError):
        raise VoiceError("This Base expression is too complex or includes an invalid value.") from None
    if context is not None:
        store.entry_path(root, context, MARKDOWN_TYPES | {".base", ".canvas"})
    if seed is not None and (not isinstance(seed, str) or re.fullmatch(r"[a-zA-Z0-9-]{1,80}", seed) is None):
        raise VoiceError("Use a valid Bases view seed.")
    with store.connect() as db:
        deadline = monotonic() + 4
        db.set_progress_handler(lambda: monotonic() > deadline, 2000)
        record = db.execute("SELECT revision, directory FROM roots WHERE id=?", (root,)).fetchone()
        if record is None:
            raise VoiceError("This Bases folder is no longer approved.")
        values = ViewValues(db, root, property_types(Path(record["directory"])))
        runtime = _QueryEvaluation(spec.compiler, values, context or base, seed or token_hex(16), deadline, editing)
        db.create_aggregate("base_stat", 2, Statistics)
        db.create_function("base_value", 2, runtime.encode, deterministic=True)
        db.create_function("base_sort", 2, runtime.sort, deterministic=True)
        db.create_function("base_test", 2, runtime.test, deterministic=True)
        db.create_function("base_group", 1, _group_key, deterministic=True)
        entry_types = f"({_GALLERY_ROWS})" if spec.attachments else NOTE_ROWS
        where = f"root=:root AND {entry_types}"
        if spec.where:
            where += f" AND {spec.where}"
        params = dict(spec.params, root=root)
        try:
            language = spec.compiler.language
            for needed, column, label in ((language.uses_tags, "tags", "Tag"),
                                          (language.uses_backlinks, "link_digest", "Backlink"),
                                          (language.uses_links, "outgoing", "Link")):
                if needed:
                    values.require_index(column, label)
            total = db.execute(f"SELECT count(*) FROM entries AS entry WHERE {where}", params).fetchone()[0]
            if spec.limit is not None:
                total = min(total, spec.limit)
            page = min(page, max(0, (total - 1) // PAGE_SIZE))
            offset = page * PAGE_SIZE
            params.update(offset=offset, count=min(PAGE_SIZE, total - offset))
            fields = ", ".join((spec.group or "'null'", spec.image or "'null'", *spec.fields))
            rows = db.execute(f"""SELECT path, {fields} FROM entries AS entry WHERE {where}
                                  ORDER BY {spec.order} LIMIT :count OFFSET :offset""", params).fetchall()
            records = []
            buckets = list(dict.fromkeys(row[1] for row in rows)) if spec.group else ["null"]
            for path, group, image, *cells in rows:
                row = {"path": path, "values": [_decode(value) for value in cells]}
                if spec.group:
                    row["group"] = _decode(group)
                if image and (cover := values.cover(path, _decode(image))):
                    row["cover"] = cover
                if spec.attachments and not path.lower().endswith(tuple(MARKDOWN_TYPES)):
                    row["attachment"] = True
                records.append(row)
            summaries = _summaries(db, spec, where, params, buckets)
        except sqlite3.Error as exc:
            if runtime.error:
                raise runtime.error from None
            if "too" in str(exc).lower() or "malformed" in str(exc).lower():
                raise VoiceError("This Base expression is too complex or includes an invalid property.") from None
            if getattr(exc, "sqlite_errorcode", None) == sqlite3.SQLITE_INTERRUPT:
                raise VoiceError("This Base query took too long. Narrow the view to a folder or simpler filters.") from None
            raise
    result = {"views": spec.names, "view": spec.view, "columns": [
        {"property": key, "label": label} for key, label in zip(spec.columns, spec.labels)],
        "revision": record[0], "page": page, "pageSize": PAGE_SIZE, "total": total, "rows": records,
        "layout": spec.layout, "grouped": spec.group is not None, "summaries": summaries}
    if editing and spec.layout["type"] == "table":
        result["baseRevision"] = base_revision
        for column in result["columns"]:
            _, namespace, name = property_reference(column["property"])
            if namespace == "note":
                column["noteProperty"] = name
    return result
