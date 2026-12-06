"""Link per-file facts and lay out bounded graph projections."""

from collections import defaultdict, deque
from graphlib import TopologicalSorter
from pathlib import PurePosixPath


NODE_WIDTH = 174
NODE_HEIGHT = 34
COLUMN_GAP = 242
FOCUS_LIMIT = 90
CORE = {"call", "harness", "contracts", "work_store", "work_types", "admission", "events"}
ADAPTERS = {"playback", "recognizer", "window", "engine", "workspace_app", "workspace_window",
            "monitor_ipc", "monitor", "phone", "audio_devices"}


def module_name(path):
    parts = PurePosixPath(path).with_suffix("").parts
    parts = parts[1:] if parts[0] == "src" else parts
    return ".".join(parts[:-1] if parts[-1] == "__init__" else parts)


def is_core(path):
    module = module_name(path)
    return module.startswith("voice_harness.") and module.rsplit(".", 1)[-1] in CORE


def import_base(module, package, level, target):
    if not level:
        return target
    parts = module.split(".") if package else module.split(".")[:-1]
    if level > len(parts):
        return ""
    return ".".join([*parts[:len(parts) - level + 1], *([target] if target else [])])


def components(nodes, edges):
    outgoing, incoming = defaultdict(list), defaultdict(list)
    for source, target in edges:
        outgoing[source].append(target)
        incoming[target].append(source)
    seen, order = set(), []
    for node in nodes:
        if node in seen:
            continue
        seen.add(node)
        stack = [(node, iter(outgoing[node]))]
        while stack:
            current, children = stack[-1]
            child = next(children, None)
            if child is None:
                order.append(current)
                stack.pop()
            elif child not in seen:
                seen.add(child)
                stack.append((child, iter(outgoing[child])))
    groups, assigned = [], {}
    for node in reversed(order):
        if node in assigned:
            continue
        index = len(groups)
        assigned[node] = index
        stack, group = [node], []
        while stack:
            current = stack.pop()
            group.append(current)
            for child in incoming[current]:
                if child not in assigned:
                    assigned[child] = index
                    stack.append(child)
        groups.append(sorted(group))
    return groups, assigned


def layout(nodes, edges, focus=None):
    if not nodes:
        return {"nodes": [], "edges": [], "width": 1, "height": 1, "focus": focus}
    pairs = [(edge["from"], edge["to"]) for edge in edges]
    groups, assigned = components(sorted(nodes), pairs)
    parents = {index: set() for index in range(len(groups))}
    for source, target in pairs:
        left, right = assigned[source], assigned[target]
        if left != right:
            parents[right].add(left)
    ranks, columns, positions = {}, defaultdict(list), {}
    for index in TopologicalSorter(parents).static_order():
        ranks[index] = max((ranks[parent] + 1 for parent in parents[index]), default=0)
        columns[ranks[index]].extend(groups[index])
    for column, members in columns.items():
        for row, key in enumerate(sorted(members)):
            positions[key] = (24 + column * COLUMN_GAP, 26 + row * 52)
    shapes = [{**nodes[key], "x": x, "y": y} for key, (x, y) in positions.items()]
    routes = []
    for edge in edges:
        source, target = edge["from"], edge["to"]
        sx, sy = positions[source]
        tx, ty = positions[target]
        start, end = [sx + NODE_WIDTH, sy + NODE_HEIGHT / 2], [tx, ty + NODE_HEIGHT / 2]
        if source == target:
            end = [sx + NODE_WIDTH / 2, sy]
            route = [start, [start[0] + 19, start[1]], [start[0] + 19, sy - 12],
                     [end[0], sy - 12], end]
        elif sx == tx:
            end = [tx + NODE_WIDTH, ty + NODE_HEIGHT / 2]
            bend = start[0] + (17 if sy < ty else 29)
            route = [start, [bend, start[1]], [bend, end[1]], end]
        elif tx - sx > COLUMN_GAP:
            lane = 7 + 4 * (edge["id"] % 4)
            left, right = start[0] + 20, end[0] - 20
            route = [start, [left, start[1]], [left, lane], [right, lane], [right, end[1]], end]
        else:
            middle = (start[0] + end[0]) / 2
            route = [start, [middle, start[1]], [middle, end[1]], end]
        routes.append({**edge, "points": route})
    return {"nodes": shapes, "edges": routes, "width": max(x for x, _ in positions.values()) + 224,
            "height": max(y for _, y in positions.values()) + 63, "focus": focus}


def link(files, facts, root):
    modules = {module_name(path): path for path in files}
    bare_tests = {PurePosixPath(path).stem: path for path in files if path.startswith("tests/")}
    nodes, edges, references, findings = {}, {}, defaultdict(list), []

    def add_edge(kind, source, target, file, line, confidence="static"):
        key = (kind, source, target)
        edge = edges.setdefault(key, {"id": len(edges), "kind": kind, "from": source, "to": target,
                                      "confidence": confidence, "sites": []})
        if confidence == "static":
            edge["confidence"] = confidence
        site = {"path": file, "line": line, "confidence": confidence}
        if not edge["sites"] or edge["sites"][-1] != site:
            edge["sites"].append(site)
        return edge

    def lookup(name, path):
        return modules.get(name) or (bare_tests.get(name) if path.startswith("tests/") else None)

    def has_export(provider, path, level, name, imported):
        if not provider or not imported:
            return False
        exports = facts[provider]["exports"]
        return imported in exports and (provider != path or exports[imported] != ["import", level, name, imported])

    def resolve(path, target, parts, budget=12):
        if not target or not budget:
            return None
        if target[0] in ("local", "inferred"):
            if len(parts) == 1:
                return f"{path}::{target[1]}"
            member = facts[path]["members"].get(target[1], {}).get(parts[1])
            if member and member[0] == "local":
                return resolve(path, member, parts[1:], budget - 1)
            return None
        _, level, name, imported = target
        base = import_base(module_name(path), path.endswith("/__init__.py"), level, name)
        if not base:
            return None
        provider = lookup(base, path)
        if has_export(provider, path, level, name, imported):
            return resolve(provider, facts[provider]["exports"][imported], [imported, *parts[1:]], budget - 1)
        chain = [*base.split("."), *([imported] if imported else []), *parts[1:]]
        for count in range(len(chain) - 1, 0, -1):
            provider = lookup(".".join(chain[:count]), path)
            if provider and not (provider == path and count == len(base.split(".")) and imported):
                remaining = chain[count:]
                binding = facts[provider]["exports"].get(remaining[0])
                if binding:
                    return resolve(provider, binding, remaining, budget - 1)
        return None

    for path in files:
        nodes[path] = {"id": path, "label": module_name(path), "kind": "module", "path": path, "line": 1}
        for symbol in facts[path]["symbols"]:
            key = f"{path}::{symbol['key']}"
            nodes[key] = {"id": key, "label": symbol["name"], "kind": symbol["kind"],
                          "path": path, "line": symbol["line"]}
    for path in files:
        module = module_name(path)
        for level, name, imported, line in facts[path]["imports"]:
            base = import_base(module, path.endswith("/__init__.py"), level, name)
            provider = lookup(base, path)
            target = provider
            if imported and base and not has_export(provider, path, level, name, imported):
                target = lookup(f"{base}.{imported}", path) or provider
            label = f"{base}.{imported}" if imported and base else base or imported
            if target and target != path:
                add_edge("import", path, target, path, line)
            else:
                references[path].append({"kind": "import", "label": label, "path": path, "line": line})
            if is_core(path):
                dependency = module_name(target) if target else label
                forbidden = (base.split(".")[0] in {"PyQt6", "PySide6", "sounddevice", "winreg"}
                             or any(dependency.startswith(f"voice_harness.{item}.")
                                    or dependency == f"voice_harness.{item}" for item in ADAPTERS))
                if forbidden:
                    findings.append({"kind": "boundary", "label": f"Core imports {label}", "path": path, "line": line})
        for scope, binding, parts, line in facts[path]["calls"]:
            source = f"{path}::{scope}" if scope else path
            target = resolve(path, binding, parts)
            if target in nodes:
                confidence = "inferred" if binding[0] == "inferred" else "static"
                add_edge("call", source, target, path, line, confidence)
            else:
                references[source].append({"kind": "call", "label": ".".join(parts) or "Computed callable",
                                           "path": path, "line": line})
        if facts[path]["error"]:
            findings.append({"kind": "coverage", "label": facts[path]["error"], "path": path, "line": 1})
    imports = [edge for edge in edges.values() if edge["kind"] == "import"]
    groups, assigned = components(files, [(edge["from"], edge["to"]) for edge in imports])
    for edge in imports:
        index = assigned[edge["from"]]
        if index == assigned[edge["to"]] and len(groups[index]) > 1:
            findings.append({"kind": "cycle", "label": f"Import cycle via {edge['to']}", **edge["sites"][0]})
    graph = layout({path: nodes[path] for path in files}, [edge_shape(edge) for edge in imports])
    return {"files": files, "nodes": nodes, "edges": list(edges.values()), "references": dict(references),
            "findings": findings, "graph": graph, "root": root}


def edge_shape(edge):
    return {key: value for key, value in edge.items() if key != "sites"}


def neighborhood(snapshot, focus, depth):
    adjacent = defaultdict(list)
    for edge in snapshot["edges"]:
        adjacent[edge["from"]].append(edge)
        adjacent[edge["to"]].append(edge)
    keys, queue, truncated = {focus}, deque([(focus, 0)]), False
    while queue:
        current, distance = queue.popleft()
        if distance >= depth:
            continue
        for edge in adjacent[current]:
            other = edge["to"] if edge["from"] == current else edge["from"]
            if other not in keys:
                if len(keys) >= FOCUS_LIMIT:
                    truncated = True
                    continue
                keys.add(other)
                queue.append((other, distance + 1))
    edges = [edge_shape(edge) for edge in snapshot["edges"] if edge["from"] in keys and edge["to"] in keys]
    graph = layout({key: snapshot["nodes"][key] for key in keys}, edges, focus)
    return {**graph, "truncated": truncated}
