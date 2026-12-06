"""Build and query a committed Python code graph without a UI or a provider."""

import argparse
from collections import Counter
from contextlib import closing
from functools import lru_cache
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
from time import time

from .code_graph_model import is_core, link, neighborhood
from .code_graph_parse import decode_python, parse_python
from .contracts import VoiceError


VERSION = 3
SOURCE_ROOTS = ("src/voice_harness", "tests")
MAX_SOURCE = 1024 * 1024
OID = re.compile(r"[a-f0-9]{40}(?:[a-f0-9]{24})?")


class Cancelled(Exception):
    """The operator stopped the current index build."""


def git(root, *args, data=b""):
    env = {key: value for key, value in os.environ.items() if not key.upper().startswith("GIT_")}
    env.update(GIT_NO_REPLACE_OBJECTS="1", GIT_NO_LAZY_FETCH="1", GIT_ALLOW_PROTOCOL="", GIT_TERMINAL_PROMPT="0")
    try:
        result = subprocess.run(
            ["git", "-c", "core.fsmonitor=false", "-C", str(root), *args],
            input=data, capture_output=True, timeout=8, env=env,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except FileNotFoundError:
        raise VoiceError("Install Git to index committed source.") from None
    except (OSError, subprocess.TimeoutExpired):
        raise VoiceError("Git was unavailable or timed out while reading committed source.") from None
    if result.returncode:
        raise VoiceError("Git could not read that local commit or object.")
    return result.stdout


def resolve_commit(root, revision):
    if (not isinstance(revision, str) or not revision or len(revision) > 200
            or any(ord(char) < 33 or ord(char) == 127 for char in revision)
            or any(char in revision for char in "~^:") or "@{" in revision):
        raise VoiceError("Enter HEAD, a local Git ref, or a commit SHA.")
    if git(root, "rev-parse", "--show-prefix").strip():
        raise VoiceError("Choose the repository root to index committed source.")
    commit = git(root, "rev-parse", "--verify", "--end-of-options", revision + "^{commit}").decode("ascii").strip()
    if not OID.fullmatch(commit):
        raise VoiceError("Git did not return a commit SHA.")
    return commit


def committed_files(root, commit):
    files, unavailable, skipped = {}, {}, []
    tree = git(root, "ls-tree", "-rlz", "--full-tree", commit, "--", *SOURCE_ROOTS)
    for row in tree.split(b"\0"):
        if not row:
            continue
        header, encoded = row.split(b"\t", 1)
        mode, kind, oid, size = header.decode("ascii").split()
        if not encoded.endswith(b".py"):
            continue
        try:
            path = encoded.decode("utf-8")
        except UnicodeDecodeError:
            skipped.append({"kind": "coverage", "label": "Skipped a source path with invalid UTF-8.",
                            "path": None, "line": None})
            continue
        if mode not in ("100644", "100755") or kind != "blob" or int(size) > MAX_SOURCE:
            unavailable[path] = oid
            reason = "Python file exceeds 1 MiB" if mode in ("100644", "100755") else "Python path is not a regular file"
            skipped.append({"kind": "coverage", "label": f"{reason} · {path}",
                            "path": path, "line": 1, "sourceAvailable": False})
        else:
            files[path] = oid
    return files, unavailable, skipped


def read_blobs(root, oids):
    binary = git(root, "cat-file", "--batch", data=("".join(oid + "\n" for oid in oids)).encode("ascii"))
    position = 0
    for oid in oids:
        end = binary.find(b"\n", position)
        header = binary[position:end].split()
        if end < 0 or len(header) != 3 or header[:2] != [oid.encode(), b"blob"]:
            raise VoiceError("Git could not read an indexed source blob.")
        size = int(header[2])
        position = end + 1 + size
        if size > MAX_SOURCE or binary[position:position + 1] != b"\n":
            raise VoiceError("Git returned an invalid source blob.")
        yield oid, binary[end + 1:position]
        position += 1


def json_text(value):
    return json.dumps(value, separators=(",", ":"), ensure_ascii=True)


class CodeGraph:
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.database = self.root / "var" / "code-graph" / "index.sqlite3"
        self.load_snapshot = lru_cache(maxsize=3)(self._load_snapshot)

    def connect(self):
        return closing(sqlite3.connect(self.database, timeout=5))

    def prepare(self):
        self.database.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db, db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("""CREATE TABLE IF NOT EXISTS parse
                          (version INTEGER, oid TEXT, facts TEXT, PRIMARY KEY(version, oid))""")
            db.execute("""CREATE TABLE IF NOT EXISTS snapshot
                          (version INTEGER, commit_sha TEXT, created REAL, metadata TEXT, data TEXT,
                           PRIMARY KEY(version, commit_sha))""")

    def list(self):
        if not self.database.is_file():
            return []
        with self.connect() as db:
            if not db.execute("SELECT 1 FROM sqlite_master WHERE name='snapshot'").fetchone():
                return []
            rows = db.execute("""SELECT metadata FROM snapshot WHERE version = ?
                                 ORDER BY created DESC LIMIT 100""", (VERSION,)).fetchall()
        return [json.loads(row[0]) for row in rows]

    def build(self, revision, progress=lambda **_: None, cancelled=lambda: False, finalize=lambda **_: None):
        def check_cancelled():
            if cancelled():
                raise Cancelled

        progress(stage="Resolving commit")
        commit = resolve_commit(self.root, revision)
        check_cancelled()
        progress(stage="Reading commit tree", commit=commit)
        self.prepare()
        with self.connect() as db, db:
            saved = db.execute("SELECT metadata FROM snapshot WHERE version=? AND commit_sha=?",
                               (VERSION, commit)).fetchone()
            if saved:
                check_cancelled()
                finalize(commit=commit)
                db.execute("UPDATE snapshot SET created=? WHERE version=? AND commit_sha=?",
                           (time(), VERSION, commit))
        if saved:
            return {**json.loads(saved[0]), "parsed": 0}
        files, unavailable, skipped = committed_files(self.root, commit)
        oids = list(dict.fromkeys(files.values()))
        facts, parsed = {}, 0
        for offset in range(0, len(oids), 24):
            check_cancelled()
            batch = oids[offset:offset + 24]
            placeholders = ",".join("?" for _ in batch)
            with self.connect() as db:
                cached = db.execute(f"SELECT oid, facts FROM parse WHERE version=? AND oid IN ({placeholders})",
                                    (VERSION, *batch)).fetchall()
            facts.update((oid, json.loads(value)) for oid, value in cached)
            missing = [oid for oid in batch if oid not in facts]
            if missing:
                rows = []
                for oid, data in read_blobs(self.root, missing):
                    check_cancelled()
                    facts[oid] = parse_python(data)
                    rows.append((VERSION, oid, json_text(facts[oid])))
                with self.connect() as db, db:
                    db.executemany("INSERT OR IGNORE INTO parse VALUES (?, ?, ?)", rows)
                parsed += len(rows)
            progress(stage="Reading Python facts", checked=len(facts), total=len(oids))
        check_cancelled()
        progress(stage="Linking and laying out graph", checked=len(oids), total=len(oids))
        snapshot = link(files, {path: facts[oid] for path, oid in files.items()}, list(SOURCE_ROOTS))
        snapshot["commitFiles"] = files | unavailable
        snapshot["findings"].extend(skipped)
        metadata = {"commit": commit, "files": len(files), "symbols": len(snapshot["nodes"]) - len(files),
                    "findings": len(snapshot["findings"]), "created": time()}
        encoded = json_text(snapshot)
        check_cancelled()
        finalize(commit=commit, parsed=parsed)
        with self.connect() as db, db:
            db.execute("INSERT OR IGNORE INTO snapshot VALUES (?, ?, ?, ?, ?)",
                       (VERSION, commit, metadata["created"], json_text(metadata), encoded))
        return {**metadata, "parsed": parsed}

    def snapshot(self, commit):
        if not isinstance(commit, str) or not OID.fullmatch(commit) or not self.database.is_file():
            raise VoiceError("Choose an indexed commit.")
        return self.load_snapshot(commit)

    def _load_snapshot(self, commit):
        with self.connect() as db:
            row = db.execute("SELECT data FROM snapshot WHERE version=? AND commit_sha=?", (VERSION, commit)).fetchone()
        if row is None:
            raise VoiceError("Build this commit's index first.")
        return json.loads(row[0])

    def query(self, data):
        action = data.get("action")
        commit = data.get("commit")
        current = self.snapshot(commit)
        if action == "view":
            focus = data.get("focus")
            depth = data.get("depth", 1)
            if focus is None:
                return current["graph"]
            if (not isinstance(focus, str) or focus not in current["nodes"]
                    or type(depth) is not int or not 1 <= depth <= 3):
                raise VoiceError("Choose an indexed node and a depth of one to three.")
            return neighborhood(current, focus, depth)
        if action == "detail":
            return detail(current, data.get("node"), data.get("edge"), page_offset(data))
        if action == "search":
            query = data.get("text", "")
            if not isinstance(query, str) or len(query) > 200:
                raise ValueError
            query = query.strip().casefold()
            matches = [node for node in current["nodes"].values()
                       if query in node["label"].casefold() or query in node["path"].casefold()]
            matches.sort(key=lambda node: (node["label"].casefold() != query, node["kind"] != "module",
                                           node["label"].casefold(), node["path"], node["line"]))
            return page([{**node, "node": node["id"]} for node in matches], page_offset(data))
        if action == "findings":
            return page(current["findings"], page_offset(data))
        if action == "candidates":
            called = {edge["to"] for edge in current["edges"] if edge["kind"] == "call"}
            candidates = [{"label": node["label"], "node": key, "kind": "review candidate"}
                          for key, node in current["nodes"].items()
                          if key not in called and node["kind"] == "function"
                          and node["label"].rsplit(".", 1)[-1].startswith("_")
                          and not node["label"].rsplit(".", 1)[-1].startswith("__")]
            return page(candidates, page_offset(data))
        if action == "compare":
            return compare(self.snapshot(data.get("base")), current, page_offset(data))
        if action == "source":
            path, line = data.get("path"), data.get("line")
            if not isinstance(path, str) or path not in current["files"] or type(line) is not int or line < 1:
                raise VoiceError("Choose a source location in this commit.")
            _, raw = next(read_blobs(self.root, [current["files"][path]]))
            try:
                lines = decode_python(raw).replace("\r\n", "\n").replace("\r", "\n").split("\n")
            except (UnicodeError, SyntaxError, LookupError):
                raise VoiceError("Could not decode this committed Python file.") from None
            first = max(1, min(len(lines), line) - 12)
            return {"commit": commit, "path": path, "line": line, "first": first,
                    "lines": [text[:1000] for text in lines[first - 1:first + 23]]}
        raise ValueError


def page_offset(data):
    value = data.get("offset", 0)
    if type(value) is not int or value < 0:
        raise ValueError
    return value


def page(items, offset, limit=30):
    return {"items": items[offset:offset + limit], "total": len(items), "offset": offset}


def detail(snapshot, key, edge_id, offset):
    nodes, edges = snapshot["nodes"], snapshot["edges"]
    if type(edge_id) is int and 0 <= edge_id < len(edges):
        edge = edges[edge_id]
        return {"title": f"{nodes[edge['from']]['label']} → {nodes[edge['to']]['label']}",
                "kind": edge["kind"], **page(edge["sites"], offset)}
    if not isinstance(key, str) or key not in nodes:
        raise VoiceError("Choose a node or edge in this graph.")
    node = nodes[key]
    items = []
    for edge in edges:
        if key in (edge["from"], edge["to"]):
            outgoing = edge["from"] == key
            other = nodes[edge["to"] if outgoing else edge["from"]]
            items.append({"label": other["label"], "node": other["id"], "edge": edge["id"],
                          "kind": edge["kind"], "direction": "outgoing" if outgoing else "incoming",
                          "confidence": edge["confidence"]})
    identified_incoming = any(edge["to"] == key and edge["kind"] == "call" for edge in edges)
    if node["kind"] == "module":
        items.extend({"label": member["label"], "node": member["id"], "kind": member["kind"]}
                     for member in nodes.values() if member["path"] == key and member["id"] != key)
    items.extend(snapshot["references"].get(key, []))
    return {"title": node["label"], "kind": node["kind"], "source": node,
            "noKnownCallers": node["kind"] == "function" and not identified_incoming, **page(items, offset)}


def compare(base, current, offset):
    before, after = base["commitFiles"], current["commitFiles"]
    items = [{"kind": "deleted" if path not in after else "added" if path not in before else "changed",
              "label": path, "path": path if path in after else None, "line": 1,
              "sourceAvailable": path in current["files"]}
             for path in sorted(before.keys() | after.keys()) if before.get(path) != after.get(path)]
    old_imports = {(edge["from"], edge["to"]): edge for edge in base["edges"] if edge["kind"] == "import"}
    new_imports = {(edge["from"], edge["to"]): edge for edge in current["edges"] if edge["kind"] == "import"}
    for pair, edge in new_imports.items():
        if pair not in old_imports:
            items.append({"kind": "new import", "label": f"{edge['from']} → {edge['to']}",
                          "edge": edge["id"], **edge["sites"][0]})
    for source, target in sorted(old_imports.keys() - new_imports.keys()):
        items.append({"kind": "removed import", "label": f"{source} → {target}"})
    baseline = Counter((item["kind"], item["path"], item["label"]) for item in base["findings"])
    for item in current["findings"]:
        key = item["kind"], item["path"], item["label"]
        if baseline[key]:
            baseline[key] -= 1
        else:
            items.append(item)
    return page(items, offset)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument("--check", action="store_true", help="Fail for core import violations or incomplete core coverage.")
    parser.add_argument("revision", nargs="?", default="HEAD")
    args = parser.parse_args(argv)
    try:
        index = CodeGraph(args.root)
        report = index.build(args.revision)
        if args.check:
            findings = index.snapshot(report["commit"])["findings"]
            report["violations"] = [item for item in findings if item["kind"] == "boundary"]
            report["incompleteCore"] = [item for item in findings
                                        if item["kind"] == "coverage" and (item["path"] is None or is_core(item["path"]))]
        print(json_text(report))
        if report.get("incompleteCore"):
            return 2
        return int(bool(report.get("violations")))
    except (VoiceError, OSError, sqlite3.Error) as exc:
        parser.exit(2, f"{exc}\n")


if __name__ == "__main__":
    raise SystemExit(main())
