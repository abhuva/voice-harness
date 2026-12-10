from io import BytesIO
from datetime import datetime
import json
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic, sleep
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from voice_harness.admission import Admission
from voice_harness.bases_edit import (change_cells, change_configuration, change_layout, change_note_property, configuration,
                                      create_base, create_note, embedded_base, move_card, note_property, properties,
                                      suggestions)
from voice_harness.bases_dates import Duration, offset
from voice_harness.bases_index import BasesRunner, RootWatch, Scan, describe, walk
from voice_harness.bases_query import list_views, query
from voice_harness.bases_store import BasesStore
from voice_harness.bases_values import LinkValue, ViewValues, wire
from voice_harness.bases_yaml import base_yaml, frontmatter
from voice_harness.contracts import VoiceError
from voice_harness.harness import Harness
from voice_harness.local_file_updates import DocumentChanged
from voice_harness.state import State
from voice_harness.work_store import Work
from voice_harness.work_types import Lineage, WorkRequest


BASE = """filters:
  and:
    - 'file.inFolder("Projects")'
    - 'note.tags.contains("active")'
formulas:
  doubled: 'if(note.open, note.score * 2, 0)'
properties:
  formula.doubled:
    displayName: Score
  due date:
    displayName: Due
views:
  - type: table
    name: Open
    filters: 'open == true'
    order:
      - file.name
      - formula.doubled
      - note["due date"]
      - file.ext
    sort:
      - property: formula.doubled
        direction: DESC
  - type: table
    name: Closed
    filters:
      not:
        - 'open == true'
    order: [file.path]
"""


class BasesTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.vault = self.root / "vault"
        self.vault.mkdir()
        self.store = BasesStore(self.root / "var")
        self.ident = self.store.add(str(self.vault))
        self.job = Work(Lineage("workflow", "job"), WorkRequest("bases.index"))

    def write(self, name, content):
        path = self.vault / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        return path

    def scan(self):
        from time import time_ns

        scan = Scan(self.ident, self.vault, walk(self.store, self.vault), time_ns())
        while not scan.complete:
            scan.batch(self.store, self.job, Event(), Event())

    def results(self, **kwargs):
        return query(self.store, self.ident, "Tasks.base", **kwargs)

    def wait(self, predicate):
        deadline = monotonic() + 8
        while monotonic() < deadline:
            value = predicate()
            if value:
                return value
            sleep(0.03)
        self.fail("Bases did not reach the expected state.")

    def runner(self, available=lambda: 16 * 1024**3):
        harness = Harness(State(self.store.local), admission=Admission(available=available))
        runner = BasesRunner(self.store, harness)
        runner.start()
        self.addCleanup(self.stop, runner)
        return runner

    def stop(self, runner):
        runner.close()
        self.wait(lambda: runner.stopped)

    def test_frontmatter_is_bounded_and_stops_before_markdown_body(self):
        data = b"\xef\xbb\xbf---\r\ntags: [on, done]\r\nactive: false\r\n---\r\n"
        stream = BytesIO(data + b"#body-tag\n" + b"\xff" * 100000)
        self.assertEqual(frontmatter(stream), {"tags": ["on", "done"], "active": False})
        self.assertEqual(stream.tell(), len(data))
        self.assertEqual(frontmatter(BytesIO(b"# Body\n---\ntags: [invalid]\n---")), {})
        for invalid in (b"---\nfoo: [\n---\n", b"---\na: 1\na: 2\n---\n", b"---\na: 1\n",
                        b"---\na: &ref [1]\nb: *ref\n---\n", b"---\na:" + b" " * 65536):
            with self.subTest(data=invalid[:30]), self.assertRaises(VoiceError):
                frontmatter(BytesIO(invalid))

    def test_query_yaml_types_formulas_nested_paths_and_view_filters(self):
        self.write("Tasks.base", BASE)
        self.write("Projects/small.md", "---\ntags: [active]\nopen: true\nscore: 2\ndue date: 2026-12-10\n---\n")
        self.write("Projects/Sub/large.md", "---\ntags: [active]\nopen: true\nscore: 10\n---\n")
        self.write("Projects/closed.md", "---\ntags: [active]\nopen: false\n---\n")
        self.write("Projects/body.md", "#active\n---\ntags: [active]\n---")
        self.write("Projects/broken.md", "---\ntags: [\n---\n")
        self.write("ProjectsOther/wrong.md", "---\ntags: [active]\nopen: true\nscore: 50\n---\n")
        self.write("Projects/almost.md", "---\ntags: [inactive]\nopen: true\nscore: 100\n---\n")
        self.write(".git/ignored.md", "---\ntags: [active]\n---\n")
        self.write("Projects/attachment.pdf", "not a note")
        self.scan()
        result = self.results()
        self.assertEqual(list_views(self.store, self.ident, "Tasks.base"), ["Open", "Closed"])
        self.assertEqual(result["columns"][1]["label"], "Score")
        self.assertEqual(result["columns"][2]["label"], "Due")
        self.assertEqual([row["values"] for row in result["rows"]],
                         [["large.md", 20, None, "md"], ["small.md", 4, "2026-12-10", "md"]])
        self.assertEqual(self.results(view=1)["rows"], [{"path": "Projects/closed.md", "values": ["Projects/closed.md"]}])
        self.assertEqual(self.results(sort={"property": "formula.doubled", "direction": "ASC"})["rows"][0]["path"],
                         "Projects/small.md")
        status = self.store.status(self.ident)
        self.assertEqual(status["indexed"], 7)
        self.assertEqual(status["issueCount"], 1)
        self.assertEqual(status["issues"][0]["path"], "Projects/broken.md")

    def test_paging_limits_and_explicit_unsupported_syntax(self):
        self.write("Tasks.base", "views: [{type: table, name: Notes, limit: 51}]")
        for number in range(60):
            self.write(f"{number:02d}.md", "body")
        self.scan()
        self.assertEqual(len(self.results()["rows"]), 50)
        self.assertEqual([row["path"] for row in self.results(page=20)["rows"]], ["50.md"])
        for base, expected in (('filters: file.hasTag()', "Unsupported Bases function hasTag"),
                               ('filters: file.unknown.contains("x")', "Unsupported property file.unknown"),
                               ('formulas: {a: formula.b, b: formula.a}\nviews: [{order: [formula.a]}]', "Circular"),
                               ('views: [{type: unknown}]', "table, list, cards, Kanban, or map view")):
            self.write("Tasks.base", base)
            with self.assertRaisesRegex(VoiceError, expected.replace(".", r"\.")):
                self.results()
        with self.assertRaises(VoiceError):
            query(self.store, self.ident, "../outside.base")

    def test_column_layout_persists_per_view_and_keeps_hidden_sort(self):
        source = self.write("Tasks.base", """# Saved Base
filters: 'file.ext == "md"'
properties: {note.status: {displayName: State}}
views:
  - type: table
    order:
    - file.name
    - note.status
    sort: [{property: note.status}]
    columnSize:
      note.status: 240
  - {type: table, name: Other, order: [file.path]} # preserve this view
""")
        self.write("a.md", "---\nstatus: Started\n---\n")
        self.write("b.md", "---\nstatus: Done\npoint value: 5\n---\n")
        self.scan()
        result = self.results(editing=True)
        self.assertEqual(result["layout"]["columnSize"], {"note.status": 240})
        self.assertIn({"property": "note.point value", "label": "point value"},
                      properties(self.store, self.ident, "Tasks.base", 0)["properties"])
        revision = result["baseRevision"]
        result = change_layout(self.store, self.ident, "Tasks.base", 0, {"revision": revision, "order": []})
        self.assertEqual(self.results()["columns"], [])
        self.assertEqual([row["path"] for row in self.results()["rows"]], ["b.md", "a.md"])
        with self.assertRaises(DocumentChanged):
            change_layout(self.store, self.ident, "Tasks.base", 0, {"revision": revision, "order": ["file.name"]})
        result = change_layout(self.store, self.ident, "Tasks.base", 0,
                               {"revision": result["revision"], "order": ["note.status", "file.name"]})
        change_layout(self.store, self.ident, "Tasks.base", 0,
                      {"revision": result["revision"], "property": "file.name", "width": 190})
        self.assertEqual(self.results()["layout"]["columnSize"], {"note.status": 240, "file.name": 190})
        self.assertEqual(self.results(view=1)["columns"][0]["property"], "file.path")
        self.assertIn("order: [file.path]} # preserve this view", source.read_text(encoding="utf-8"))
        with source.open("rb") as stream:
            self.assertEqual(base_yaml(stream)["views"][0]["order"], ["note.status", "file.name"])

    def test_layout_adds_missing_settings_to_default_and_flow_views(self):
        for definition in ("# Default Base\n", "views: [{type: table, name: Tasks,}]\n"):
            with self.subTest(definition=definition):
                self.write("Tasks.base", definition)
                state = self.results(editing=True)
                state = change_layout(self.store, self.ident, "Tasks.base", 0,
                                      {"revision": state["baseRevision"], "property": "file.name", "width": 260})
                self.assertEqual(self.results()["layout"]["columnSize"], {"file.name": 260})
                change_layout(self.store, self.ident, "Tasks.base", 0,
                              {"revision": state["revision"], "order": ["note.title"]})
                self.assertEqual(self.results()["columns"][0]["property"], "note.title")

    def test_cell_edit_preserves_body_unrelated_yaml_and_conflicting_value(self):
        raw = (b'\xef\xbb\xbf---\r\nstatus: Open # state\r\n'
               b'other: |\r\n  keeps this block\r\n---\r\nBody\nMore body\r\n')
        note = self.write("Tasks.md", "")
        note.write_bytes(raw)
        request = note_property(self.store, self.ident, "Tasks.md", "status")
        self.assertEqual(request["kind"], "text")
        changed_body = raw.replace(b"More body", b"External body edit")
        note.write_bytes(changed_body)
        change_note_property(self.store, self.ident, "Tasks.md", "status",
                             {**request, "value": "true"}, None)
        expected = changed_body.replace(b"status: Open", b'status: "true"')
        self.assertEqual(note.read_bytes(), expected)
        with self.assertRaises(DocumentChanged):
            change_note_property(self.store, self.ident, "Tasks.md", "status",
                                 {**request, "value": "Done"}, None)
        self.assertEqual(note.read_bytes(), expected)
        with self.assertRaises(VoiceError):
            note_property(self.store, self.ident, "../outside.md", "status")

    def test_cell_types_and_existing_value_suggestions_use_the_approved_folder(self):
        self.write("Tasks.base", "filters: 'file.inFolder(\"Active\")'")
        note = self.write("Active/a.md", """---
checked: false
count: 2
due: 2026-12-10
timestamp: 2026-12-10 12:00:00+01:00
status: In progress
tags:
  - open
---
Keep the body.
""")
        self.write("Archive/b.md", "---\nstatus: In review\ntags: [done, open]\n---\n")
        missing = self.write("Archive/c.md", "No frontmatter\n")
        self.scan()
        self.assertEqual(suggestions(self.store, self.ident, "status", "text", "irv")["values"], ["In review"])
        self.assertEqual(suggestions(self.store, self.ident, "tags", "list", "")["values"], ["open", "done"])
        self.assertEqual(suggestions(self.store, self.ident, "count", "number", "")["values"], ["2"])
        for prop, kind, value in (("checked", "checkbox", True), ("count", "number", "9007199254740993"),
                                  ("due", "date", "2026-12-11"), ("timestamp", "datetime", "2026-12-11T09:30+01:00"),
                                  ("tags", "list", ["done", "other"])):
            with self.subTest(property=prop):
                request = note_property(self.store, self.ident, "Active/a.md", prop)
                self.assertEqual(request["kind"], kind)
                change_note_property(self.store, self.ident, "Active/a.md", prop, {**request, "value": value}, None)
        with note.open("rb") as stream:
            updated = frontmatter(stream)
            self.assertEqual(updated["count"], 9007199254740993)
            self.assertEqual(updated["timestamp"], "2026-12-11T09:30:00+01:00")
            self.assertEqual(updated["tags"], ["done", "other"])
            self.assertTrue(updated["checked"])
            self.assertEqual(stream.read(), b"Keep the body.\r\n" if os.name == "nt" else b"Keep the body.\n")
        request = note_property(self.store, self.ident, "Archive/c.md", "due")
        self.assertEqual(request["kind"], "date")
        change_note_property(self.store, self.ident, "Archive/c.md", "due",
                             {**request, "value": "2026-12-12"}, None)
        expected = '---\n"due": 2026-12-12\n---\nNo frontmatter\n'.replace("\n", os.linesep)
        self.assertEqual(missing.read_bytes(), expected.encode())

    def test_has_tag_combines_body_and_frontmatter_with_nested_any_match(self):
        self.write("Tasks.base", """filters: 'file.hasTag("active", "#SECOND", "café", "🍎")'
formulas:
  active: 'file.hasTag("active")'
views: [{order: [file.path, formula.active]}]
""")
        self.write("body.md", "Project #ACTIVE/review and #other.")
        self.write("frontmatter.md", '---\ntags: ["#second/child"]\n---\n')
        self.write("unicode.md", "#CAFÉ\n")
        self.write("emoji.md", "#🍎\n")
        self.write("other.md", "#active-old #inactive #123\n")
        self.write("syntax.md", """---
description: "#active"
---
# Active heading
\\#active
`#active` and ``contains ` #second``
```markdown
#active
```
> ~~~
> #second
> ~~~
<!-- hidden
#active -->
%% #second %%
[jump](#active) [external](https://example.test/#café) ![[note#active]]
""")
        self.scan()
        self.assertEqual(self.results()["rows"], [
            {"path": "body.md", "values": ["body.md", True]},
            {"path": "emoji.md", "values": ["emoji.md", False]},
            {"path": "frontmatter.md", "values": ["frontmatter.md", False]},
            {"path": "unicode.md", "values": ["unicode.md", False]},
        ])

    def test_existing_cache_backfills_tags_and_keeps_saved_properties_readable(self):
        self.write("Tasks.base", """filters: 'file.ext == "md"'
views: [{order: [note.status]}]""")
        self.write("note.md", "---\nstatus: saved\n---\n#active\n")
        self.scan()
        with self.store.connect(write=True) as db:
            db.execute("ALTER TABLE entries DROP COLUMN tags")
        self.assertEqual(self.results()["rows"][0]["values"], ["saved"])
        self.write("Tasks.base", 'filters: file.hasTag("active")')
        with self.assertRaisesRegex(VoiceError, "Tag indexing is pending"):
            self.results()
        self.store.prepare()
        with self.assertRaisesRegex(VoiceError, "Tag indexing is pending"):
            self.results()
        self.scan()
        self.assertEqual([row["path"] for row in self.results()["rows"]], ["note.md"])

    def test_body_tag_edit_with_preserved_size_and_mtime_updates_saved_query(self):
        self.write("Tasks.base", 'filters: file.hasTag("new")')
        prefix = "---\nstatus: saved\n---\n" + "A line of Markdown body.\n" * 3000
        note = self.write("note.md", prefix + "#old\n")
        self.scan()
        self.assertEqual(self.results()["total"], 0)
        stat = note.stat()
        self.write("note.md", prefix + "#new\n")
        os.utime(note, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        self.assertEqual((note.stat().st_size, note.stat().st_mtime_ns), (stat.st_size, stat.st_mtime_ns))
        with patch("voice_harness.bases_index.mapping", side_effect=AssertionError("Unchanged YAML reparsed")):
            self.scan()
        self.assertEqual(self.results()["total"], 1)

    def test_interrupted_tag_read_retries_the_same_note_in_the_next_batch(self):
        self.write("Tasks.base", 'filters: file.hasTag("active")')
        note = self.write("note.md", "#active\n")
        scan = Scan(self.ident, self.vault, iter([note]))
        stop = Event()

        def interrupt(_lines, _interrupted):
            stop.set()
            raise InterruptedError

        with patch("voice_harness.bases_index.scan_markdown", side_effect=interrupt):
            scan.batch(self.store, self.job, stop, Event())
        self.assertEqual(self.results()["total"], 0)
        self.assertEqual(scan.examined, 0)

        while not scan.complete:
            scan.batch(self.store, self.job, Event(), Event())
        self.assertEqual([row["path"] for row in self.results()["rows"]], ["note.md"])
        self.assertEqual(scan.examined, 1)

    def test_backlinks_list_and_count_include_body_and_yaml_links_in_saved_table(self):
        self.write("Tasks.base", """filters: 'file.name == "Target.md"'
formulas: {incoming: file.backlinks.length}
views:
  - type: table
    cardSize: 260
    order: [file.path, file.backlinks, formula.incoming]
    sort: [{property: formula.incoming, direction: DESC}]
""")
        self.write("Notes/Target.md", "A self-link [[Notes/Target]].")
        self.write("Archive/Target.md", "A note sharing the same basename.")
        self.write("Notes/local.md", "[[TARGET#Heading|label]] and [repeat](/Notes/Target.md).")
        self.write("source.md", """---
related: ["[[Notes/Target]]", "[archive](Archive/Target.md)"]
---
""")
        self.write("Sub/relative.md", "[link [with detail]](../Notes/Target.md)")
        self.write("Sub/ambiguous.md", "[[Target]]")
        self.write("noise.md", r"""---
related: "[draft] then ](Notes/Target.md)"
---
`[[Notes/Target]]`
%% [[Notes/Target]] %%
\[[Archive/Target]]
[draft] then ](Archive/Target.md)
```md
[[Notes/Target]]
```
[web](https://example.test/Notes/Target.md) [outside](../Notes/Target.md)
""")
        self.scan()
        self.assertEqual(self.results()["rows"], [
            {"path": "Notes/Target.md", "values": [
                "Notes/Target.md", ["Notes/local.md", "Sub/relative.md", "source.md"], 3,
            ]},
            {"path": "Archive/Target.md", "values": ["Archive/Target.md", ["source.md"], 1]},
        ])

    def test_backlinks_resolve_new_targets_and_drop_deleted_sources(self):
        self.write("Tasks.base", """filters: 'file.backlinks.contains("Sub/source.md")'
views: [{order: [file.path]}]
""")
        self.write("Target Note.md", "Original target.")
        body = "[label](Target%20Note.md#heading)"
        source = self.write("Sub/source.md", body)
        self.scan()
        self.assertEqual([row["path"] for row in self.results()["rows"]], ["Target Note.md"])
        self.write("Sub/Target Note.md", "Closer target.")
        self.scan()
        self.assertEqual([row["path"] for row in self.results()["rows"]], ["Sub/Target Note.md"])
        stat = source.stat()
        self.write("Sub/source.md", "[label](/Target%20Note.md)".ljust(len(body)))
        os.utime(source, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        self.scan()
        self.assertEqual([row["path"] for row in self.results()["rows"]], ["Target Note.md"])
        source.unlink()
        self.scan()
        self.assertEqual(self.results()["total"], 0)
        with self.store.connect() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM note_links").fetchone()[0], 0)

    def test_backlinks_backfill_existing_cache(self):
        self.write("Tasks.base", """formulas: {incoming: file.backlinks.length}
filters: 'formula.incoming > 0'
views: [{order: [file.name, formula.incoming]}]
""")
        self.write("target.md", "Target")
        self.write("source.md", "[[target]]")
        self.scan()
        with self.store.connect(write=True) as db:
            db.execute("DELETE FROM note_links")
            db.execute("DROP INDEX entries_link_path")
            db.execute("DROP INDEX entries_link_name")
            for column in ("link_path", "link_name", "link_digest"):
                db.execute(f"ALTER TABLE entries DROP COLUMN {column}")
        with self.assertRaisesRegex(VoiceError, "Backlink indexing is pending"):
            self.results()
        self.store.prepare()
        with self.assertRaisesRegex(VoiceError, "Backlink indexing is pending"):
            self.results()
        self.scan()
        self.assertEqual(self.results()["rows"], [{"path": "target.md", "values": ["target.md", 1]}])

    def test_grouped_summaries_cover_the_limited_view_across_pages(self):
        self.write("Tasks.base", """views:
  - type: table
    order: [file.name, "note.reading-time"]
    groupBy: {property: file.folder, direction: DESC}
    sort: [{property: "note.reading-time", direction: DESC}]
    summaries: {"reading-time": Sum}
    limit: 53
""")
        for number in range(52):
            self.write(f"Z/{number:02d}.md", "---\nreading-time: 2\n---\n")
        self.write("A/one.md", "---\nreading-time: 8\n---\n")
        self.write("A/two.md", "---\nreading-time: 4\n---\n")
        self.scan()
        first, second = self.results(), self.results(page=1)
        self.assertEqual(first["total"], 53)
        self.assertEqual({row["group"] for row in first["rows"]}, {"Z"})
        self.assertEqual(first["summaries"], [
            {"group": "Z", "values": [{"index": 1, "label": "Sum", "value": 104}]},
        ])
        self.assertEqual({row["path"] for row in second["rows"] if row["group"] == "A"}, {"A/one.md"})
        self.assertEqual({group["group"]: group["values"][0]["value"] for group in second["summaries"]},
                         {"A": 8, "Z": 104})

    def test_link_comparison_and_labels_use_resolved_targets(self):
        self.write("Tasks.base", """filters:
  and:
    - 'note.related.contains(link("Topics/Idea", "Ignored for matching"))'
    - 'note.title.contains("label")'
formulas:
  heading: 'file.aslink(note.title)'
  related: 'link("Topics/Idea", "Idea label")'
  external: 'link("https://example.test/guide", "Guide")'
  blocked: 'link("javascript:alert(1)")'
views: [{order: [formula.heading, formula.related, formula.external, formula.blocked]}]
""")
        self.write("Topics/Idea.md", "Destination")
        self.write("source.md", '---\ntitle: Source label\nrelated: ["[[Idea|Obsidian alias]]"]\n---\n')
        self.scan()
        row, = self.results()["rows"]
        self.assertEqual(row["path"], "source.md")
        own, related, external, blocked = row["values"]
        self.assertEqual((own["target"], own["label"]), ("source.md", "Source label"))
        self.assertEqual((related["target"], related["label"]), ("Topics/Idea.md", "Idea label"))
        self.assertEqual((external["target"], external["label"]), ("https://example.test/guide", "Guide"))
        self.assertIsNone(blocked)

    def formula_values(self, cases, filters='file.name == "fixture.md"', **kwargs):
        names = [f"formula.value_{index}" for index in range(len(cases))]
        self.write("Tasks.base", json.dumps({
            "filters": filters,
            "formulas": {name.split(".")[1]: expression for name, (expression, _) in zip(names, cases)},
            "views": [{"order": names}],
        }, ensure_ascii=False))
        row, = self.results(**kwargs)["rows"]
        self.assertEqual(len(row["values"]), len(cases))
        for actual, (expression, expected) in zip(row["values"], cases):
            with self.subTest(expression=expression):
                self.assertEqual(actual, expected)

    def test_formula_literals_chaining_lists_regex_and_scalar_functions(self):
        self.write("fixture.md", "---\nvalue: row property\nnested: {title: Example, n: 4}\ntags: [Garden/Flowers]\n---\n")
        self.scan()
        cases = [
            ('if(false, 1)', None),
            ('if(true, 1, 1 / 0)', 1),
            ('[10, 20, 30].map([value, index].join(":")).filter(value.endsWith("1"))[0]', "20:1"),
            ('[1, [2, 3], 3].flat().unique().reverse().sort().slice(1).reduce(acc + value, 0)', 5),
            ('[].isEmpty() && null.isEmpty() && !false.isTruthy() && (1).isType("number")', True),
            ('list(42).containsAll(42) && [1, 2].containsAny(4, 2)', True),
            ('list([1, 2]).length + "hello".length', 7),
            ('nested.keys().join(",") + ":" + nested.values()[1].toString()', "title,n:4"),
            ('nested["title"].lower().title().startsWith("Ex")', True),
            ('" abc def ".trim().split(" ").reverse().join("-").slice(0, 3).repeat(2)', "defdef"),
            ('"abc".containsAll("a", "b") && "abc".containsAny("z", "b") && "abc".reverse() == "cba"', True),
            ('"Open".contains("open") || [].isTruthy() || file.properties.isTruthy() && !nested', False),
            ('"a:b:c".replace(":", "-")', "a-b-c"),
            ('"a a".replace(/a/gy, "x")', "x a"),
            ('"a,b,c,d".split(/,/, 3)', ["a", "b", "c"]),
            ('"a,b,c,d".split(",", 3)', ["a", "b", "c"]),
            (r'"A1 b2".replace(/(?<letter>[a-z])(\d)/gi, "$2$<letter>")', "1A 2b"),
            (r'/^[a-z\/]+$/i.matches("Foo/Bar") && !/foo/y.matches("afoo")', True),
            ('max(number("3.4"), number(true), min(20, 4))', 4),
            ('[(-2.3).abs(), (2.1).ceil(), (2.9).floor(), (2.555).round(2), (3.125).toFixed(2)]',
             [2.3, 3, 2, 2.56, "3.13"]),
            ('[.5 + .25, -5 % 2, (2 + 3) * 4 / 2]', [.75, -1, 10]),
            ('if(10 / 0 == null && (1e308 + 1e308) == null, "n/a")', "n/a"),
            ('file.tags.contains("#garden") && note.tags.contains("Garden") && file.hasTag("GARDEN")', True),
            ('value + " " + [1].map(value).join("")', "row property 1"),
            ('link("https://example.test/guide").endsWith("/guide")', True),
        ]
        self.formula_values(cases[:20])
        self.formula_values(cases[20:])

    def test_formula_dates_durations_property_types_and_context(self):
        self.write("fixture.md", """---
start: 2026-01-31
author: "[[Projects/context]]"
text-date: "2026-01-31"
datetime: 2026-01-31 13:15:24.125+00:00
---
""")
        self.write(".obsidian/types.json", '{"types":{"text-date":"text"}}')
        self.write("Projects/context.md", "---\nstatus: active\n---\n")
        self.scan()
        self.formula_values([
            ('(start + "1M").format("YYYY-MM-DD")', "2026-02-28"),
            ('(start - "1 week").format("YYYY [week] WW")', "2026 week 04"),
            ('(date("2024-12-01") + "1M" + "4h" + "3m").format("YYYY-MM-DD HH:mm:ss")', "2025-01-01 04:03:00"),
            ('(start + duration("5h") * 2).format("HH:mm")', "10:00"),
            ('(date("2026-02-01") - start) / duration("1d")', 1),
            ('datetime.date().format("YYYY-MM-DD HH:mm:ss") + " " + datetime.time()', "2026-01-31 00:00:00 13:15:24"),
            ('[datetime.year, datetime.month, datetime.day, datetime.hour, datetime.minute, datetime.second, datetime.millisecond]',
             [2026, 1, 31, 13, 15, 24, 125]),
            ('datetime.format("ddd, MMM D, YYYY [at] h:mm A Z")', "Sat, Jan 31, 2026 at 1:15 PM +00:00"),
            ('file.mtime.isType("date") && file.ctime.isType("date") && file.size > 0', True),
            ('number(date("2026-01-01T00:00:00Z"))', 1767225600000),
            ('!now().isEmpty() && now() >= today() && today().hour == 0 && today().relative().endsWith("ago")', True),
            ('start.isType("date") && note["text-date"].isType("string")', True),
            ('(start + "1h") < datetime && date("2026-01-31") == start', True),
            ('this.file.name + ":" + this.file.folder + ":" + this.status', "context.md:Projects:active"),
            ('this.note.status == this.file.properties.status', True),
            ('author == this && author == this.file && file.hasLink(this.file)', True),
            ('date("9999-12-31T00:00:00Z").format("YYYY-MM-DD")', "9999-12-31"),
        ], context="Projects/context.md")
        self.formula_values([('this.file.path', "Tasks.base")])
        self.write("Tasks.base", "formulas: {r: 'random()'}\nviews: [{order: [formula.r]}]")
        first = self.results(seed="same")
        self.assertEqual(self.results(seed="same")["rows"], first["rows"])
        self.assertNotEqual(self.results(seed="new")["rows"], first["rows"])
        self.assertTrue(all(0 <= row["values"][0] < 1 for row in first["rows"]))

    def test_linked_note_properties_file_fields_and_embed_backfill(self):
        self.write("fixture.md", """---
lead: "[[Team/Lead#Profile|Person]]"
tasks: ["[[Team/Lead]]", "[[Team/Other]]", "[[Absent]]"]
---
[[Team/Other#^item]]
[[Team/Lead#Notes|Other heading]]
![[Plan.pdf]]
![[Badge.png]]
[external](https://example.test)
""")
        lead = self.write("Team/Lead.md", "---\nhours: 3\nstatus: Done\n---\n# Profile\n")
        self.write("Team/Other.md", "---\nhours: 2\nstatus: Open\n---\n[[Lead]]\nItem ^item\n")
        self.write("Plan.pdf", "PDF fixture")
        self.write("Badge.png", "Raster fixture")
        self.scan()
        self.formula_values([
            ('lead.asFile().properties.status', "Done"),
            ('list(lead)[0].asFile().properties["hours"]', 3),
            ('tasks.filter(value.asFile().properties.hours.isType("number")).reduce(acc + value.asFile().properties.hours, 0)', 5),
            ('tasks.filter(value.asFile().properties.status == "Open").length', 1),
            ('link("Team/Other").linksTo(file("Team/Lead")) && file.hasLink("Team/Other")', True),
            ('lead == file("Team/Lead") && lead == link("Team/Lead") && lead == link("Team/Lead#Profile")', True),
            ('file.hasProperty("lead") && !file.hasProperty("missing") && file.properties.lead.asFile().hasProperty("status")', True),
            ('file("Plan.pdf").ext + ":" + file("Team/Lead").basename + ":" + file.file.name', "pdf:Lead:fixture.md"),
            ('file.links.filter(value == link("Team/Lead#Notes")).length', 3),
            ('file.links.filter(value == link("Team/Other#^item")).length', 2),
            ('file.links[0] == lead', True),
            ('file.embeds.map(value.asFile().name).sort().join(",")', "Badge.png,Plan.pdf"),
            ('file("Team/Lead").backlinks.map(value.basename).contains("fixture")', True),
            ('file("../Outside").isEmpty() && link("Absent").asFile().isEmpty()', True),
        ])
        self.formula_values([('lead', {"$link": "note", "target": "Team/Lead.md", "key": "Team/Lead.md#Profile",
                                      "label": "Person", "fragment": "Profile"})])
        lead.write_text("---\nstatus: Updated\n---\n# Profile\n", encoding="utf-8")
        self.scan()
        self.formula_values([('lead.asFile().properties.status', "Updated")])
        self.write("Tasks.base", "formulas: {count: 'file.embeds.length'}\nviews: [{order: [formula.count]}]")
        with self.store.connect(write=True) as db:
            db.execute("ALTER TABLE entries DROP COLUMN outgoing")
        self.store.prepare()
        with self.assertRaisesRegex(VoiceError, "Link indexing is pending"):
            self.results()
        self.scan()
        rows = {row["path"]: row["values"] for row in self.results()["rows"]}
        self.assertEqual(rows["fixture.md"], [2])

    def test_computed_file_field_waits_for_backlink_sources_to_be_indexed(self):
        self.write("Tasks.base", """filters: 'file[note.field].length > 0'
views: [{order: [file.name]}]
""")
        self.write("target.md", "---\nfield: backlinks\n---\n")
        self.write("source.md", "[[target]]")
        self.scan()
        with self.store.connect(write=True) as db:
            db.execute("UPDATE entries SET link_digest=NULL WHERE path='source.md'")
        with self.assertRaisesRegex(VoiceError, "Backlink indexing is pending"):
            self.results()
        self.scan()
        self.assertEqual(self.results()["rows"], [{"path": "target.md", "values": ["target.md"]}])

    def test_formula_query_deadline_and_result_budgets(self):
        self.write("fixture.md", "Fixture")
        self.scan()
        self.write("Tasks.base", "filters: 'file.ext == \"md\"'\nviews: [{order: [file.links]}]")
        with patch("voice_harness.bases_evaluator.monotonic", return_value=float("inf")):
            with self.assertRaisesRegex(VoiceError, "query took too long"):
                self.results()
        interrupted = sqlite3.OperationalError("interrupted")
        interrupted.sqlite_errorcode = sqlite3.SQLITE_INTERRUPT
        with patch.object(ViewValues, "require_index", side_effect=interrupted):
            with self.assertRaisesRegex(VoiceError, "query took too long"):
                self.results()
        with self.assertRaisesRegex(VoiceError, "too much data"):
            wire([LinkValue("file.md", "file.md", "x" * (256 * 1024))])
        formulas = {"n0": "[1]"}
        formulas.update({f"n{i}": f"[formula.n{i - 1}, formula.n{i - 1}].flat()" for i in range(1, 21)})
        formulas["count"] = "formula.n20.length"
        self.write("Tasks.base", json.dumps({"formulas": formulas, "views": [{"order": ["formula.count"]}]}))
        with self.assertRaisesRegex(VoiceError, "too much work"):
            self.results()

    def test_date_time_day_offset_across_daylight_saving(self):
        try:
            time_zone = ZoneInfo("America/New_York")
        except ZoneInfoNotFoundError:
            self.skipTest("IANA time zone data is unavailable")
        before = datetime(2026, 3, 7, 12, tzinfo=time_zone)
        after = offset(before, Duration(seconds=86400))
        self.assertEqual(after.hour, 13)
        self.assertEqual(after.timestamp() - before.timestamp(), 86400)

    def test_existing_attachment_path_backfill_and_qualified_cover(self):
        root_cover = self.write("cover.png", "Root")
        self.write("sub/cover.png", "Sibling")
        self.write("sub/fixture.md", '---\ncover: "[[/cover.png]]"\n---\n')
        self.scan()
        self.formula_values([('image(cover)', {"$bases": "image", "value": {"path": "cover.png"}})])
        with self.store.connect(write=True) as db:
            db.execute("UPDATE entries SET link_path=NULL WHERE path='cover.png'")
            prior = db.execute("""SELECT size, mtime, ctime, stamp, properties, error, digest, tags, link_digest,
                                         link_path, link_name, outgoing
                                  FROM entries WHERE path='cover.png'""").fetchone()
        with patch("voice_harness.bases_index.os", SimpleNamespace(name="posix")):
            updated, _ = describe(self.vault, root_cover, prior, force=False, interrupted=lambda: False)
        self.assertEqual(updated[12:14], ("cover.png", "cover.png"))

    def test_edit_uses_configured_type_and_detects_changed_inference(self):
        self.write(".obsidian/types.json", '{"types":{"code":"text"}}')
        self.write("empty.md", "Body")
        self.write("populated.md", '---\ncode: "2026-12-10"\ncount: 2\n---\n')
        self.scan()
        code = note_property(self.store, self.ident, "empty.md", "code")
        self.assertEqual(code["kind"], "text")
        result = change_note_property(self.store, self.ident, "empty.md", "code",
                                      {**code, "value": "a\u007fb\u0080c"}, None)
        self.assertEqual(result["value"], "a\u007fb\u0080c")
        count = note_property(self.store, self.ident, "empty.md", "count")
        self.assertEqual(count["kind"], "number")
        self.write("populated.md", "---\ncount: five\n---\n")
        self.scan()
        with self.assertRaises(DocumentChanged):
            change_note_property(self.store, self.ident, "empty.md", "count", {**count, "value": "5"}, None)

    def test_formula_render_values_and_bounded_regex(self):
        self.write("fixture.md", "---\ncover: '[[Badge.png]]'\n---\n")
        self.write("Badge.png", "Raster fixture")
        self.write("Mark.svg", '<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10"/>')
        self.scan()
        self.formula_values([
            ('escapeHTML("<tag> & hi")', "&lt;tag&gt; &amp; hi"),
            ('html("<strong>safe</strong><script>hidden</script><a href=\\"javascript:bad()\\">label</a>")',
             {"$bases": "html", "value": [{"tag": "strong", "children": ["safe"]},
                                          {"tag": "a", "children": ["label"]}]}),
            ('image(cover)', {"$bases": "image", "value": {"path": "Badge.png"}}),
            ('image(file("Mark.svg"))', {"$bases": "image", "value": {"path": "Mark.svg"}}),
            ('image("https://example.test/cover.png")', {"$bases": "image", "value": {"url": "https://example.test/cover.png"}}),
            ('icon("arrow-right")', {"$bases": "icon", "value": "arrow-right"}),
        ])
        self.write("Tasks.base", "filters: '/(a+)+b/.matches(\"a\".repeat(15000))'")
        with self.assertRaisesRegex(VoiceError, "regular expression.*too long"):
            self.results()
        self.write("Tasks.base", "filters: '/abc/z.matches(\"abc\")'")
        with self.assertRaisesRegex(VoiceError, "regular expression flags"):
            self.results()
        self.write("Tasks.base", "filters: '1e400 > 0'")
        with self.assertRaisesRegex(VoiceError, "Invalid literal"):
            self.results()

    def test_image_gallery_indexes_attachments_and_filters_can_keep_note_scope(self):
        (self.vault / "Badge.png").write_bytes(b"fixture image metadata")
        self.write("entry.md", '---\ncover: "[[Badge.png]]"\n---\n')
        self.write("Tasks.base", """views:
  - type: list
    filters: 'file.ext == "md"'
    image: note.cover
    order: []
  - type: cards
    image: file.file
    filters: 'file.ext == "png"'
  - type: table
""")
        self.scan()
        self.assertEqual(self.results(view=0)["rows"], [
            {"path": "entry.md", "values": ["entry.md"], "cover": {"path": "Badge.png"}},
        ])
        self.assertEqual(self.results(view=1)["rows"], [
            {"path": "Badge.png", "values": ["Badge.png"], "cover": {"path": "Badge.png"}, "attachment": True},
        ])
        self.assertEqual(self.results(view=2)["total"], 3)
        self.assertEqual(self.store.status(self.ident)["indexed"], 1)

    def test_warm_snapshot_is_readable_while_catch_up_waits_for_admission(self):
        self.write("Tasks.base", """filters: 'file.ext == "md"'""")
        first = self.write("renamed.md", "---\nstatus: old\n---\n")
        self.scan()
        first.rename(first.with_name("new.md"))
        capacity = Event()
        runner = self.runner(lambda: 16 * 1024**3 if capacity.is_set() else 1)
        self.wait(lambda: "RAM" in self.store.status(self.ident)["roots"][0]["stage"])
        self.assertEqual(self.results()["rows"][0]["path"], "renamed.md")
        capacity.set()
        self.wait(lambda: self.results()["rows"][0]["path"] == "new.md")
        self.stop(runner)
        self.assertFalse(self.store.status(self.ident)["online"])
        with patch("voice_harness.bases_index.mapping", side_effect=AssertionError("Unchanged file reparsed")):
            self.scan()
        self.assertEqual(self.results()["rows"][0]["path"], "new.md")

    def test_reconciliation_reads_edits_with_preserved_size_and_mtime(self):
        self.write("Tasks.base", """filters: 'file.ext == "md"'
views: [{order: [note.status]}]""")
        note = self.write("note.md", "---\nstatus: old\n---\n")
        stat = note.stat()
        self.scan()
        self.write("note.md", "---\nstatus: new\n---\n")
        os.utime(note, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        self.assertEqual((note.stat().st_size, note.stat().st_mtime_ns), (stat.st_size, stat.st_mtime_ns))
        self.scan()
        self.assertEqual(self.results()["rows"][0]["values"], ["new"])

    def test_partial_reconciliation_prunes_verified_deletions_and_keeps_health(self):
        self.write("Tasks.base", """filters: 'file.ext == "md"'""")
        missing = self.write("Drafts/deleted.md", "body")
        private = self.write("Private/saved.md", "body")
        changed = self.write("changed.md", "body")
        self.scan()
        missing.unlink()
        missing.parent.rmdir()
        scandir = os.scandir

        def guarded(path):
            if Path(path) == private.parent:
                raise PermissionError
            return scandir(path)

        with patch("voice_harness.bases_index.os.scandir", side_effect=guarded):
            self.scan()
        self.assertEqual([row["path"] for row in self.results()["rows"]], ["Private/saved.md", "changed.md"])
        self.write("changed.md", "---\nstatus: new\n---\n")
        delta = Scan(self.ident, self.vault, iter([changed]))
        while not delta.complete:
            delta.batch(self.store, self.job, Event(), Event())
        root = self.store.status(self.ident)["roots"][0]
        self.assertEqual(root["unavailable"], 1)
        self.assertEqual(root["stage"], "Folders or files unavailable")
        self.scan()
        self.assertEqual(self.store.status(self.ident)["roots"][0]["unavailable"], 0)

    def test_stalled_file_read_does_not_hold_shutdown_or_publish_late_rows(self):
        self.write("Tasks.base", "{}")
        self.scan()
        self.write("blocked.md", "body")
        entered, release = Event(), Event()

        def held(*args, **kwargs):
            entered.set()
            release.wait(5)

        with patch("voice_harness.bases_index.describe", side_effect=held), patch(
                "voice_harness.bases_index.SHUTDOWN_SECONDS", 0.1):
            runner = self.runner()
            try:
                self.assertTrue(entered.wait(4))
                self.stop(runner)
                self.assertTrue(runner.thread.is_alive())
            finally:
                release.set()
                runner.thread.join(3)
        self.assertFalse(runner.thread.is_alive())
        self.assertEqual(self.store.status(self.ident)["indexed"], 0)

    def test_failed_notification_classification_schedules_reconciliation(self):
        harness = Harness(State(self.store.local))
        runner = BasesRunner(self.store, harness)
        state = RootWatch(self.vault, due=monotonic() + 1800, events={"note.md": 2})
        with patch.object(self.store, "connect", side_effect=sqlite3.OperationalError):
            with self.assertRaises(sqlite3.OperationalError):
                runner.changes(self.ident, state)
        self.assertEqual(state.due, 0)

    def test_runtime_events_do_not_delay_a_pending_reconciliation(self):
        runner = BasesRunner(self.store, Harness(State(self.store.local)))
        state = RootWatch(self.root)
        runner.notify(state, None, 0)
        changed = state.changed
        runner.notify(state, str(Path("var") / "bases" / "index.sqlite3-wal"), 3)
        runner.notify(state, "note.md", 3)
        self.assertEqual(state.changed, changed)
        self.assertTrue(state.overflow)

    def test_scheduler_replaces_a_cancelled_queued_batch(self):
        capacity = Event()
        harness = Harness(State(self.store.local), admission=Admission(
            available=lambda: (280 if capacity.is_set() else 279) * 1024**2))
        runner = BasesRunner(self.store, harness)
        scan = Scan(self.ident, self.vault, iter([self.write("note.md", "body")]))
        self.assertFalse(runner.run_scan(scan))
        harness.cancel_work(scan.work)
        self.assertFalse(runner.run_scan(scan))
        self.assertIsNone(scan.work)
        capacity.set()
        self.assertTrue(runner.run_scan(scan))
        self.assertEqual(self.store.status(self.ident)["indexed"], 1)

    def test_invalid_unicode_expression_has_a_base_error_and_valid_unicode_matches(self):
        self.write("note.md", "---\ntitle: 😀\n---\n")
        self.write("Tasks.base", r"""filters: 'title == "\ud800"'""")
        self.scan()
        with self.assertRaisesRegex(VoiceError, "valid Unicode"):
            self.results()
        self.write("Tasks.base", r"""filters: 'title == "\ud83d\ude00"'""")
        self.assertEqual(self.results()["total"], 1)
        self.assertEqual(self.store.status("")["roots"][0]["id"], self.ident)

    @unittest.skipUnless(os.name == "nt", "Windows directory notifications")
    def test_windows_watcher_updates_rename_deletion_and_frontmatter_without_a_rescan(self):
        self.write("Tasks.base", """filters: 'file.ext == "md"'
formulas: {active: 'file.hasTag("active")'}
views: [{order: [file.path, note.state, formula.active]}]
""")
        note = self.write("first.md", "---\nstate: old\n---\n#inactive\n")
        runner = self.runner()
        initial = self.wait(lambda: self.store.status(self.ident)["roots"][0]["checked"])
        self.assertTrue(runner.roots[self.ident].watch.thread.is_alive())
        self.write("first.md", "---\nstate: fresh\n---\n#inactive\n")
        self.wait(lambda: self.results()["rows"][0]["values"] == ["first.md", "fresh", False])
        self.write("first.md", "---\nstate: fresh\n---\n#active/review\n")
        self.wait(lambda: self.results()["rows"][0]["values"] == ["first.md", "fresh", True])
        note.rename(note.with_name("second.md"))
        self.wait(lambda: [row["path"] for row in self.results()["rows"]] == ["second.md"])
        note.with_name("second.md").rename(note.with_name("SECOND.md"))
        self.wait(lambda: [row["path"] for row in self.results()["rows"]] == ["SECOND.md"])
        note.with_name("SECOND.md").unlink()
        self.wait(lambda: not self.results()["rows"])
        self.assertEqual(self.store.status(self.ident)["roots"][0]["checked"], initial)

    def test_unavailable_root_keeps_cached_rows_and_removal_clears_approval(self):
        self.write("Tasks.base", """filters: 'file.ext == "md"'""")
        self.write("warm.md", "body")
        self.scan()
        self.vault.rename(self.root / "unavailable")
        self.scan()
        self.assertEqual(self.store.status(self.ident)["indexed"], 1)
        self.assertEqual(self.store.status(self.ident)["roots"][0]["stage"], "Folder unavailable")
        self.assertEqual(self.results()["rows"][0]["path"], "warm.md")
        self.store.remove(self.ident)
        self.assertEqual(self.store.status()["roots"], [])
        self.assertNotEqual(self.store.add(str(self.root / "unavailable")), self.ident)

    def test_named_view_manual_groups_custom_summary_and_search(self):
        self.write("Tasks.base", """filters: 'file.ext == "md"'
summaries:
  weighted: 'values.map(value * 2).mean()'
views:
  - name: Board
    type: kanban
    order: [file.name, note.score]
    groupBy: {property: note.status}
    groupOrder: [Done, Planned, null, Empty]
    summaries: {note.score: weighted}
""")
        self.write("pear.md", "---\nstatus: Planned\nscore: 10\n---\n")
        self.write("apple.md", "---\nstatus: Done\nscore: 1\n---\n")
        self.write("orange.md", "---\nstatus: Done\nscore: 3\n---\n")
        self.write("banana.md", "---\nstatus: Hidden\nscore: 9\n---\n")
        self.write("kiwi.md", "body")
        self.scan()
        result = self.results(view="Board")
        self.assertEqual([item["value"] for item in result["groupOrder"]], ["Done", "Planned", None, "Empty"])
        self.assertEqual([row["path"] for row in result["rows"]], ["apple.md", "orange.md", "pear.md", "kiwi.md"])
        self.assertEqual({row["group"]: row["values"][0]["value"] for row in result["summaries"]},
                         {"Done": 4, "Planned": 20, None: None})
        self.assertEqual(self.results(view="Board", search="orAnGe", export=True)["total"], 1)

    def test_map_markers_and_embeds_use_the_host_file(self):
        self.write("Tasks.base", """formulas: {position: '[note.lat, note.lng]'}
views:
  - type: map
    name: Map
    coordinates: formula.position
    markerColor: note.color
    markerIcon: note.icon
    center: "52, 13"
    filters: 'this.note.scope == note.scope'
""")
        self.write("notes/Host.md", "---\nscope: A\n---\n")
        self.write("notes/Place.md", '---\nscope: A\nlat: 52.3\nlng: 13.2\nicon: landmark\ncolor: red\n'
                                    'related: ["[[Host]]"]\n---\n')
        self.write("notes/Other.md", "---\nscope: B\nlat: 52.4\nlng: 13.4\n---\n")
        self.scan()
        self.assertEqual(embedded_base(self.store, self.ident, "notes/Host.md", "Tasks.base#Map"),
                         ("Tasks.base", "Map"))
        result = self.results(view="Map", context="notes/Host.md")
        self.assertEqual(result["layout"]["center"], [52, 13])
        self.assertEqual([row.get("marker") for row in result["rows"]],
                         [None, {"coordinates": [52.3, 13.2], "icon": "landmark", "color": "red"}])
        inline = """filters: 'note.related.contains(this)'
views: [{order: [note.scope]}]"""
        result = query(self.store, self.ident, None, source=inline, context="notes/Host.md")
        self.assertEqual(result["rows"], [{"path": "notes/Place.md", "values": ["A"]}])

    def test_configure_create_and_move_cards_with_revision_checks(self):
        create_base(self.store, self.ident, "Tasks.base")
        self.write("Work/existing.md", "body")
        self.scan()
        config = configuration(self.store, self.ident, "Tasks.base")
        change = lambda **request: change_configuration(self.store, self.ident, "Tasks.base", request)
        added = change(operation="add", revision=config["revision"], name="Board", type="kanban")
        saved = change(operation="settings", **added, settings={
            "groupBy": {"property": "note.status"}, "filters": {
                "and": ['file.inFolder("Work")', 'note.active == true']}})
        with self.assertRaises(DocumentChanged):
            change(operation="move", revision=config["revision"], to=0)
        with self.assertRaisesRegex(VoiceError, "unused view name"):
            change(operation="settings", **saved, settings={"name": 42})
        card = create_note(self.store, self.ident, "Tasks.base", {**saved, "group": "New", "name": "Card"})
        self.assertEqual(card["path"], "Work/Card.md")
        move_card(self.store, self.ident, "Tasks.base", {**saved, **card, "from": "New", "to": "Done"})
        self.assertEqual(note_property(self.store, self.ident, card["path"], "status")["value"], "Done")
        self.assertTrue(note_property(self.store, self.ident, card["path"], "active")["value"])
        with self.assertRaises(DocumentChanged):
            move_card(self.store, self.ident, "Tasks.base", {**saved, **card, "from": "New", "to": None})

    def test_bulk_edit_validates_all_cells_and_returns_versions_for_undo(self):
        source = self.write("note.md", "---\nscore: 3\nactive: false\n---\nbody")
        self.scan()
        edits = [{"path": "note.md", "property": "score", "text": "4"},
                 {"path": "note.md", "property": "active", "text": "invalid"}]
        with self.assertRaises(VoiceError):
            change_cells(self.store, self.ident, edits)
        self.assertIn("score: 3", source.read_text(encoding="utf-8"))
        edits[1]["text"] = "true"
        result = change_cells(self.store, self.ident, edits)
        self.assertEqual([item["value"] for item in result["applied"]], [4, True])
        undo = [{**item, "value": item["previous"]} for item in result["applied"]]
        self.assertEqual([item["value"] for item in change_cells(self.store, self.ident, undo)["applied"]],
                         [3, False])
        item, = change_cells(self.store, self.ident, [{"path": "note.md", "property": "new", "text": "Draft"}])["applied"]
        self.assertFalse(item["previouslyPresent"])
        change_cells(self.store, self.ident, [{**item, "value": None, "remove": True}])
        self.assertNotIn('"new":', source.read_text(encoding="utf-8"))
        self.assertTrue(source.read_text(encoding="utf-8").endswith("\nbody"))

    def test_bulk_edit_reports_the_completed_prefix_on_conflict(self):
        source = self.write("note.md", "---\nscore: 3\nactive: false\n---\n")
        self.scan()

        def concurrent_edit(store, root, path, prop, request, readonly):
            if prop == "active":
                raise DocumentChanged
            return change_note_property(store, root, path, prop, request, readonly)

        with patch("voice_harness.bases_edit.change_note_property", side_effect=concurrent_edit):
            result = change_cells(self.store, self.ident, [
                {"path": "note.md", "property": "score", "value": 4},
                {"path": "note.md", "property": "active", "value": True},
            ])
        self.assertIn("changed on disk", result["error"])
        self.assertEqual([item["value"] for item in result["applied"]], [4])
        self.assertIn("active: false", source.read_text(encoding="utf-8"))

    def test_map_payload_limit_includes_computed_marker_fields(self):
        self.write("Tasks.base", """filters: 'file.ext == "md"'
formulas: {icon: '"x".repeat(34000)', coords: '[52, 13]'}
views:
  - type: map
    order: [file.name]
    coordinates: formula.coords
    markerIcon: formula.icon
""")
        for index in range(260):
            self.write(f"{index}.md", "body")
        self.scan()
        with self.assertRaisesRegex(VoiceError, "result is too large"):
            self.results()

    def test_mean_preserves_large_finite_values(self):
        self.write("fixture.md", "body")
        self.scan()
        self.formula_values([("[1e308, 1e308].mean()", 1e308), ('["irrelevant"].mean()', None)])
