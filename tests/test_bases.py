from io import BytesIO
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic, sleep
import unittest
from unittest.mock import patch

from voice_harness.admission import Admission
from voice_harness.bases_index import BasesRunner, RootWatch, Scan, walk
from voice_harness.bases_query import list_views, query
from voice_harness.bases_store import BasesStore
from voice_harness.bases_yaml import frontmatter
from voice_harness.contracts import VoiceError
from voice_harness.harness import Harness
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
                               ('filters: file.links.contains("x")', "Unsupported property file.links"),
                               ('formulas: {a: formula.b, b: formula.a}\nviews: [{order: [formula.a]}]', "Circular"),
                               ('views: [{type: map}]', "table, list, and cards views")):
            self.write("Tasks.base", base)
            with self.assertRaisesRegex(VoiceError, expected.replace(".", r"\.")):
                self.results()
        with self.assertRaises(VoiceError):
            query(self.store, self.ident, "../outside.base")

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
        self.write("Tasks.base", "views: [{order: [note.status]}]")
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

    def test_image_gallery_indexes_attachments_and_list_covers_keep_note_scope(self):
        (self.vault / "Badge.png").write_bytes(b"fixture image metadata")
        self.write("entry.md", '---\ncover: "[[Badge.png]]"\n---\n')
        self.write("Tasks.base", """views:
  - type: list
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
        self.assertEqual(self.results(view=2)["total"], 1)
        self.assertEqual(self.store.status(self.ident)["indexed"], 1)

    def test_warm_snapshot_is_readable_while_catch_up_waits_for_admission(self):
        self.write("Tasks.base", "{}")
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
        self.write("Tasks.base", "views: [{order: [note.status]}]")
        note = self.write("note.md", "---\nstatus: old\n---\n")
        stat = note.stat()
        self.scan()
        self.write("note.md", "---\nstatus: new\n---\n")
        os.utime(note, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        self.assertEqual((note.stat().st_size, note.stat().st_mtime_ns), (stat.st_size, stat.st_mtime_ns))
        self.scan()
        self.assertEqual(self.results()["rows"][0]["values"], ["new"])

    def test_partial_reconciliation_prunes_verified_deletions_and_keeps_health(self):
        self.write("Tasks.base", "{}")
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
        self.write("Tasks.base", """formulas: {active: 'file.hasTag("active")'}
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
        self.write("Tasks.base", "{}")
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
