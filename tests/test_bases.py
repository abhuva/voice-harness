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
        for base, expected in (('filters: file.hasTag("x")', "note.tags.contains"),
                               ('filters: file.links.contains("x")', "Unsupported property file.links"),
                               ('formulas: {a: formula.b, b: formula.a}\nviews: [{order: [formula.a]}]', "Circular"),
                               ('views: [{type: cards}]', "table views")):
            self.write("Tasks.base", base)
            with self.assertRaisesRegex(VoiceError, expected.replace(".", r"\.")):
                self.results()
        with self.assertRaises(VoiceError):
            query(self.store, self.ident, "../outside.base")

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
            available=lambda: 16 * 1024**3 if capacity.is_set() else 1))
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
        self.write("Tasks.base", "views: [{order: [file.path, note.state]}]")
        note = self.write("first.md", "---\nstate: old\n---\n")
        runner = self.runner()
        initial = self.wait(lambda: self.store.status(self.ident)["roots"][0]["checked"])
        self.assertTrue(runner.roots[self.ident].watch.thread.is_alive())
        self.write("first.md", "---\nstate: fresh\n---\n")
        self.wait(lambda: self.results()["rows"][0]["values"] == ["first.md", "fresh"])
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
