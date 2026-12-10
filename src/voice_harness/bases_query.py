"""Validate the supported .base language and execute paged, read-only queries."""

from dataclasses import dataclass
from datetime import datetime
from functools import lru_cache
from hashlib import sha256
import json
import math
from pathlib import Path
import posixpath
import re
from secrets import token_hex
import sqlite3
from time import monotonic

from .bases_evaluator import Evaluation, FormulaLanguage
from .bases_expression import expression, property_reference
from .bases_functions import RegexValue, order_key, truth
from .bases_values import DisplayValue, LinkValue, Statistics, ViewValues, decode as _decode, stringify, summary_sql, wire
from .bases_yaml import YAML_LIMIT, base_source, mapping, property_types
from .contracts import VoiceError
from .local_files import MARKDOWN_TYPES, local_file


PAGE_SIZE = 50
MAX_COLUMNS = 32
_SIMPLE_FIELDS = {"name": "name", "path": "path", "folder": "folder", "ext": "substr(ext, 2)", "size": "size"}
VIEW_TYPES = ("table", "list", "cards", "kanban", "map")
VIEW_SETTINGS = {
    "type", "name", "filters", "order", "sort", "limit", "columnSize", "cardSize",
    "groupBy", "groupOrder", "summaries", "image", "imageFit", "imageAspectRatio",
    "indentProperties", "marker", "separator", "rowHeight", "columnWidth",
    "coordinates", "markerIcon", "markerColor", "mapHeight", "center",
    "defaultZoom", "minZoom", "maxZoom", "mapTiles", "mapTilesDark",
}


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
            if key in ("and", "or", "not") and isinstance(values, list) and len(values) <= 64:
                if not values:
                    return "0" if key == "or" else "1"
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
    group_property: str | None
    group_order: list | None
    group_sort: str | None
    summaries: list
    image: str | None
    markers: list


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


def view_index(views, view):
    if isinstance(view, str):
        names = [item.get("name", "Table") for item in views]
        if view not in names:
            raise VoiceError("Choose a view in this base.")
        return names.index(view)
    if type(view) is not int or not 0 <= view < len(views):
        raise VoiceError("Choose a view in this base.")
    return view


def _bounded(value, default, minimum, maximum):
    return min(maximum, max(minimum, value)) if type(value) in (int, float) else default


def coordinates(value):
    if isinstance(value, str):
        value = value.split(",")
    if not isinstance(value, list) or len(value) != 2 or any(type(v) not in (str, int, float) for v in value):
        return None
    try:
        lat, lng = map(float, value)
    except (ValueError, OverflowError):
        return None
    return [lat, lng] if -90 <= lat <= 90 and -180 <= lng <= 180 else None


def table(definition, view=0, sort=None):
    _mapping(definition, "Base", {"filters", "formulas", "properties", "views", "summaries"})
    formulas = _mapping(definition.get("formulas", {}), "Formulas")
    if len(formulas) > 24:
        raise VoiceError("A base can define up to 24 formulas.")
    compiler = Compiler(formulas)
    views = _views(definition)
    view = view_index(views, view)
    settings = _mapping(views[view], "View")
    layout_type = settings.get("type", "table")
    if layout_type not in VIEW_TYPES:
        raise VoiceError("Choose a table, list, cards, Kanban, or map view.")
    properties = _mapping(definition.get("properties", {}), "Properties")
    columns = settings.get("order", ["file.name", "file.folder"] if layout_type == "table" else ["file.name"])
    if columns == [] and layout_type != "table":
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
    group_property = None
    group_order = None
    group_sort = None
    if "groupBy" in settings:
        grouping = _mapping(settings["groupBy"], "Group", {"property", "direction"})
        direction = grouping.get("direction", "ASC")
        if direction not in ("ASC", "DESC"):
            raise VoiceError("A group direction must be ASC or DESC.")
        group_property = grouping.get("property")
        group_node = property_reference(group_property)
        group = f"base_group({compiler.column(group_node)})"
        group_sort = f"{compiler.compile(group_node, sort=True)} {direction} NULLS LAST"
        group_order = settings.get("groupOrder")
        if group_order is not None:
            if not isinstance(group_order, list) or len(group_order) > 1024:
                raise VoiceError("Use a list of up to 1024 values for manual group order.")
            ordering.append(f"base_group_rank({group})")
        else:
            ordering.extend((group_sort, group))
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
    custom_summaries = _mapping(definition.get("summaries", {}), "Custom summaries")
    named_summaries = {}
    for prop, name in summary_settings.items():
        named_summaries[property_reference(prop)] = name
    summaries = []
    for index, column in enumerate(columns):
        if (node := property_reference(column)) not in named_summaries:
            continue
        name = named_summaries[node]
        if not isinstance(name, str):
            raise VoiceError("Choose a named Bases summary for the column.")
        if name in custom_summaries:
            value_slot = compiler.slot(node)
            summary_slot = compiler.slot(expression(custom_summaries[name]))
            aggregate = f"base_custom(path, {value_slot}, {summary_slot})"
        elif not (aggregate := summary_sql(name, f"s{index}")):
            raise VoiceError(f"Unknown Bases summary {name!r}.")
        summaries.append((index, name, aggregate))
    image_property = settings.get("image")
    image = compiler.column(property_reference(image_property)) if image_property is not None else None
    layout = {
        "type": layout_type, "imageFit": "contain" if settings.get("imageFit") == "contain" else "cover",
        "imageAspectRatio": _bounded(settings.get("imageAspectRatio"), 1, 0.25, 4),
        "cardSize": _bounded(settings.get("cardSize"), 185, 100, 500),
        "columnWidth": _bounded(settings.get("columnWidth"), 260, 100, 800),
        "indentProperties": settings.get("indentProperties") is True
    }
    if layout_type == "table":
        height = settings.get("rowHeight")
        layout["rowHeight"] = height if height in ("short", "medium", "tall", "extra-tall", 1, 2, 3, 4) else "short"
    if layout_type == "list":
        marker, separator = settings.get("marker"), settings.get("separator")
        layout["marker"] = marker if marker in ("bullet", "number", "none") else "bullet"
        layout["separator"] = separator[:32] if isinstance(separator, str) else ", "
    markers = []
    if layout_type == "map":
        markers = [compiler.column(property_reference(settings[key])) if settings.get(key) else "NULL"
                   for key in ("coordinates", "markerIcon", "markerColor")]
        low = _bounded(settings.get("minZoom"), 0, 0, 22)
        high = _bounded(settings.get("maxZoom"), 22, low, 22)
        layout.update(center=coordinates(settings.get("center")), minZoom=low, maxZoom=high,
                      defaultZoom=_bounded(settings.get("defaultZoom"), None, low, high),
                      mapHeight=_bounded(settings.get("mapHeight"), 420, 120, 1200))
        for key in ("mapTiles", "mapTilesDark"):
            tiles = settings.get(key)
            if isinstance(tiles, str) or isinstance(tiles, list) and all(isinstance(item, str) for item in tiles):
                layout[key] = tiles
    if layout_type == "table" and isinstance(settings.get("columnSize"), dict):
        sizes = {property_reference(prop): width for prop, width in settings["columnSize"].items() if prop.strip()}
        layout["columnSize"] = {prop: width for prop in columns
                                if (width := column_width(sizes.get(property_reference(prop)))) is not None}
    return Table([item.get("name", "Table") for item in views], view, columns, labels, fields, where,
                 ", ".join([*ordering, "path"]), limit, compiler.params, compiler,
                 layout, group, group_property, group_order, group_sort, summaries, image, markers)


def _summaries(db, spec, where, params, buckets):
    if not spec.summaries or not buckets:
        return []
    bucket = spec.group or "'null'"
    fields = ", ".join(f"{spec.fields[index]} AS s{index}" for index, _, _ in spec.summaries)
    aggregates = ", ".join(sql for _, _, sql in spec.summaries)
    limit = "LIMIT :view_limit" if spec.limit else ""
    names = [f"bucket{i}" for i in range(len(buckets))]
    bindings = dict(params, **dict(zip(names, buckets)), view_limit=spec.limit)
    wanted = ", ".join(f":{name}" for name in names)
    rows = db.execute(f"""WITH matching AS (
                              SELECT path, {bucket} AS bucket, {fields}
                              FROM entries AS entry WHERE {where} ORDER BY {spec.order} {limit}
                          )
                          SELECT bucket, {aggregates} FROM matching
                          WHERE bucket IN ({wanted}) GROUP BY bucket""", bindings)
    return [{"group": _decode(row[0]), "values": [
        {"index": index, "label": label,
         "value": _decode(value) if sql.startswith("base_custom(") else
                  value if not isinstance(value, float) or math.isfinite(value) else None}
        for (index, label, sql), value in zip(spec.summaries, tuple(row)[1:])
    ]} for row in rows]


def _group_key(encoded):
    value = _decode(encoded)
    if isinstance(value, dict) and value.get("$link") in ("note", "url") and isinstance(value.get("key"), str):
        identity = value.get("target") or value["key"]
        value["label"] = value["key"] = identity
        if value.get("target"):
            value.pop("fragment", None)
    return _json(value)


def _visible_text(value):
    if isinstance(value, LinkValue):
        return _visible_text(value.label)
    if isinstance(value, DisplayValue):
        return _visible_text(value.content)
    if isinstance(value, dict) and "tag" in value and "children" in value:
        return _visible_text(value["children"])
    if isinstance(value, list):
        return " ".join(map(_visible_text, value))
    return stringify(value)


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
        self.summary_bytes = 0
        self.row = lru_cache(maxsize=32)(self.evaluation)
        self.value = lru_cache(maxsize=256)(self.value)

    def evaluation(self, path):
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

    def summary_aggregate(self):
        runtime = self

        class Custom:
            def __init__(self):
                self.items = []
                self.slot = None
                self.bytes = 0

            def step(self, path, value_slot, summary_slot):
                if len(self.items) >= 10000:
                    runtime.error = VoiceError("A custom summary can calculate up to 10,000 rows. Narrow this view.")
                    raise runtime.error
                self.slot = summary_slot
                item = runtime.value(value_slot, path)
                size = len(_json(wire(item)))
                runtime.summary_bytes += size
                self.bytes += size
                if runtime.summary_bytes > 8 * 1024**2:
                    runtime.error = VoiceError("Custom summaries exceed the query memory limit. Narrow the view.")
                    raise runtime.error
                self.items.append(item)

            def finalize(self):
                try:
                    if runtime.error:
                        raise runtime.error
                    evaluation = runtime.evaluation(runtime.context)
                    result = evaluation.value(runtime.compiler.nodes[self.slot], {"values": self.items})
                    return _json(wire(result, runtime.rich))
                except (VoiceError, TimeoutError) as exc:
                    runtime.error = exc if isinstance(exc, VoiceError) else VoiceError(
                        "A regular expression in this Base took too long.")
                    raise runtime.error
                except (ArithmeticError, ValueError, OSError):
                    return None
                finally:
                    runtime.summary_bytes -= self.bytes

        return Custom


def query(store, root, base, *, view=0, page=0, sort=None, editing=False, context=None, seed=None,
          source=None, search="", export=False):
    if type(page) is not int or not 0 <= page <= 2**31 - 1:
        raise VoiceError("Choose a valid results page.")
    try:
        if source is None:
            definition, base_revision = _definition(store, root, base)
        else:
            if not isinstance(source, str) or not context:
                raise VoiceError("Supply the text of the inline Base and its host file.")
            encoded = source.encode("utf-8")
            if len(encoded) > YAML_LIMIT:
                raise VoiceError("A Base definition must fit within 64 KiB.")
            definition, base_revision = mapping(encoded, "Base definition"), None
        spec = table(definition, view, sort)
        if not isinstance(search, str) or len(search) > 1024:
            raise VoiceError("Use up to 1,024 characters to search Base results.")
        search_slots = [int(spec.compiler.slot(property_reference(column))) for column in spec.columns] if search else []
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
        db.create_aggregate("base_custom", 3, runtime.summary_aggregate())
        db.create_function("base_value", 2, runtime.encode, deterministic=True)
        db.create_function("base_sort", 2, runtime.sort, deterministic=True)
        db.create_function("base_test", 2, runtime.test, deterministic=True)
        db.create_function("base_group", 1, _group_key, deterministic=True)
        ranks = None
        if spec.group_order is not None:
            ranks = {}
            for value in spec.group_order:
                normalized = values.property_value(context or base, value)
                key = _group_key(_json(wire(normalized, editing)))
                ranks.setdefault(key, (len(ranks), value))
            db.create_function("base_group_rank", 1, lambda key: ranks.get(key, (None,))[0], deterministic=True)
        where = "root=:root"
        if spec.where:
            where += f" AND {spec.where}"
        params = dict(spec.params, root=root)
        all_groups = where
        if search_slots:
            term = search.casefold()
            db.create_function("base_search", 1, lambda path: any(
                term in _visible_text(runtime.value(slot, path)).casefold() for slot in search_slots), deterministic=True)
            where += " AND base_search(path)"
        if ranks is not None:
            where += f" AND base_group_rank({spec.group}) IS NOT NULL"
        try:
            language = spec.compiler.language
            for needed, column, label in ((language.uses_tags, "tags", "Tag"),
                                          (language.uses_backlinks, "link_digest", "Backlink"),
                                          (language.uses_links, "outgoing", "Link")):
                if needed:
                    values.require_index(column, label)
            groups = []
            if spec.group and not export and (editing or spec.layout["type"] == "kanban"):
                group_rows = db.execute(
                    f"""SELECT {spec.group} AS value FROM entries AS entry WHERE {all_groups}
                        GROUP BY value ORDER BY {spec.group_sort}, value LIMIT 1025""", params)
                group_bytes = 0
                for (encoded_group,) in group_rows:
                    group_bytes += len(encoded_group.encode("utf-8"))
                    if len(groups) >= 1024 or group_bytes > 2 * 1024**2:
                        raise VoiceError("Narrow the view to fewer or smaller groups.")
                    groups.append(_decode(encoded_group))
            total = db.execute(f"SELECT count(*) FROM entries AS entry WHERE {where}", params).fetchone()[0]
            if spec.limit is not None:
                total = min(total, spec.limit)
            unpaged = export or spec.layout["type"] == "map"
            if unpaged and total > 10000:
                raise VoiceError("Set a view limit or narrow filters to show up to 10,000 results at once.")
            page_size = max(PAGE_SIZE, total) if unpaged else PAGE_SIZE
            page = min(page, max(0, (total - 1) // page_size))
            offset = page * page_size
            params.update(offset=offset, count=min(page_size, total - offset))
            markers = spec.markers or ("NULL", "NULL", "NULL")
            fields = ", ".join((spec.group or "'null'", spec.image or "'null'", *markers, *spec.fields))
            rows = db.execute(f"""SELECT path, {fields} FROM entries AS entry WHERE {where}
                                  ORDER BY {spec.order} LIMIT :count OFFSET :offset""", params)
            records = []
            buckets = {}
            size = 0
            for path, group, image, coordinate, icon, color, *cells in rows:
                size += sum(len(value.encode("utf-8")) for value in
                            (path, group, image, coordinate, icon, color, *cells) if isinstance(value, str))
                if size > 8 * 1024**2:
                    raise VoiceError("This Base result is too large. Narrow the view or reduce its properties.")
                row = {"path": path, "values": [_decode(value) for value in cells]}
                if spec.group:
                    row["group"] = _decode(group)
                    buckets[group] = None
                if image and (cover := values.cover(path, _decode(image))):
                    row["cover"] = cover
                if coordinate and (position := coordinates(_decode(coordinate))):
                    row["marker"] = {"coordinates": position, "icon": _decode(icon), "color": _decode(color)}
                if posixpath.splitext(path)[1].lower() not in MARKDOWN_TYPES:
                    row["attachment"] = True
                records.append(row)
            summaries = [] if export else _summaries(db, spec, where, params, list(buckets) if spec.group else ["null"])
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
        "revision": record[0], "page": page, "pageSize": page_size, "total": total, "rows": records,
        "layout": spec.layout, "grouped": spec.group is not None, "summaries": summaries}
    if spec.group:
        result["groupProperty"] = spec.group_property
        result["availableGroups"] = groups
        if ranks is not None:
            result["groupOrder"] = [{"value": value, "key": _decode(key)} for key, (_, value) in ranks.items()]
    if editing:
        result["baseRevision"] = base_revision
        for column in result["columns"]:
            _, namespace, name = property_reference(column["property"])
            if namespace == "note":
                column["noteProperty"] = name
    return result
