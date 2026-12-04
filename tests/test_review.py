import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from threading import Event, Thread
from time import monotonic, sleep
import unittest
from unittest.mock import patch
from uuid import uuid4

from http.server import ThreadingHTTPServer
import requests

from voice_harness.contracts import VoiceError
from voice_harness.harness import Harness
from voice_harness.review import RemoteReview, submit_review
from voice_harness.review_cli import committed_snapshot
from voice_harness.review_contract import encode, snapshot
from voice_harness.review_runtime import ReviewFailure
from voice_harness.review_server import PREFIX, ReviewHandler, ReviewWorker
from voice_harness.state import State


REQUEST = {"revision": "a" * 40, "task": "Check the documented default.",
           "files": {"guide.md": "Default is 6.\n", "main.py": "DEFAULT = 4\n"}}


class Runtime:
    def __init__(self):
        self.started = Event()
        self.release = Event()
        self.calls = []

    def run(self, request, stop, progress):
        self.calls.append(request)
        progress("reviewing")
        self.started.set()
        end = monotonic() + 4
        while not self.release.is_set() and monotonic() < end and not stop.wait(0.01):
            pass
        return {"revision": request["revision"], "report": "guide.md:1 disagrees with main.py:1"}


class ReviewTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.harness = Harness(State(self.root / "client"))
        self.runtime = Runtime()
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), ReviewHandler)
        self.addCleanup(self.server.server_close)
        self.server.clients = {"127.0.0.1"}
        self.node = str(uuid4())
        self.key = "1" * 64
        self.server.authorization = ("Bearer " + self.key).encode()
        self.worker = ReviewWorker(self.root / "jobs", self.node, self.runtime)
        self.server.worker = self.worker
        self.addCleanup(self.worker.close)
        serving = Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02})
        serving.start()
        self.addCleanup(serving.join, 3)
        self.addCleanup(self.server.shutdown)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        self.results, self.progress = [], []
        self.remote = RemoteReview(self.url, self.node, self.key, progress=self.progress.append,
                                   completed=self.results.append)

    def test_claim_reads_only_granted_snapshot_and_saves_result_with_lineage(self):
        self.assertEqual(self.remote.status()["node"], self.node)
        work = submit_review(self.harness, REQUEST, workflow_id="fixture", turn_id="earlier")
        self.runtime.release.set()
        with self.harness.events.subscribe({"artifact.ready"}) as events:
            self.harness.run_next(self.remote.worker())
            event = events.get(timeout=2)
        self.assertEqual(self.harness.queue.status(work.scope.job_id), "completed")
        self.assertEqual(self.runtime.calls, [REQUEST])
        self.assertEqual(event.scope, work.scope)
        self.assertEqual(self.harness.catalog.describe(event.artifact).producer, work.scope)
        self.assertIn("guide.md:1", self.results[0]["report"])

    def test_authentication_and_cancellation(self):
        for headers in ({}, {"Authorization": "Bearer " + self.key, "Origin": "https://example.test"}):
            with requests.get(self.url + PREFIX + "/status", headers=headers, timeout=2) as response:
                self.assertEqual(response.status_code, 403)
        with self.assertRaises(VoiceError):
            RemoteReview(self.url, str(uuid4()), self.key).status()
        work = submit_review(self.harness, REQUEST)
        processing = Thread(target=self.harness.run_next, args=(self.remote.worker(),))
        processing.start()
        self.addCleanup(processing.join, 4)
        self.assertTrue(self.runtime.started.wait(2))
        self.harness.cancel_work(work)
        processing.join(3)
        self.assertEqual(self.harness.queue.status(work.scope.job_id), "cancelled")
        end = monotonic() + 2
        while self.worker.status()["busy"] and monotonic() < end:
            sleep(0.02)
        self.assertEqual(self.worker.inspect(work.scope.job_id)["state"], "cancelled")
        self.assertFalse(self.results)

    def test_task_report_can_only_be_claimed_by_exact_job_id(self):
        work = submit_review(self.harness, REQUEST, targeted=True)
        self.runtime.release.set()
        self.assertIsNone(self.harness.run_next(self.remote.worker()))
        self.assertEqual(self.harness.queue.status(work.scope.job_id), "queued")
        self.assertEqual(self.harness.run_next(self.remote.worker(), job_id=work.scope.job_id), work)
        self.assertEqual(self.harness.queue.status(work.scope.job_id), "completed")

    def test_duplicate_and_restart_receipts(self):
        scope = {"job_id": uuid4().hex, "workflow_id": "fixture", "turn_id": None}
        ident = scope["job_id"]
        payload = {"scope": scope, "input": REQUEST}
        self.worker.submit(payload)
        self.assertTrue(self.runtime.started.wait(2))
        self.assertEqual(self.worker.submit(payload)["scope"], scope)
        with self.assertRaises(ValueError):
            self.worker.submit({"scope": scope, "input": {**REQUEST, "task": "Different task"}})
        self.runtime.release.set()
        end = monotonic() + 2
        while self.worker.status()["busy"] and monotonic() < end:
            sleep(0.02)
        recovered = ReviewWorker(self.root / "jobs", self.node, self.runtime)
        self.assertEqual(recovered.submit(payload)["state"], "completed")
        self.assertEqual(len(self.runtime.calls), 1)
        other = {**scope, "job_id": uuid4().hex}
        recovered.cancel(other["job_id"], other)
        self.assertEqual(recovered.submit({"scope": other, "input": REQUEST})["state"], "cancelled")
        self.assertEqual(recovered.inspect(ident)["result"]["revision"], REQUEST["revision"])
        receipt_path = self.root / "jobs" / (ident + ".json")
        receipt = json.loads(receipt_path.read_bytes())
        receipt.update(state="running", stage="reviewing", result=None)
        receipt_path.write_bytes(encode(receipt))
        restarted = ReviewWorker(self.root / "jobs", self.node, self.runtime)
        self.assertEqual(restarted.submit(payload)["state"], "interrupted")
        self.assertEqual(len(self.runtime.calls), 1)

    def test_cancelled_cleanup_error_is_retried_until_the_receipt_is_durable(self):
        scope = {"job_id": uuid4().hex, "workflow_id": "fixture", "turn_id": None}
        started, failed_save, allow_save = Event(), Event(), Event()
        self.addCleanup(allow_save.set)
        save = self.worker.save

        def cleanup_error(_request, stop, _progress):
            started.set()
            self.assertTrue(stop.wait(2))
            raise ReviewFailure("Synthetic cleanup failure.")

        def save_with_failure(receipt, **changes):
            if receipt["state"] == "cancelled" and not allow_save.is_set():
                failed_save.set()
                raise OSError("Synthetic receipt write failure.")
            save(receipt, **changes)

        with (patch.object(self.runtime, "run", side_effect=cleanup_error),
              patch.object(self.worker, "save", side_effect=save_with_failure)):
            self.worker.submit({"scope": scope, "input": REQUEST})
            self.assertTrue(started.wait(2))
            self.worker.cancel(scope["job_id"], scope)
            self.assertTrue(failed_save.wait(2))
            self.assertTrue(self.worker.status()["busy"])
            self.assertEqual(self.worker.inspect(scope["job_id"])["state"], "cancelling")
            allow_save.set()
            end = monotonic() + 2
            while self.worker.status()["busy"] and monotonic() < end:
                sleep(0.02)
        self.assertFalse(self.worker.status()["busy"])
        persisted = ReviewWorker(self.root / "jobs", self.node, self.runtime).inspect(scope["job_id"])
        self.assertEqual((persisted["state"], persisted["error"]), ("cancelled", "Synthetic cleanup failure."))

    def test_invalid_snapshot_paths_and_content(self):
        for path in ("../main.py", "C:/../a", "/absolute", "a\\b"):
            with self.subTest(path=path), self.assertRaises(ValueError):
                snapshot({**REQUEST, "files": {path: "test"}})
        with self.assertRaises(ValueError):
            snapshot({**REQUEST, "files": {"a": "binary\x00"}})

    def test_snapshot_uses_only_selected_files_at_the_commit(self):
        repo = self.root / "repo"
        repo.mkdir()

        def git(*args):
            subprocess.run(["git", "-C", str(repo), *args], capture_output=True, check=True, timeout=5,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))

        git("init", "-q")
        guide = repo / "guide.md"
        guide.write_bytes(b"Committed guide\n")
        (repo / "other.txt").write_bytes(b"Outside grant\n")
        git("add", "guide.md", "other.txt")
        git("-c", "core.hooksPath=", "-c", "user.name=Fixture", "-c", "user.email=fixture@example.test",
            "commit", "-qm", "Synthetic review fixture")
        guide.write_bytes(b"Uncommitted change\n")
        data = committed_snapshot(repo, "HEAD", "Review the guide.", ["guide.md"])
        self.assertEqual(data["files"], {"guide.md": "Committed guide\n"})
        self.assertRegex(data["revision"], r"^[0-9a-f]{40,64}$")
