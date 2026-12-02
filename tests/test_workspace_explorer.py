from contextlib import closing
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic
import unittest
from unittest.mock import patch

from voice_harness.explorer_cache import ExplorerCache
from voice_harness.workspace_explorer import WorkspaceExplorer, scan_directory


class ExplorerTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()

    def open(self):
        explorer = WorkspaceExplorer(self.root)
        self.addCleanup(explorer.close)
        return explorer

    def wait_for(self, explorer, predicate):
        snapshot = explorer.current()
        deadline = monotonic() + 4
        while not predicate(snapshot):
            self.assertLess(monotonic(), deadline, snapshot)
            update = explorer.change({"action": "wait", "revision": snapshot["revision"]})
            if "tree" in update:
                snapshot = update
        return snapshot

    def test_cold_root_returns_while_directory_scan_is_blocked(self):
        entered, release = Event(), Event()
        (self.root / "folder").mkdir()

        def held_scan(path, **options):
            if path == self.root:
                entered.set()
                release.wait(5)
            return scan_directory(path, **options)

        with patch("voice_harness.workspace_explorer.scan_directory", side_effect=held_scan):
            explorer = self.open()
            try:
                snapshot = explorer.current()
                self.assertTrue(entered.wait(2))
                self.assertTrue(snapshot["checking"])
                self.assertEqual(snapshot["tree"]["childrenState"], "unknown")
                self.assertEqual(snapshot["tree"]["children"], [])
            finally:
                release.set()
            result = self.wait_for(explorer, lambda result: not result["checking"])
            self.assertEqual(result["tree"]["children"][0]["name"], "folder")

    def test_create_file_refreshes_a_listing_already_in_progress(self):
        scanned, release = Event(), Event()

        def held_scan(path, **options):
            result = scan_directory(path, **options)
            if path == self.root and not options["probe"]:
                scanned.set()
                release.wait(5)
            return result

        with patch("voice_harness.workspace_explorer.scan_directory", side_effect=held_scan):
            explorer = self.open()
            try:
                root = explorer.current()["root"]
                self.assertTrue(scanned.wait(2))
                result = explorer.change({"action": "createFile", "root": root, "path": [], "name": "hello.md"})
                self.assertEqual(result, {"created": "hello.md"})
                self.assertEqual((self.root / "hello.md").read_bytes(), b"")
            finally:
                release.set()
            refreshed = self.wait_for(explorer, lambda result: not result["checking"])
            self.assertEqual(refreshed["files"], ["hello.md"])
            self.assertEqual(refreshed["tree"]["fileCount"], 1)

    def test_visible_probes_run_headlessly_and_leave_capacity_for_a_click(self):
        slow, target, branch = (self.root / name for name in ("A slow", "B target", "C branch"))
        for directory in (slow, target, branch / "nested"):
            directory.mkdir(parents=True)
        (target / "ready.txt").touch()
        (branch / "one.txt").touch()
        (branch / "two.txt").touch()
        (branch / "nested" / "ignored.txt").touch()
        entered, release = Event(), Event()

        def held_probe(path, **options):
            if path == slow and options["probe"]:
                entered.set()
                release.wait(5)
            return scan_directory(path, **options)

        with patch("voice_harness.workspace_explorer.scan_directory", side_effect=held_probe):
            explorer = self.open()
            initial = explorer.current()
            try:
                self.assertTrue(entered.wait(2), "The backend should probe newly visible rows on its own")
                explorer.change({"root": initial["root"], "action": "select", "path": [target.name]})
                clicked = self.wait_for(explorer, lambda result: not result["checking"])
                self.assertEqual(clicked["files"], ["ready.txt"])
                unchecked, leaf, confirmed_later, *_ = clicked["tree"]["children"]
                self.assertEqual(unchecked["childrenState"], "unknown")
                self.assertEqual(leaf["childrenState"], "leaf")
                self.assertFalse(leaf["expandable"])
                self.assertEqual(confirmed_later["childrenState"], "unknown")
                self.assertIsNone(confirmed_later["fileCount"])
            finally:
                release.set()
            updated = self.wait_for(explorer, lambda result: result["tree"]["children"][2]["childrenState"] == "branch")
            empty, _, counted, *_ = updated["tree"]["children"]
            self.assertEqual(empty["fileCount"], 0)
            self.assertTrue(counted["expandable"])
            self.assertFalse(counted["selected"])
            self.assertEqual(counted["fileCount"], 2)
            self.assertFalse(counted["countCached"])

    def test_upgrades_saved_folder_probes_and_restores_background_counts(self):
        branch = self.root / "branch"
        branch.mkdir()
        (branch / "contents.txt").touch()
        cache_path = self.root / "var" / "explorer.sqlite3"
        cache_path.parent.mkdir()
        with closing(sqlite3.connect(cache_path)) as db, db:
            db.execute("""
                CREATE TABLE probes (root TEXT, path TEXT, checked REAL, children INTEGER,
                PRIMARY KEY (root, path)) WITHOUT ROWID
            """)
            db.execute("INSERT INTO probes VALUES (?, ?, ?, ?)", (str(self.root), '["branch"]', 1, 0))
        with ExplorerCache(cache_path).read(self.root) as cache:
            self.assertEqual(cache.probe('["branch"]'), (1, 0, None))

        explorer = self.open()

        def branch_row(snapshot):
            return next((row for row in snapshot["tree"]["children"] if row["name"] == "branch"), {})

        self.wait_for(explorer, lambda result: branch_row(result).get("fileCount") == 1)
        explorer.close()

        reopened = self.open()
        row = branch_row(reopened.current())
        self.assertEqual(row["fileCount"], 1)
        self.assertTrue(row["countCached"])

    def test_reopen_restores_warm_rows_and_failed_refresh_keeps_them(self):
        chosen = self.root / "chosen"
        branch = chosen / "branch"
        (branch / "nested").mkdir(parents=True)
        (branch / "old.txt").touch()
        explorer = self.open()
        explorer.select_root(chosen)
        boot = self.wait_for(explorer, lambda result: not result["checking"])
        explorer.change({"root": boot["root"], "action": "toggle", "path": ["branch"]})
        explorer.change({"root": boot["root"], "action": "select", "path": ["branch"]})
        self.wait_for(explorer, lambda result: result["files"] == ["old.txt"])
        explorer.close()

        (branch / "old.txt").unlink()
        (branch / "new.txt").touch()
        entered, release = Event(), Event()

        def fail_refresh(path, **options):
            if path == branch:
                entered.set()
                release.wait(5)
                raise OSError("fixture refused")
            return scan_directory(path, **options)

        with patch("voice_harness.workspace_explorer.scan_directory", side_effect=fail_refresh):
            reopened = self.open()
            try:
                warm = reopened.current()
                self.assertTrue(entered.wait(2))
                self.assertNotEqual(warm["root"], boot["root"])
                self.assertEqual(warm["location"], str(branch))
                self.assertEqual(warm["files"], ["old.txt"])
                saved = warm["tree"]["children"][0]
                self.assertTrue(saved["cached"])
                self.assertTrue(saved["expanded"])
                self.assertEqual(saved["children"][0]["name"], "nested")
            finally:
                release.set()
            failed = self.wait_for(reopened, lambda result: not result["checking"])
            self.assertEqual(failed["files"], ["old.txt"])
            self.assertIn("Could not check", failed["status"])
        reopened.change({"root": warm["root"], "action": "refresh"})
        refreshed = self.wait_for(reopened, lambda result: not result["checking"])
        self.assertEqual(refreshed["files"], ["new.txt"])
        self.assertFalse(refreshed["tree"]["children"][0]["cached"])

    def test_large_listings_page_files_and_subfolders_independently(self):
        folders = [f"folder-{n:03}" for n in range(102)]
        files = [f"file-{n:06}.txt" for n in range(100_001)]

        def large_scan(path, **options):
            return (folders, files) if path == self.root else scan_directory(path, **options)

        with patch("voice_harness.workspace_explorer.scan_directory", side_effect=large_scan):
            explorer = self.open()
            first = self.wait_for(explorer, lambda result: not result["checking"])
            self.assertEqual(first["files"], files[:100])
            self.assertEqual(first["page"], {"index": 0, "pages": 1001, "first": 1, "last": 100, "count": 100_001})
            self.assertEqual(len(first["tree"]["children"]), 100)
            last = explorer.change({"root": first["root"], "action": "filePage", "page": 1000})
            self.assertEqual(last["files"], files[-1:])
            next_folders = explorer.change({"root": first["root"], "action": "folderPage", "path": [], "page": 1})
            self.assertEqual([row["name"] for row in next_folders["tree"]["children"]], folders[-2:])
            self.assertEqual(next_folders["files"], files[-1:])

    def test_listing_encoding_failure_keeps_saved_rows_and_worker_capacity(self):
        broken, later = self.root / "broken", self.root / "later"
        broken.mkdir()
        later.mkdir()
        (broken / "saved.txt").touch()
        (later / "ready.txt").touch()
        explorer = self.open()
        root = explorer.current()["root"]
        explorer.change({"action": "select", "root": root, "path": ["broken"]})
        self.wait_for(explorer, lambda result: result["files"] == ["saved.txt"])

        def malformed_listing(path, **options):
            if path == broken and not options["probe"]:
                return [], ["broken\ud800.txt"]
            return scan_directory(path, **options)

        with patch("voice_harness.workspace_explorer.scan_directory", side_effect=malformed_listing) as scan:
            explorer.change({"action": "refresh", "root": root})
            failed = self.wait_for(explorer, lambda result: not result["checking"])
            self.assertEqual(failed["files"], ["saved.txt"])
            self.assertIn("Could not check", failed["status"])
            explorer.change({"action": "select", "root": root, "path": ["later"]})
            ready = self.wait_for(explorer, lambda result: not result["checking"])
            self.assertEqual(ready["files"], ["ready.txt"])
            self.assertEqual(sum(call.args == (broken,) and not call.kwargs["probe"]
                                 for call in scan.call_args_list), 1)

    def test_panes_share_folder_checks_and_restore_independent_navigation(self):
        (self.root / "folder" / "nested").mkdir(parents=True)
        explorer = self.open()
        left = explorer.change({"action": "open", "view": "left"})
        explorer.change({"action": "open", "view": "right"})
        explorer.change({"action": "toggle", "root": left["root"], "view": "left", "path": ["folder"]})
        explorer.change({"action": "select", "root": left["root"], "view": "left", "path": ["folder"]})
        self.wait_for(explorer, lambda result: len(result["tree"]["children"]) > 0)
        right = explorer.change({"action": "open", "view": "right"})
        self.assertEqual(right["path"], ())
        self.assertFalse(right["tree"]["children"][0]["expanded"])
        explorer.close()

        reopened = self.open()
        left = reopened.change({"action": "open", "view": "left"})
        right = reopened.change({"action": "open", "view": "right"})
        self.assertEqual(left["path"], ("folder",))
        self.assertEqual(right["path"], ())
        self.assertTrue(left["tree"]["children"][0]["expanded"])
        self.assertFalse(right["tree"]["children"][0]["expanded"])
