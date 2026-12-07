"""Offline coverage for inbox intake, task documents, and durable worker receipts."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread
from time import monotonic, sleep
import unittest
from unittest.mock import patch

from voice_harness.contracts import VoiceError
from voice_harness.harness import Harness, WorkerSpec
from voice_harness.state import State
from voice_harness.task_documents import publish_documents
from voice_harness.task_prompts import DEFAULT_PROMPT, read_prompt
from voice_harness.task_runner import AttemptFeedback, TaskRunner
from voice_harness.task_store import PLAN_SOURCE_LIMIT, TaskStore
from voice_harness.work_types import ResourceProfile, WorkRequest


class Workers:
    def __init__(self, harness):
        self.harness = harness
        self.started = Event()
        self.release = Event()
        self.release.set()
        self.calls = []

    def prepare(self, task, rules, progress, evidence, stop):
        kind = task["attempt"]["kind"]
        work = self.harness.submit_work(WorkRequest(kind), workflow_id=task["id"], job_id=task["attempt"]["id"])

        def run(work, artifacts, stop):
            self.calls.append((kind, work.scope.job_id, evidence))
            self.started.set()
            progress("Reading the fixture.")
            while not self.release.is_set() and not stop.wait(.02):
                pass
            if stop.is_set():
                return None
            answer = self.plan() if kind == "plan" else {"revision": "a" * 40, "report": "Timing finding."}
            if kind == "patch":
                answer = {"summary": "Changed the fixture and verified it.", "revision": "a" * 40,
                          "session": work.scope.job_id}
            return artifacts.save_result(json.dumps(answer).encode())

        return work, WorkerSpec("fixture", {kind: run}, lambda _: ResourceProfile(0, 0, 1)), False

    @staticmethod
    def plan():
        report = {"title": "Measure reconnect", "description": "Measure the fixture.", "acceptance": "A timing report.",
                  "kind": "report", "ready": True, "dependsOn": []}
        fix = {"title": "Remove extra wait", "description": "Use the timing findings.", "acceptance": "Check reconnect.",
               "kind": "fix", "ready": True, "dependsOn": [1]}
        return {"title": "Improve reconnect", "description": "Investigate and fix.", "acceptance": "Verified change.",
                "kind": "feature", "ready": True, "subtasks": [report, fix]}


class TaskTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.store = TaskStore(self.root / "tasks")
        self.store.prepare()
        self.harness = Harness(State(self.root))
        self.workers = Workers(self.harness)
        self.runner = TaskRunner(self.store, self.harness, self.workers)

    def rules(self, **overrides):
        return self.store.change({"action": "rules", "rules": {
            "project": "Fixture", "repository": str(self.root), "reportPaths": ["README.md"],
            "officeConfig": str(self.root / "office.json"), **overrides}})

    def rows(self):
        return self.store.snapshot()["tasks"]

    def change(self, task, action, **data):
        return self.store.change({"id": task["id"], "revision": task["revision"], "action": action, **data})

    def complete_next(self):
        started, rules, evidence = self.runner.next_task()
        failure = self.runner.execute(started, rules, evidence)
        self.runner.finish(started, failure)
        return started

    def test_inbox_deduplicates_across_restart_and_keep_original_capture(self):
        text = "- First note\n  Supporting context.\n- Next idea\n\nAnother paragraph."
        self.assertEqual(self.store.capture(text), 3)
        self.assertEqual(TaskStore(self.store.directory).capture(text + "\n"), 0)
        self.assertEqual(self.store.capture(text + "\n\nAnother paragraph."), 1)
        self.assertEqual(self.rows()[0]["source"], "- First note\n  Supporting context.")
        self.assertEqual(self.rows()[0]["state"], "draft")
        self.assertIsNone(self.runner.next_task())
        self.store.inbox.write_text(text, "utf-8")
        self.assertEqual(self.store.process_inbox(), {"added": 0})
        self.assertEqual(self.store.inbox.read_bytes(), b"")

    def test_headless_scan_waits_for_a_stable_inbox_revision(self):
        self.store.inbox.write_text("First draft", "utf-8")
        with patch("voice_harness.task_runner.monotonic", return_value=10):
            self.runner.scan()
        self.store.inbox.write_text("First draft with context", "utf-8")
        with patch("voice_harness.task_runner.monotonic", return_value=14):
            self.runner.scan()
        self.assertEqual(self.rows(), [])
        with patch("voice_harness.task_runner.monotonic", return_value=20):
            self.runner.scan()
            self.runner.scan()
        self.assertEqual([task["source"] for task in self.rows()], ["First draft with context"])
        self.assertEqual(self.store.inbox.read_bytes(), b"")
        self.store.inbox.write_text("First draft with context", "utf-8")
        with patch("voice_harness.task_runner.monotonic", return_value=25):
            self.runner.scan()
        self.assertEqual(self.store.inbox.read_text("utf-8"), "First draft with context")
        with patch("voice_harness.task_runner.monotonic", return_value=31):
            self.runner.scan()
        self.assertEqual(self.store.inbox.read_bytes(), b"")
        self.assertEqual([task["source"] for task in self.rows()], ["First draft with context"] * 2)

    def test_inbox_preserves_edits_made_before_clearing_and_retries_without_duplicates(self):
        self.store.inbox.write_text("First note", "utf-8")
        capture = self.store.capture

        def append_before_clear(text, **kwargs):
            added = capture(text, **kwargs)
            self.store.inbox.write_text("First note\n\nNew note", "utf-8")
            return added

        with patch.object(self.store, "capture", side_effect=append_before_clear):
            result = self.store.process_inbox()
        self.assertEqual(result["added"], 1)
        self.assertIn("changed during capture", result["warning"])
        self.assertEqual(self.store.inbox.read_text("utf-8"), "First note\n\nNew note")
        self.assertEqual(TaskStore(self.store.directory).process_inbox(), {"added": 1})
        self.assertEqual([task["title"] for task in self.rows()], ["First note", "New note"])
        self.assertEqual(self.store.inbox.read_bytes(), b"")

    def test_inbox_archives_the_rotated_revision_and_preserves_a_new_file(self):
        self.store.inbox.write_text("First note", "utf-8")
        rename = Path.rename

        def edit_at_rotation(path, target):
            path.write_text("First note\n\nEdit arriving at rotation", "utf-8")
            archive = rename(path, target)
            path.write_text("Next batch", "utf-8")
            return archive

        with patch.object(Path, "rename", edit_at_rotation):
            self.assertEqual(self.store.process_inbox(), {"added": 2})
        self.assertEqual([task["title"] for task in self.rows()], ["First note", "Edit arriving at rotation"])
        self.assertEqual(self.store.inbox.read_text("utf-8"), "Next batch")
        archived, = (self.store.directory / "inbox-archive").glob("*.md")
        self.assertEqual(archived.read_text("utf-8"), "First note\n\nEdit arriving at rotation")
        self.assertEqual(self.store.process_inbox(), {"added": 1})

    def test_inbox_recovers_receipts_after_rotation_before_capturing_the_next_batch(self):
        note = "Check backups"
        self.store.inbox.write_text(note, "utf-8")
        with patch.object(self.store, "finish_inbox_drain", side_effect=OSError("Interrupted rotation")):
            result = self.store.process_inbox()
        self.assertEqual(result["added"], 1)
        self.assertIn("retry", result["warning"])
        original, = self.rows()
        self.change(original, "delete")
        self.store.inbox.write_text(note, "utf-8")
        reopened = TaskStore(self.store.directory)
        reopened.prepare()
        self.assertEqual(reopened.process_inbox(), {"added": 1})
        repeated, = self.rows()
        self.assertEqual(repeated["source"], note)
        self.assertNotEqual(repeated["id"], original["id"])
        self.assertEqual(self.store.inbox.read_bytes(), b"")

    def test_inbox_keeps_notes_when_capture_fails(self):
        self.store.inbox.write_text("Keep this note", "utf-8")
        with patch.object(self.store, "put", side_effect=VoiceError("Fixture storage error")):
            with self.assertRaisesRegex(VoiceError, "Fixture storage error"):
                self.store.process_inbox()
        self.assertEqual(self.rows(), [])
        self.assertEqual(self.store.inbox.read_text("utf-8"), "Keep this note")
        self.assertEqual(self.store.process_inbox(), {"added": 1})

    def test_inbox_retries_document_publication_without_recapturing(self):
        self.store.inbox.write_text("Keep this inbox note", "utf-8")
        self.runner.scan()
        with patch("voice_harness.task_runner.monotonic", return_value=self.runner.inbox_since + 6):
            with patch("voice_harness.task_runner.publish_documents", side_effect=OSError("Fixture output error")):
                self.runner.scan()
            task, = self.rows()
            self.assertIsNone(self.runner.processed_inbox)
            self.assertEqual(self.store.inbox.read_bytes(), b"")
            self.runner.scan()
            self.assertTrue((self.store.documents / (task["id"] + ".md")).is_file())
        self.assertEqual([row["id"] for row in self.rows()], [task["id"]])

    def test_inbox_keeps_indented_paragraphs_and_rejects_malformed_file(self):
        self.store.inbox.write_bytes(b"invalid\x00note")
        self.runner.scan()
        self.assertEqual(self.rows(), [])
        self.assertIn("UTF-8", self.store.snapshot()["intake"])
        note = "- Add logging\n\n  Do not log credentials."
        self.assertEqual(self.store.capture(note + "\n\nAn unrelated idea."), 2)
        self.assertEqual(self.rows()[0]["source"], note)

    def test_add_and_delete_preserve_subtasks_and_update_dependencies(self):
        data = {"action": "add", "id": "1" * 32, "title": "Manual task", "description": "Work description",
                "acceptance": "Reviewed changes", "project": "Fixture", "kind": "fix", "priority": 3,
                "automatic": False}
        parent = self.store.change(data)["id"]
        self.assertEqual(self.store.change(data), {"id": parent})
        task, = self.rows()
        self.assertEqual((task["source"], task["state"], task["priority"], task["automatic"]), ("", "draft", 3, False))
        self.change(task, "subtask", title="Keep this subtask")
        child = next(item["id"] for item in self.rows() if item["parent"] == parent)
        dependent = self.store.change({"action": "add", "title": "Dependent task"})["id"]
        self.change(self.store.detail(dependent), "dependency", dependency=parent, add=True)
        self.change(self.store.detail(dependent), "ready")
        document = publish_documents(self.store, parent)
        with self.assertRaisesRegex(VoiceError, "changed"):
            self.change(task, "delete")
        self.assertTrue(document.is_file())
        self.change(self.store.detail(parent), "delete")
        self.assertFalse(document.exists())
        with self.assertRaisesRegex(VoiceError, "no longer exists"):
            self.store.detail(parent)
        self.assertIsNone(self.store.detail(child)["parent"])
        waiting = self.store.detail(dependent)
        self.assertEqual((waiting["dependencies"], waiting["state"]), ([], "needs_you"))
        self.assertIn("Manual task", waiting["reason"])

    def test_running_task_cannot_be_deleted(self):
        self.rules(model="fixture")
        self.store.capture("Plan this task")
        task, _, _ = self.runner.next_task()
        with self.assertRaisesRegex(VoiceError, "Stop the current attempt"):
            self.change(task, "delete")
        self.assertEqual(self.store.detail(task["id"])["state"], "running")

    def test_triage_refuses_existing_subtasks_before_queuing(self):
        self.rules(model="fixture")
        self.store.capture("A parent")
        self.change(self.rows()[0], "subtask", title="A child")
        parent = self.rows()[0]
        with self.assertRaisesRegex(VoiceError, "already has subtasks"):
            self.change(parent, "triage")
        self.assertEqual(self.rows()[0]["revision"], parent["revision"])
        self.assertIsNone(self.runner.next_task())
        self.assertEqual(self.rows()[0]["state"], "draft")

    def test_validated_model_promotes_only_notes_within_the_plan_limit(self):
        self.store.capture("Normal note\n\n" + "x" * (PLAN_SOURCE_LIMIT + 1))
        self.rules(model="   ")
        self.assertEqual([task["state"] for task in self.rows()], ["draft", "draft"])
        self.rules(model="fixture")
        normal, long_note = self.rows()
        self.assertEqual((normal["state"], long_note["state"]), ("untriaged", "draft"))
        self.assertIn("Split", long_note["reason"])
        with self.assertRaisesRegex(VoiceError, "Split"):
            self.change(long_note, "triage")

    def test_blocker_updates_the_markdown_without_a_worker_start(self):
        self.rules(autoFixes=True)
        self.store.capture("Fix incomplete brief.")
        task, = self.rows()
        self.change(task, "edit", title=task["title"], description=task["description"], kind="fix",
                    priority=task["priority"], project=task["project"], automatic=True)
        self.change(self.rows()[0], "ready")
        document = publish_documents(self.store, task["id"])
        self.assertIn("· ready", document.read_text("utf-8"))
        self.assertIsNone(self.runner.next_task())
        self.assertIn("acceptance criteria before running", document.read_text("utf-8"))

    def test_explicit_child_dependency_is_shown_once(self):
        self.store.capture("A parent")
        self.change(self.rows()[0], "subtask", title="A child")
        parent, child = self.rows()
        self.change(parent, "dependency", dependency=child["id"], add=True)
        parent, child = self.rows()
        self.assertEqual(child["blocks"], [parent["id"]])
        self.assertEqual(parent["waiting"], [child["id"]])

    def test_plan_review_and_patch_dependency_and_document_history(self):
        self.rules(model="fixture", autoReports=True, autoFixes=True)
        self.store.capture("Investigate slow reconnect, then fix it if the cause is simple.")
        self.assertEqual(self.complete_next()["attempt"]["kind"], "plan")
        parent, report, fix = self.rows()
        self.assertEqual(parent["children"], [report["id"], fix["id"]])
        self.assertEqual(fix["waiting"], [report["id"]])
        self.assertEqual(fix["display"], "blocked")
        with self.assertRaisesRegex(VoiceError, "cycle"):
            self.change(report, "dependency", dependency=parent["id"], add=True)
        self.assertEqual(self.complete_next()["attempt"]["kind"], "report")
        report = self.rows()[1]
        self.assertEqual(report["state"], "needs_review")
        self.assertEqual(report["results"][0]["summary"], "Timing finding.")
        self.assertIsNone(self.runner.next_task())
        self.change(report, "accept")
        self.assertEqual(self.complete_next()["attempt"]["kind"], "patch")
        self.assertEqual(self.workers.calls[-1][2], "Timing finding.")
        fix = self.rows()[2]
        self.change(fix, "note", text="Follow-up check from Marc.")
        with self.assertRaisesRegex(VoiceError, "changed"):
            self.change(fix, "note", text="Stale edit.")
        document = publish_documents(self.store, fix["id"]).read_text("utf-8")
        self.assertIn(f"{report['id']}.md", document)
        self.assertIn("Changed the fixture and verified it.", document)
        self.assertIn("Follow-up check from Marc.", document)
        self.assertIn(f"{parent['id']}.md", document)
        self.change(self.rows()[2], "accept")
        self.assertEqual(self.rows()[0]["display"], "needs_review")

    def test_model_output_cannot_change_worker_authority(self):
        self.rules(model="fixture")
        self.store.capture("Investigate reconnect.")
        self.complete_next()
        self.assertIsNone(self.runner.next_task())
        self.assertEqual([kind for kind, _, _ in self.workers.calls], ["plan"])

    def test_planning_jobs_pin_the_activated_prompt_revision(self):
        self.store.prompt_choices()
        original = self.store.prompts / DEFAULT_PROMPT.name
        self.assertEqual(original.read_bytes(), DEFAULT_PROMPT.read_bytes())
        self.rules(model="fixture")
        self.store.capture("First note\n\nSecond note")
        alternative = self.store.prompts / "alternate.md"
        header = "---\nkind: prompt\nscope: task-manager\n---\n"
        alternative.write_text(header + "First version\n", encoding="utf-8")
        first = read_prompt(alternative)
        self.store.activate_prompt(first.name, first.revision)
        alternative.write_text(header + "Second version\n", encoding="utf-8")
        second = read_prompt(alternative)

        with self.assertRaisesRegex(VoiceError, "changed on disk"):
            self.store.activate_prompt(first.name, first.revision)
        unrelated = self.store.prompts / "unrelated.md"
        unrelated.write_text(header.replace("task-manager", "chat") + "A different prompt\n", encoding="utf-8")
        with self.assertRaisesRegex(VoiceError, "scope: task-manager"):
            self.store.activate_prompt(unrelated.name, second.revision)
        task, rules, evidence = self.runner.next_task()
        self.assertEqual(rules["planningPrompt"], first)
        self.assertEqual(task["attempt"]["prompt"], {"name": first.name, "revision": first.revision})
        self.store.activate_prompt(second.name, second.revision)
        with TaskStore(self.store.directory).connect() as db:
            self.assertEqual(self.store.planning_prompt(db), second)
        self.runner.finish(task, self.runner.execute(task, rules, evidence))
        _, rules, _ = self.runner.next_task()
        self.assertEqual(rules["planningPrompt"], second)

    def test_reconciles_committed_result_without_rerunning(self):
        self.rules(model="fixture")
        self.store.capture("Plan this once.")
        task, rules, evidence = self.runner.next_task()
        self.runner.execute(task, rules, evidence)
        self.assertEqual(self.harness.queue.status(task["attempt"]["id"]), "completed")
        self.runner.recover()
        self.assertEqual(len(self.rows()), 3)
        self.assertEqual(len(self.workers.calls), 1)
        self.runner.recover()
        self.assertEqual(len(self.rows()), 3)

    def test_interrupted_attempt_is_visible_and_not_replayed(self):
        self.rules(model="fixture")
        self.store.capture("Prepare a plan.")
        task, _, _ = self.runner.next_task()
        self.runner.recover()
        item = self.rows()[0]
        self.assertEqual(item["state"], "needs_you")
        self.assertIn("interrupted", item["reason"])
        self.assertEqual(item["attempt"]["id"], task["attempt"]["id"])
        self.assertIsNone(self.runner.next_task())

    def test_cancel_reaches_the_claimed_job_and_retains_task(self):
        self.rules(model="fixture")
        self.store.capture("Prepare a plan that can be stopped.")
        self.workers.release.clear()
        self.runner.start()
        self.addCleanup(self.runner.thread.join, 4)
        self.addCleanup(self.runner.close)
        self.assertTrue(self.workers.started.wait(4))
        item = self.rows()[0]
        self.change({**item, "revision": item["revision"] - 1}, "stop", attempt=item["attempt"]["id"])
        deadline = monotonic() + 4
        while monotonic() < deadline and self.rows()[0]["state"] != "paused":
            sleep(.025)
        self.assertEqual(self.rows()[0]["state"], "paused")
        self.assertEqual(self.harness.queue.status(item["attempt"]["id"]), "cancelled")

    def test_stop_cancels_planning_during_route_selection(self):
        self.rules(model="fixture")
        self.store.capture("Prepare a plan that is still finding a worker.")
        selecting = Event()
        stopped = Event()

        def find_worker(task, rules, progress, evidence, stop):
            selecting.set()
            if stop.wait(3):
                stopped.set()
            return None

        self.addCleanup(self.runner.thread.join, 4)
        self.addCleanup(self.runner.close)
        with (patch.object(self.workers, "prepare", side_effect=find_worker),
              patch("voice_harness.task_runner.SCAN_INTERVAL", .025)):
            self.runner.start()
            self.assertTrue(selecting.wait(3))
            task, = self.rows()
            self.change(task, "stop", attempt=task["attempt"]["id"])
            self.assertTrue(stopped.wait(1))
            deadline = monotonic() + 2
            while monotonic() < deadline and self.rows()[0]["state"] != "paused":
                sleep(.025)
            self.assertEqual(self.rows()[0]["state"], "paused")
            self.assertIsNone(self.harness.queue.status(task["attempt"]["id"]))

    def test_invalid_result_arriving_during_cancel_keeps_validation_diagnostic(self):
        self.rules(model="fixture", autoReports=True)
        self.store.capture("Investigate reconnect.")
        self.complete_next()
        report, _, _ = self.runner.next_task()
        key = report["attempt"]["id"]
        self.harness.submit_work(WorkRequest("fixture"), workflow_id=report["id"], job_id=key)
        worker = WorkerSpec("fixture", {"fixture": lambda work, artifacts, stop:
                            artifacts.save_result(b'{"revision":"fixture"}')}, lambda _: ResourceProfile(0, 0, 1))
        self.harness.run_next(worker, job_id=key)
        self.change(self.rows()[1], "stop", attempt=key)
        self.runner.finish(report, AttemptFeedback())
        item = self.rows()[1]
        self.assertEqual(item["state"], "needs_you")
        self.assertIn("invalid", item["reason"])
        self.assertEqual(item["results"], [])

    def test_unconfirmed_codex_stop_remains_needs_you_with_the_session(self):
        self.rules(model="fixture", autoReports=True, autoFixes=True)
        self.store.capture("Investigate reconnect, then fix it.")
        self.complete_next()
        self.complete_next()
        self.change(self.rows()[1], "accept")
        task, _, _ = self.runner.next_task()
        key = task["attempt"]["id"]
        self.change(self.rows()[2], "stop", attempt=key)
        self.runner.finish(task, AttemptFeedback("Codex did not confirm the stop.", stop_unconfirmed=True))
        item = self.rows()[2]
        self.assertEqual(item["state"], "needs_you")
        self.assertEqual(item["reason"], "Codex did not confirm the stop.")
        self.assertEqual(item["sessions"], [key])

    def test_cancelled_patch_preserves_the_completed_artifact(self):
        self.rules(model="fixture", autoReports=True, autoFixes=True)
        self.store.capture("Investigate reconnect, then fix it.")
        self.complete_next()
        self.complete_next()
        self.change(self.rows()[1], "accept")
        task, _, _ = self.runner.next_task()
        key = task["attempt"]["id"]
        self.harness.submit_work(WorkRequest("fixture", retain_result_on_cancel=True), workflow_id=task["id"], job_id=key)

        def finish_after_stop(work, artifacts, stop):
            self.harness.cancel_work(work)
            self.assertTrue(stop.is_set())
            return artifacts.save_result(b'{"summary":"Verified patch","revision":"fixture"}')

        worker = WorkerSpec("fixture", {"fixture": finish_after_stop}, lambda _: ResourceProfile(0, 0, 1))
        self.harness.run_next(worker, job_id=key)
        self.assertEqual(self.harness.queue.status(key), "cancelled")
        self.assertIsNotNone(self.harness.queue.result(key))
        self.change(self.rows()[2], "stop", attempt=key)
        self.runner.finish(task, AttemptFeedback())
        item = self.rows()[2]
        self.assertEqual(item["state"], "paused")
        self.assertEqual(item["results"][0]["summary"], "Verified patch")

    def test_thread_start_failure_does_not_stop_later_tasks(self):
        self.rules(model="fixture")
        self.store.capture("First note\n\nSecond note")
        launches = []

        def thread(*args, **kwargs):
            launches.append(None)
            if len(launches) == 1:
                raise RuntimeError("Fixture thread failure")
            return Thread(*args, **kwargs)

        self.addCleanup(self.runner.thread.join, 4)
        self.addCleanup(self.runner.close)
        with (patch("voice_harness.task_runner.Thread", side_effect=thread),
              patch("voice_harness.task_runner.SCAN_INTERVAL", .025)):
            self.runner.start()
            deadline = monotonic() + 4
            while monotonic() < deadline and self.rows()[1]["state"] != "ready":
                sleep(.025)
            self.assertEqual(self.rows()[0]["state"], "needs_you")
            self.assertEqual(self.rows()[1]["state"], "ready")

    def test_shutdown_signals_active_job_and_bounds_failed_finalization(self):
        self.rules(model="fixture")
        self.store.capture("Prepare a plan that can be interrupted.")
        self.workers.release.clear()
        self.runner.start()
        self.addCleanup(self.runner.thread.join, 4)
        self.addCleanup(self.runner.close)
        self.assertTrue(self.workers.started.wait(4))
        item = self.rows()[0]
        with (patch.object(self.store, "prepare", side_effect=OSError("Fixture store error")),
              patch.object(self.runner, "finish", side_effect=OSError("Fixture finalization error")) as finish,
              patch("voice_harness.task_runner.SHUTDOWN_SECONDS", .35),
              patch("voice_harness.task_runner.SCAN_INTERVAL", .025)):
            self.runner.close()
            self.runner.thread.join(3)
            self.assertTrue(self.runner.stopped)
            self.assertTrue(finish.called)
        self.assertEqual(self.harness.queue.status(item["attempt"]["id"]), "cancelled")
        self.assertEqual(self.rows()[0]["state"], "running")
        self.runner.recover()
        self.assertEqual(self.rows()[0]["state"], "needs_you")
