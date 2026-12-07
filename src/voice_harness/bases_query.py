"""Validate the supported .base language and execute paged, read-only queries."""

from dataclasses import dataclass
import json
import math
import operator
import re
import sqlite3
from time import monotonic

from .bases_yaml import base_yaml
from .contracts import VoiceError
from .local_files import local_file


PAGE_SIZE = 50
FIELDS = {"name": "name", "path": "path", "folder": "folder", "ext": "substr(ext, 2)", "size": "size",
          "mtime": "strftime('%Y-%m-%dT%H:%M:%fZ', mtime / 1e9, 'unixepoch')",
          "ctime": "strftime('%Y-%m-%dT%H:%M:%fZ', ctime / 1e9, 'unixepoch')"}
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


def _json(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False)


def _decode(value):
    return json.loads(value) if value is not None else None


def _type(value):
    return float if type(value) in (float, int) else type(value)


def _binary(symbol, lhs, rhs):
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
        equal = same and lhs == rhs
        return _json(equal if symbol == "==" else not equal)
    return _json(same and _type(lhs) in (str, float) and COMPARE[symbol](lhs, rhs))


def _contains(lhs, rhs):
    lhs, rhs = _decode(lhs), _decode(rhs)
    if isinstance(lhs, list):
        return _json(any(_type(value) is _type(rhs) and value == rhs for value in lhs))
    return _json(isinstance(lhs, str) and isinstance(rhs, str) and rhs in lhs)


def _folder(actual, expected):
    expected = _decode(expected)
    if not isinstance(expected, str):
        return "false"
    expected = expected.strip("/")
    return _json(not expected or actual == expected or actual.startswith(expected + "/"))


def _property(properties, name):
    return _json(json.loads(properties).get(name))


class Compiler:
    def __init__(self, formulas):
        self.params = {}
        self.formulas = formulas
        self.compiled = {}
        self.visiting = set()
        self.expanded = 0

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
        if kind == "unary":
            symbol, value = parts
            sql = self.compile(value)
            if symbol == "!":
                return f"(CASE WHEN base_truth({sql}) THEN 'false' ELSE 'true' END)"
            return f"base_binary('-', '0', {sql})"
        if kind == "binary":
            symbol, left, right = parts
            lhs, rhs = self.compile(left), self.compile(right)
            if symbol == "&&":
                return f"(CASE WHEN base_truth({lhs}) THEN json_quote_bool(base_truth({rhs})) ELSE 'false' END)"
            if symbol == "||":
                return f"(CASE WHEN base_truth({lhs}) THEN 'true' ELSE json_quote_bool(base_truth({rhs})) END)"
            return f"base_binary({self.bind(symbol)}, {lhs}, {rhs})"
        target, name, args = parts
        if kind == "method" and name == "contains" and len(args) == 1:
            return f"base_contains({self.compile(target)}, {self.compile(args[0])})"
        if target == "file" and name == "inFolder" and len(args) == 1:
            if sql := self.folder_predicate(args):
                return f"json_quote_bool({sql})"
            return f"base_in_folder(folder, {self.compile(args[0])})"
        if target is None and name == "if" and len(args) == 3:
            condition, yes, no = map(self.compile, args)
            return f"(CASE WHEN base_truth({condition}) THEN {yes} ELSE {no} END)"
        if target == "file" and name == "hasTag":
            raise VoiceError("file.hasTag() is unsupported. Use note.tags.contains() for a YAML tags list.")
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
    _mapping(definition, "Base", {"filters", "formulas", "properties", "views"})
    formulas = _mapping(definition.get("formulas", {}), "Formulas")
    if len(formulas) > 24:
        raise VoiceError("A base can define up to 24 formulas.")
    compiler = Compiler(formulas)
    views = _views(definition)
    if type(view) is not int or not 0 <= view < len(views):
        raise VoiceError("Choose a view in this base.")
    settings = _mapping(views[view], "View", {"type", "name", "filters", "order", "sort", "limit", "columnSize"})
    if settings.get("type", "table") != "table":
        raise VoiceError("Bases currently supports table views.")
    properties = _mapping(definition.get("properties", {}), "Properties")
    columns = settings.get("order", ["file.name", "file.folder"])
    if (not isinstance(columns, list) or not 1 <= len(columns) <= 32
            or any(not isinstance(item, str) for item in columns) or len(set(columns)) != len(columns)):
        raise VoiceError("Use up to 32 distinct properties in the table's column order.")
    labels, fields = [], []
    for column in columns:
        node = expression(column)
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
    if not isinstance(sorts, list) or len(sorts) > 8:
        raise VoiceError("A table can sort by up to eight properties.")
    ordering = []
    for item in sorts:
        order = _mapping(item, "Sort", {"property", "direction"})
        direction = order.get("direction", "ASC")
        if direction not in ("ASC", "DESC"):
            raise VoiceError("A sort direction must be ASC or DESC.")
        field = compiler.column(expression(order.get("property")))
        ordering.append(f"json_extract({field}, '$') {direction} NULLS LAST")
    limit = settings.get("limit")
    if limit is not None and (type(limit) is not int or not 1 <= limit <= 2**31 - 1):
        raise VoiceError("A table limit must be a positive integer.")
    return Table([item.get("name", "Table") for item in views], view, columns, labels, fields, where,
                 ", ".join([*ordering, "path"]), limit, compiler.params)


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
        db.create_function("base_binary", 3, _binary, deterministic=True)
        db.create_function("base_contains", 2, _contains, deterministic=True)
        db.create_function("base_in_folder", 2, _folder, deterministic=True)
        db.create_function("base_property", 2, _property, deterministic=True)
        db.create_function("base_truth", 1, lambda value: bool(_decode(value)), deterministic=True)
        db.create_function("json_quote_bool", 1, lambda value: "true" if value else "false", deterministic=True)
        record = db.execute("SELECT revision FROM roots WHERE id=?", (root,)).fetchone()
        if record is None:
            raise VoiceError("This Bases folder is no longer approved.")
        where = "root=:root AND ext<>'.base'"
        if spec.where:
            where += f" AND {spec.where}"
        params = dict(spec.params, root=root)
        try:
            total = db.execute(f"SELECT count(*) FROM entries WHERE {where}", params).fetchone()[0]
            if spec.limit is not None:
                total = min(total, spec.limit)
            page = min(page, max(0, (total - 1) // PAGE_SIZE))
            offset = page * PAGE_SIZE
            params.update(offset=offset, count=min(PAGE_SIZE, total - offset))
            fields = ", ".join(spec.fields)
            rows = db.execute(f"""SELECT path, {fields} FROM entries WHERE {where}
                                  ORDER BY {spec.order} LIMIT :count OFFSET :offset""", params)
            records = [{"path": row[0], "values": [_decode(value) for value in tuple(row)[1:]]} for row in rows]
        except sqlite3.Error as exc:
            if "too" in str(exc).lower() or "malformed" in str(exc).lower():
                raise VoiceError("This Base expression is too complex or includes an invalid property.") from None
            if getattr(exc, "sqlite_errorcode", None) == sqlite3.SQLITE_INTERRUPT:
                raise VoiceError("This Base query took too long. Narrow the view to a folder or simpler filters.") from None
            raise
    return {"views": spec.names, "view": spec.view, "columns": [
        {"property": key, "label": label} for key, label in zip(spec.columns, spec.labels)],
        "revision": record[0], "page": page, "pageSize": PAGE_SIZE, "total": total, "rows": records}
