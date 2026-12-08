"""Validate the supported .base language and execute paged, read-only queries."""

from dataclasses import dataclass
import json
import math
import operator
import re
import sqlite3
from time import monotonic

from .bases_store import NOTE_ROWS
from .bases_tags import tag_key
from .bases_values import Statistics, ViewValues, decode as _decode, summary_sql
from .bases_yaml import base_yaml
from .contracts import VoiceError
from .local_files import MARKDOWN_TYPES, local_file


PAGE_SIZE = 50
FIELDS = {"name": "name", "path": "path", "file": "path", "folder": "folder", "ext": "substr(ext, 2)", "size": "size",
          "mtime": "strftime('%Y-%m-%dT%H:%M:%fZ', mtime / 1e9, 'unixepoch')",
          "ctime": "strftime('%Y-%m-%dT%H:%M:%fZ', ctime / 1e9, 'unixepoch')"}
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
TOKENS = re.compile(r"""\s*(?:(?P<string>"(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*')|"""
                    r"""(?P<number>\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)|(?P<name>[^\W\d]\w*)|"""
                    r"""(?P<op>==|!=|<=|>=|&&|\|\||[()\[\].,+*/%<>!\-]))""")
PRECEDENCE = {op: priority for priority, ops in enumerate(
    ("||", "&&", "== !=", "< <= > >=", "+ -", "* / %"), 1) for op in ops.split()}
COMPARE = {"==": operator.eq, "!=": operator.ne, "<": operator.lt, "<=": operator.le,
           ">": operator.gt, ">=": operator.ge}
ARITHMETIC = {"+": operator.add, "-": operator.sub, "*": operator.mul, "/": operator.truediv,
              "%": operator.mod}


def _literal(token):
    if token.startswith('"'):
        return json.loads(token)
    if token.startswith("'"):
        body = re.sub(r'\\.|"', lambda m: {"\\'": "'", '"': '\\"'}.get(m[0], m[0]), token[1:-1])
        return json.loads('"' + body + '"')
    return json.loads(token)


class Expression:
    def __init__(self, value):
        if not isinstance(value, str) or not 1 <= len(value.strip()) <= 2048:
            raise VoiceError("Use a nonempty Bases expression of at most 2,048 characters.")
        value = value.strip()
        self.tokens = []
        cursor = 0
        while cursor < len(value):
            token = TOKENS.match(value, cursor)
            if not token:
                raise VoiceError(f"Unexpected Bases expression syntax at character {cursor + 1}.")
            self.tokens.append((token.lastgroup, token.group(token.lastgroup)))
            cursor = token.end()
        self.tokens.append(("", ""))
        self.cursor = 0

    def accept(self, value):
        if self.tokens[self.cursor][1] == value:
            self.cursor += 1
            return True
        return False

    def require(self, value):
        if not self.accept(value):
            raise VoiceError(f"Expected {value!r} in the Bases expression.")

    def take(self, kind):
        category, value = self.tokens[self.cursor]
        if category != kind:
            raise VoiceError(f"Expected a {kind} in the Bases expression.")
        self.cursor += 1
        return value

    def arguments(self):
        args = []
        if not self.accept(")"):
            while True:
                args.append(self.read())
                if self.accept(")"):
                    break
                self.require(",")
        return args

    def primary(self):
        category, value = self.tokens[self.cursor]
        if self.accept("("):
            result = self.read()
            self.require(")")
            return result
        if value in ("!", "-"):
            self.cursor += 1
            return ("unary", value, self.primary())
        if category in ("string", "number") or value in ("true", "false", "null"):
            self.cursor += 1
            return ("value", _literal(value))
        name = self.take("name")
        if self.accept("("):
            return ("call", None, name, self.arguments())
        result = ("property", "note", name)
        if name in ("note", "file", "formula") and self.accept("."):
            member = self.take("name")
            if self.accept("("):
                return ("call", name, member, self.arguments())
            result = ("property", name, member)
        elif name == "note" and self.accept("["):
            result = ("property", "note", _literal(self.take("string")))
            self.require("]")
        if self.accept("."):
            member = self.take("name")
            if member == "length" and self.tokens[self.cursor][1] != "(":
                return ("length", result)
            self.require("(")
            return ("method", result, member, self.arguments())
        return result

    def read(self, minimum=1):
        value = self.primary()
        while (symbol := self.tokens[self.cursor][1]) in PRECEDENCE and PRECEDENCE[symbol] >= minimum:
            self.cursor += 1
            value = ("binary", symbol, value, self.read(PRECEDENCE[symbol] + 1))
        return value


def expression(value):
    try:
        parser = Expression(value)
        result = parser.read()
        if parser.tokens[parser.cursor][1]:
            raise VoiceError("Unexpected text after the Bases expression.")
        return result
    except (ValueError, RecursionError):
        raise VoiceError("Invalid literal or nesting in the Bases expression.") from None


def property_reference(value):
    if not isinstance(value, str) or not 1 <= len(value.strip()) <= 2048:
        raise VoiceError("Choose a note, file or formula property.")
    if value.startswith("note["):
        node = expression(value)
        if node[:2] != ("property", "note"):
            raise VoiceError("Choose a note property.")
        return node
    namespace, dot, name = value.partition(".")
    if dot and namespace in ("note", "file", "formula") and name:
        return "property", namespace, name
    return "property", "note", value


def _json(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False)


def _type(value):
    return float if type(value) in (float, int) else type(value)


def _binary(values, source, symbol, lhs, rhs):
    lhs, rhs = _decode(lhs), _decode(rhs)
    if symbol in ARITHMETIC:
        if symbol == "+" and type(lhs) is type(rhs) is str:
            return _json(lhs + rhs)
        if _type(lhs) is _type(rhs) is float:
            try:
                result = ARITHMETIC[symbol](lhs, rhs)
                return _json(result) if math.isfinite(result) else "null"
            except (ArithmeticError, ValueError):
                return "null"
        return "null"
    same = _type(lhs) is _type(rhs)
    if symbol in ("==", "!="):
        equal = values.equal(source, lhs, rhs)
        if equal is None:
            equal = same and lhs == rhs
        return _json(equal if symbol == "==" else not equal)
    return _json(same and _type(lhs) in (str, float) and COMPARE[symbol](lhs, rhs))


def _contains(values, source, lhs, rhs):
    lhs, rhs = _decode(lhs), _decode(rhs)
    if isinstance(lhs, list):
        return _json(any((matched if (matched := values.equal(source, value, rhs)) is not None
                          else _type(value) is _type(rhs) and value == rhs) for value in lhs))
    if (matched := values.equal(source, lhs, rhs)) is not None:
        return _json(matched)
    return _json(isinstance(lhs, str) and isinstance(rhs, str) and rhs in lhs)


def _folder(actual, expected):
    expected = _decode(expected)
    if not isinstance(expected, str):
        return "false"
    expected = expected.strip("/")
    return _json(not expected or actual == expected or actual.startswith(expected + "/"))


def _property(properties, name):
    return _json(json.loads(properties).get(name))


def _has_tag(indexed, *values):
    tags = _decode(indexed) or ()
    for value in values:
        if key := tag_key(_decode(value)):
            if key in tags or any(tag.startswith(key + "/") for tag in tags):
                return "true"
    return "false"


class Compiler:
    def __init__(self, formulas):
        self.params = {}
        self.formulas = formulas
        self.compiled = {}
        self.visiting = set()
        self.expanded = 0
        self.uses_tags = False
        self.uses_backlinks = False

    def bind(self, value):
        if isinstance(value, str):
            try:
                value.encode("utf-8")
            except UnicodeEncodeError:
                raise VoiceError("Use valid Unicode text in the Bases expression.") from None
        key = f"v{len(self.params)}"
        self.params[key] = value
        return f":{key}"

    def property(self, namespace, name):
        if namespace == "file" and name in FIELDS:
            return f"json_quote({FIELDS[name]})"
        if (namespace, name) == ("file", "tags"):
            self.uses_tags = True
            return "coalesce(tags, '[]')"
        if (namespace, name) == ("file", "backlinks"):
            self.uses_backlinks = True
            return f"(SELECT json_group_array(source) FROM ({BACKLINK_SOURCES}))"
        if namespace == "note":
            if re.fullmatch(r"[\w -]+", name):
                return f"(properties -> {self.bind('$.' + _json(name))})"
            return f"base_property(properties, {self.bind(name)})"
        if namespace == "formula" and name in self.formulas:
            if name in self.visiting:
                raise VoiceError(f"Circular formula reference at {name!r}.")
            if name not in self.compiled:
                self.visiting.add(name)
                self.compiled[name] = self.compile(expression(self.formulas[name]))
                self.visiting.remove(name)
            return self.compiled[name]
        raise VoiceError(f"Unsupported property {namespace}.{name}.")

    def compile(self, node):
        sql = self._compile(node)
        self.expanded += len(sql)
        if self.expanded > 64 * 1024:
            raise VoiceError("This Base expression is too complex.")
        return sql

    def folder_predicate(self, args):
        if len(args) == 1 and args[0][0] == "value" and isinstance(args[0][1], str):
            folder = args[0][1].strip("/")
            if not folder:
                return "1"
            exact, start, end = (self.bind(value) for value in (folder, folder + "/", folder + "0"))
            return f"(folder={exact} OR (folder>={start} AND folder<{end}))"
        return None

    def _compile(self, node):
        kind, *parts = node
        if kind == "value":
            return self.bind(_json(parts[0]))
        if kind == "property":
            return self.property(*parts)
        if kind == "length":
            if parts[0] == ("property", "file", "backlinks"):
                self.uses_backlinks = True
                return f"(SELECT json_quote(count(*)) FROM ({BACKLINK_SOURCES}))"
            raise VoiceError("The length property is supported for file.backlinks.")
        if kind == "unary":
            symbol, value = parts
            sql = self.compile(value)
            if symbol == "!":
                return f"(CASE WHEN base_truth({sql}) THEN 'false' ELSE 'true' END)"
            return f"base_binary(path, '-', '0', {sql})"
        if kind == "binary":
            symbol, left, right = parts
            lhs, rhs = self.compile(left), self.compile(right)
            if symbol == "&&":
                return f"(CASE WHEN base_truth({lhs}) THEN json_quote_bool(base_truth({rhs})) ELSE 'false' END)"
            if symbol == "||":
                return f"(CASE WHEN base_truth({lhs}) THEN 'true' ELSE json_quote_bool(base_truth({rhs})) END)"
            return f"base_binary(path, {self.bind(symbol)}, {lhs}, {rhs})"
        target, name, args = parts
        if kind == "method" and name == "contains" and len(args) == 1:
            return f"base_contains(path, {self.compile(target)}, {self.compile(args[0])})"
        if target is None and name == "link" and 1 <= len(args) <= 2:
            display = self.compile(args[1]) if len(args) == 2 else "NULL"
            return f"base_link(path, {self.compile(args[0])}, {display})"
        if target == "file" and name.casefold() == "aslink" and len(args) <= 1:
            display = self.compile(args[0]) if args else "NULL"
            return f"base_link(path, json_quote(path), {display})"
        if target == "file" and name == "inFolder" and len(args) == 1:
            if sql := self.folder_predicate(args):
                return f"json_quote_bool({sql})"
            return f"base_in_folder(folder, {self.compile(args[0])})"
        if target is None and name == "if" and len(args) == 3:
            condition, yes, no = map(self.compile, args)
            return f"(CASE WHEN base_truth({condition}) THEN {yes} ELSE {no} END)"
        if target == "file" and name == "hasTag" and 1 <= len(args) <= 64:
            self.uses_tags = True
            values = ", ".join(self.compile(value) for value in args)
            return f"base_has_tag(tags, {values})"
        raise VoiceError(f"Unsupported Bases function {name}() or argument count.")

    def condition(self, filters, depth=0):
        if depth > 16:
            raise VoiceError("Bases filter groups can nest up to 16 levels.")
        if isinstance(filters, str):
            node = expression(filters)
            if node[:3] == ("call", "file", "inFolder") and (sql := self.folder_predicate(node[3])):
                return sql
            return f"base_truth({self.compile(node)})"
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
    uses_tags: bool
    uses_backlinks: bool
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
            return _decode(saved["properties"])
        raise VoiceError("The .base file is unavailable.") from None
    try:
        with stream:
            return base_yaml(stream)
    except OSError:
        raise VoiceError("The .base file is unavailable.") from None


def list_views(store, root, base):
    return [view.get("name", "Table") for view in _views(_definition(store, root, base))]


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
    if (not isinstance(columns, list) or not 1 <= len(columns) <= 32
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
        group = f"coalesce({compiler.column(property_reference(grouping.get('property')))}, 'null')"
        ordering.extend((f"json_extract({group}, '$') {direction} NULLS LAST", group))
    for item in sorts:
        order = _mapping(item, "Sort", {"property", "direction"})
        direction = order.get("direction", "ASC")
        if direction not in ("ASC", "DESC"):
            raise VoiceError("A sort direction must be ASC or DESC.")
        field = compiler.column(property_reference(order.get("property")))
        ordering.append(f"json_extract({field}, '$') {direction} NULLS LAST")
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
    return Table([item.get("name", "Table") for item in views], view, columns, labels, fields, where,
                 ", ".join([*ordering, "path"]), limit, compiler.params, compiler.uses_tags, compiler.uses_backlinks,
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


def query(store, root, base, *, view=0, page=0, sort=None):
    if type(page) is not int or not 0 <= page <= 2**31 - 1:
        raise VoiceError("Choose a valid results page.")
    try:
        spec = table(_definition(store, root, base), view, sort)
    except (RecursionError, ValueError):
        raise VoiceError("This Base expression is too complex or includes an invalid value.") from None
    with store.connect() as db:
        deadline = monotonic() + 4
        db.set_progress_handler(lambda: monotonic() > deadline, 2000)
        values = ViewValues(db, root)
        db.create_function("base_binary", 4, lambda *args: _binary(values, *args), deterministic=True)
        db.create_function("base_contains", 3, lambda *args: _contains(values, *args), deterministic=True)
        db.create_function("base_link", 3, lambda source, target, label:
                           _json(values.link(source, _decode(target), _decode(label))), deterministic=True)
        db.create_aggregate("base_stat", 2, Statistics)
        db.create_function("base_in_folder", 2, _folder, deterministic=True)
        db.create_function("base_property", 2, _property, deterministic=True)
        db.create_function("base_truth", 1, lambda value: bool(_decode(value)), deterministic=True)
        db.create_function("json_quote_bool", 1, lambda value: "true" if value else "false", deterministic=True)
        record = db.execute("SELECT revision FROM roots WHERE id=?", (root,)).fetchone()
        if record is None:
            raise VoiceError("This Bases folder is no longer approved.")
        for needed, column, label in ((spec.uses_tags, "tags", "Tag"),
                                      (spec.uses_backlinks, "link_digest", "Backlink")):
            if needed and (not db.execute("SELECT 1 FROM pragma_table_info('entries') WHERE name=?",
                                          (column,)).fetchone()
                           or db.execute(f"""SELECT 1 FROM entries WHERE root=? AND {NOTE_ROWS}
                                             AND {column} IS NULL LIMIT 1""", (root,)).fetchone()):
                raise VoiceError(f"{label} indexing is pending. Run the harness to finish checking this Bases folder.")
        if spec.uses_tags:
            db.create_function("base_has_tag", -1, _has_tag, deterministic=True)
        entry_types = "ext<>'.base'" if spec.attachments else NOTE_ROWS
        where = f"root=:root AND {entry_types}"
        if spec.where:
            where += f" AND {spec.where}"
        params = dict(spec.params, root=root)
        try:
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
            if "too" in str(exc).lower() or "malformed" in str(exc).lower():
                raise VoiceError("This Base expression is too complex or includes an invalid property.") from None
            if getattr(exc, "sqlite_errorcode", None) == sqlite3.SQLITE_INTERRUPT:
                raise VoiceError("This Base query took too long. Narrow the view to a folder or simpler filters.") from None
            raise
    return {"views": spec.names, "view": spec.view, "columns": [
        {"property": key, "label": label} for key, label in zip(spec.columns, spec.labels)],
        "revision": record[0], "page": page, "pageSize": PAGE_SIZE, "total": total, "rows": records,
        "layout": spec.layout, "grouped": spec.group is not None, "summaries": summaries}
