import shutil
from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic, sleep
import unittest
from unittest.mock import patch

from voice_harness.code_graph import Cancelled, CodeGraph, git, main
from voice_harness.code_graph_parse import parse_python
from voice_harness.code_graph_worker import CodeGraphWorker
from voice_harness.contracts import VoiceError


@unittest.skipUnless(shutil.which("git"), "Git is required for commit fixtures.")
class CodeGraphTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        git(self.root, "init", "-q")
        self.index = CodeGraph(self.root)

    def write(self, name, source):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source, encoding="utf-8")

    def commit(self):
        git(self.root, "add", "-A", "--", "src")
        git(self.root, "-c", "user.name=Graph Fixture", "-c", "user.email=graph@example.invalid",
            "-c", "core.hooksPath=" + str(self.root / "no-hooks"), "commit", "-qm", "Synthetic source")

    def query(self, commit, action, **data):
        return self.index.query({"commit": commit, "action": action, **data})

    def test_graph_uses_commit_blobs_and_relinks_unchanged_callers(self):
        caller = "src/voice_harness/call.py"
        provider = "src/voice_harness/helper.py"
        self.write(caller, "from .helper import reply as render\n\ndef ask():\n    return render()\n")
        self.write(provider, "def reply():\n    return 'committed source'\n")
        self.commit()
        self.write(caller, "raise RuntimeError('uncommitted source')\n")
        git(self.root, "add", "--", caller)
        self.write("src/voice_harness/untracked.py", "raise RuntimeError('untracked source')\n")
        first = self.index.build("HEAD")
        sha = first["commit"]
        self.assertEqual((first["files"], first["parsed"]), (2, 2))
        graph = self.query(sha, "view")
        self.assertEqual(len(graph["edges"]), 1)
        edge = graph["edges"][0]
        self.assertEqual(edge["points"][0][0], graph["nodes"][0]["x"] + 174)
        site = self.query(sha, "detail", edge=edge["id"])["items"][0]
        self.assertEqual((site["path"], site["line"]), (caller, 1))
        source = self.query(sha, "source", **{"path": caller, "line": 1})
        self.assertEqual(source["lines"][0], "from .helper import reply as render")
        ask = self.query(sha, "search", text="ask")["items"][0]["id"]
        call = self.query(sha, "view", focus=ask)["edges"][0]
        self.assertEqual((call["kind"], call["confidence"]), ("call", "static"))
        self.assertEqual(self.index.build(sha)["parsed"], 0)

        self.write(caller, "from .helper import reply as render\n\ndef ask():\n    return render()\n")
        self.write(provider, "def other():\n    return 3\n")
        (self.root / "src/voice_harness/untracked.py").unlink()
        self.commit()
        second = CodeGraph(self.root).build("HEAD")
        self.assertEqual(second["parsed"], 1)
        self.assertEqual(self.query(second["commit"], "view", focus=ask)["edges"], [])
        detail = self.query(second["commit"], "detail", node=ask)
        self.assertEqual(detail["items"][0]["label"], "render")
        changes = self.query(second["commit"], "compare", base=sha)
        self.assertEqual([(item["kind"], item["path"]) for item in changes["items"]], [("changed", provider)])
        self.assertEqual(len(self.query(sha, "view", focus=ask)["edges"]), 1)
        with self.assertRaises(VoiceError):
            self.query(sha, "source", path="src/voice_harness/untracked.py", line=1)

    def test_cycles_and_forbidden_imports_have_committed_sites(self):
        call = "src/voice_harness/call.py"
        window = "src/voice_harness/window.py"
        self.write(call, "from . import window\nfrom PyQt6 import QtCore\n")
        self.write(window, "from . import call\n")
        self.write("src/voice_harness/broken.py", "def syntax error\n")
        self.commit()
        index = self.index.build("HEAD")
        findings = self.query(index["commit"], "findings")["items"]
        self.assertEqual([item["kind"] for item in findings].count("cycle"), 2)
        self.assertEqual([item["line"] for item in findings if item["kind"] == "boundary"], [1, 2])
        self.assertEqual([item["kind"] for item in findings].count("coverage"), 1)
        self.assertEqual(self.query(index["commit"], "view"), self.query(index["commit"], "view"))

    def test_compare_keeps_unavailable_core_file_and_check_reports_incomplete_coverage(self):
        path = "src/voice_harness/call.py"
        self.write(path, "def _again(): return _again()\n")
        self.commit()
        git(self.root, "branch", "release+test")
        base = self.index.build("release+test")["commit"]
        node = self.query(base, "search", text="_again")["items"][0]
        self.assertFalse(self.query(base, "detail", node=node["id"])["noKnownCallers"])
        self.assertEqual(self.query(base, "candidates")["total"], 0)
        self.write(path, "#" * (1024 * 1024 + 1))
        self.commit()
        output = StringIO()
        with redirect_stdout(output):
            self.assertEqual(main(["--root", str(self.root), "--check"]), 2)
        report = json.loads(output.getvalue())
        self.assertEqual(report["violations"], [])
        self.assertEqual(report["incompleteCore"][0]["path"], path)
        changes = self.query(report["commit"], "compare", base=base)["items"]
        self.assertEqual([item["kind"] for item in changes], ["changed", "coverage"])
        self.assertFalse(changes[0]["sourceAvailable"])

    def test_package_exports_take_precedence_and_skipped_columns_have_clear_routes(self):
        self.write("src/voice_harness/__init__.py", "class tools:\n    @staticmethod\n    def run(): pass\n")
        self.write("src/voice_harness/tools.py", "def run(): pass\n")
        self.write("src/voice_harness/a.py", "from voice_harness import tools\nfrom . import b\n"
                   "from . import c\ntools.run()\n")
        self.write("src/voice_harness/b.py", "from . import c\n")
        self.write("src/voice_harness/c.py", "")
        self.commit()
        indexed = self.index.build("HEAD")["commit"]
        snapshot = self.index.snapshot(indexed)
        self.assertEqual([edge["to"] for edge in snapshot["edges"] if edge["kind"] == "call"],
                         ["src/voice_harness/__init__.py::tools.run@3:4"])
        graph = self.query(indexed, "view")
        paths = {node["id"]: node for node in graph["nodes"]}
        direct = next(edge for edge in graph["edges"] if edge["from"].endswith("/a.py") and edge["to"].endswith("/c.py"))
        self.assertLess(direct["points"][2][1], paths["src/voice_harness/b.py"]["y"])

    def test_background_index_rejects_duplicate_start_and_can_cancel(self):
        worker = CodeGraphWorker(self.root)
        self.addCleanup(worker.close)
        entered = Event()
        finished = Event()

        def interrupted(_revision, progress, cancelled, _finalize):
            entered.set()
            progress(stage="Fixture progress", checked=1, total=2)
            self.assertTrue(worker.stop.wait(2))
            self.assertTrue(cancelled())
            finished.set()
            raise Cancelled

        with patch.object(worker.index, "build", interrupted):
            self.assertEqual(worker.start("HEAD")["status"], "running")
            self.assertTrue(entered.wait(2))
            with self.assertRaises(VoiceError):
                worker.start("HEAD")
            self.assertEqual(worker.cancel()["status"], "cancelling")
            self.assertTrue(finished.wait(2))
            deadline = monotonic() + 2
            while worker.current()["build"]["status"] == "cancelling" and monotonic() < deadline:
                sleep(.01)
            self.assertEqual(worker.current()["build"]["status"], "cancelled")
            self.assertEqual(worker.current()["snapshots"], [])

    def test_finalizing_rejects_cancellation_and_restart_recovers_build_status(self):
        self.write("src/voice_harness/call.py", "def run(): pass\n")
        self.commit()
        metadata = self.index.build("HEAD")
        worker = CodeGraphWorker(self.root)
        with worker.lock:
            worker.state = {"status": "running", "revision": "HEAD", "stage": "Reading Python facts", "checked": 1}
            worker.remember()
        self.assertEqual(CodeGraphWorker(self.root).current()["build"]["status"], "interrupted")
        worker.finalize(commit=metadata["commit"], parsed=0)
        self.assertEqual(worker.cancel()["status"], "finalizing")
        self.assertFalse(worker.stop.is_set())
        recovered = CodeGraphWorker(self.root).current()["build"]
        self.assertEqual((recovered["status"], recovered["commit"]), ("completed", metadata["commit"]))


class CodeGraphParseTests(unittest.TestCase):
    def test_lexical_shadowing_and_inferred_receiver(self):
        facts = parse_python(b"""
def reply(): pass
class Worker:
    def reply(self): pass
    async def run(self, reply):
        reply()
        self.reply()
        [reply() for reply in ()]
        (lambda reply: reply())(reply)
""")
        self.assertEqual([item["name"] for item in facts["symbols"]],
                         ["reply", "Worker", "Worker.reply", "Worker.run"])
        targets = [call[1][0] if call[1] else None for call in facts["calls"]]
        self.assertEqual(targets, [None, "inferred", None, None, None])

    def test_class_expression_scopes_and_rebound_receiver(self):
        facts = parse_python(b"""
def handler(): pass
class Worker:
    def handler(self): pass
    sequence = [handler() for _ in handler()]
    callback = lambda default=handler(): handler()
    def run(self, other):
        self = other
        self.handler()
""")
        targets = {line: [target for _, target, _, location in facts["calls"] if location == line]
                   for line in (5, 6, 9)}
        local = ["local", "handler@2:0"]
        member = ["local", "Worker.handler@4:4"]
        self.assertEqual(targets, {5: [member, local], 6: [member, local], 9: [None]})
