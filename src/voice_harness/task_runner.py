"""Headless task intake and orchestration. The harness owns each execution claim."""

from concurrent.futures import Future
from dataclasses import asdict, dataclass
import json
from sqlite3 import Error as StateError
from subprocess import SubprocessError
from threading import Event, Thread
from time import monotonic
from uuid import uuid4

from .contracts import VoiceError
from .hardware import available_nvidia_vram
from .local_files import DocumentVersion
from .task_documents import publish_documents
from .task_store import PLAN_SOURCE_LIMIT, PLAN_TOO_LONG, execution_problem, fields, new_task, task_graph


SCAN_INTERVAL = 1
SETTLE_SECONDS = 5
SHUTDOWN_SECONDS = 15
UNFINISHED = ("running", "cancelling")


@dataclass(frozen=True)
class AttemptFeedback:
    message: str = ""
    stop_unconfirmed: bool = False


def plan_fields(value, project, priority):
    if not isinstance(value, dict) or type(value.get("ready")) is not bool:
        raise VoiceError("The local model did not return a valid task plan. Edit the brief or try planning again.")
    data = fields({**value, "project": project, "priority": priority})
    ready = bool(value["ready"] and data["description"] and data["acceptance"] and data["kind"] != "idea")
    return data, "ready" if ready else "draft"


def apply_plan(store, db, task, output):
    raw = output.decode().strip()
    if raw.startswith("```json\n") and raw.endswith("```"):
        raw = raw[8:-3].strip()
    plan = json.loads(raw)
    if not isinstance(plan, dict):
        raise VoiceError("The local model did not return a task object. Edit the brief or try planning again.")
    data, state = plan_fields(plan, task["project"], task["priority"])
    children = plan.get("subtasks", [])
    if not isinstance(children, list) or len(children) > 12:
        raise VoiceError("The local model returned too many subtasks. Split the note or edit the brief.")
    previous = [child for child in store.tasks(db).values() if child["parent"] == task["id"]]
    if previous:
        raise VoiceError("This task already has subtasks. Edit the plan in Tasks to preserve their history.")
    planned = []
    for child in children:
        child_data, child_state = plan_fields(child, task["project"], task["priority"])
        dependencies = child.get("dependsOn", [])
        if not isinstance(dependencies, list) or any(type(index) is not int or not 1 <= index <= len(planned)
                                                     for index in dependencies):
            raise VoiceError("The planning model returned an invalid subtask dependency.")
        item = new_task(child_data, parent=task["id"], state=child_state)
        item["automatic"] = task["automatic"]
        item["dependencies"] = list(dict.fromkeys(planned[index - 1]["id"] for index in dependencies))
        planned.append(item)
    for item in planned:
        store.put(db, item, initial=True)
    task.update(data, state=state, reason="" if state == "ready" else "Review the draft and mark it ready when scoped.")
    store.add_note(task, "Planning model", f"Prepared a task brief and {len(planned)} subtasks from the inbox note.")


class TaskRunner:
    def __init__(self, store, harness, workers):
        self.store, self.harness, self.workers = store, harness, workers
        self.stopping = Event()
        self.thread = Thread(target=self.loop, name="task-orchestrator", daemon=True)
        self.active_work = None
        self.observed_inbox = None
        self.processed_inbox = None
        self.inbox_since = 0
        self.documents_pending = False

    def start(self):
        self.thread.start()

    def close(self):
        self.stopping.set()

    @property
    def stopped(self):
        return not self.thread.is_alive()

    def scan(self):
        if self.documents_pending:
            self.refresh_documents()
        try:
            if self.store.inbox.is_symlink() or self.store.inbox.resolve() != self.store.inbox:
                raise VoiceError("The inbox must be a regular file in the task store.")
            current = DocumentVersion.read(self.store.inbox)
        except VoiceError as exc:
            self.store.report_intake(str(exc))
            self.processed_inbox = None
            return
        if current.revision != self.observed_inbox:
            self.observed_inbox, self.inbox_since = current.revision, monotonic()
        elif current.revision != self.processed_inbox and monotonic() - self.inbox_since >= SETTLE_SECONDS:
            result = self.store.process_inbox(current.revision)
            if result is None:
                return
            if warning := result.get("warning"):
                self.store.report_intake(warning)
                self.inbox_since = monotonic()
            published = self.refresh_documents()
            if current.text and not warning:
                self.observed_inbox = self.processed_inbox = None
            elif published and not warning:
                self.processed_inbox = current.revision

    def refresh_documents(self):
        try:
            publish_documents(self.store)
        except (OSError, StateError, VoiceError):
            self.documents_pending = True
            return False
        self.documents_pending = False
        return True

    def loop(self):
        future = task = stop = None
        shutdown_deadline = None
        while True:
            stopping = self.stopping.is_set()
            if stopping:
                if future is None:
                    return
                if shutdown_deadline is None:
                    shutdown_deadline = monotonic() + SHUTDOWN_SECONDS
                if monotonic() >= shutdown_deadline:
                    # The durable attempt remains available to recover on the next start.
                    return
            try:
                if future is not None:
                    if future.done():
                        self.finish(task, future.result())
                        future = task = stop = self.active_work = None
                    elif stopping or self.cancelled(task):
                        stop.set()
                        if self.active_work:
                            self.harness.cancel_work(self.active_work)
                if not stopping and not self.stopping.is_set():
                    self.store.prepare()
                    self.scan()
                    if future is None and not self.stopping.is_set():
                        self.recover()
                        candidate = self.next_task()
                        if candidate:
                            task, rules, evidence = candidate
                            future = Future()
                            stop = Event()
                            try:
                                Thread(target=self.run_attempt, args=(future, task, rules, evidence, stop),
                                       name="task-worker", daemon=True).start()
                            except RuntimeError:
                                future.set_result(AttemptFeedback("The task worker could not start. Mark ready to try again."))
            except (OSError, StateError, VoiceError):
                # Retry store failures during operation or until the shutdown deadline.
                pass
            if stopping:
                if future is not None:
                    Event().wait(min(SCAN_INTERVAL, max(0, shutdown_deadline - monotonic())))
            else:
                self.stopping.wait(SCAN_INTERVAL)

    def run_attempt(self, future, task, rules, evidence, stop):
        future.set_result(self.execute(task, rules, evidence, stop=stop))

    def cancelled(self, task):
        with self.store.connect() as db:
            row = db.execute("SELECT body FROM task WHERE id=?", (task["id"],)).fetchone()
        return row is None or json.loads(row[0])["state"] == "cancelling"

    def next_task(self):
        candidate, changed = None, False
        with self.store.connect(write=True) as db:
            tasks, rules = self.store.tasks(db), self.store.rules(db)
            edges, _ = task_graph(tasks)
            ordered = sorted(tasks.values(), key=lambda item: (not item["requested"], -item["priority"], item["created"]))
            for task in ordered:
                kind = self.eligible(task, tasks, edges, rules)
                if kind is None:
                    continue
                prompt = None
                if kind == "plan":
                    reason = ""
                    if len(task["source"]) > PLAN_SOURCE_LIMIT:
                        reason = PLAN_TOO_LONG
                    elif any(tasks[key]["parent"] == task["id"] for key in edges[task["id"]]):
                        reason = "This task already has subtasks. Edit the existing plan in Tasks."
                else:
                    reason = execution_problem(task, rules)
                if reason:
                    task.update(state="draft" if kind == "plan" else "needs_you", reason=reason, requested=False)
                    self.store.add_note(task, "Harness", reason)
                    self.store.put(db, task)
                    changed = True
                    continue
                if kind == "plan":
                    prompt = self.store.planning_prompt(db)
                evidence = "\n\n".join(result["summary"][:1400] for key in task["dependencies"]
                                       for result in tasks[key]["results"][-1:])[:2400]
                task.update(state="running", reason="Preparing the task.", requested=False,
                            attempt={"id": uuid4().hex, "kind": kind, "revision": task["revision"],
                                     "session": kind == "patch"})
                if kind == "patch":
                    task.setdefault("sessions", []).append(task["attempt"]["id"])
                note = f"Preparing {kind} attempt `{task['attempt']['id']}`."
                if prompt:
                    task["attempt"]["prompt"] = {"name": prompt.name, "revision": prompt.revision}
                    note += f" Using {prompt.name} at revision `{prompt.revision[:12]}`."
                self.store.add_note(task, "Harness", note)
                self.store.put(db, task)
                candidate_rules = {**rules, "planningPrompt": prompt} if prompt else rules
                candidate, changed = (task, candidate_rules, evidence), True
                break
        if changed:
            self.refresh_documents()
        return candidate

    @staticmethod
    def eligible(task, tasks, edges, rules):
        if task["state"] == "untriaged" and rules["model"]:
            return "plan"
        if task["state"] != "ready" or any(tasks[key]["state"] != "done" for key in edges[task["id"]]):
            return None
        # A parent with subtasks tracks their outcomes and stays available for acceptance.
        if any(other["parent"] == task["id"] for other in tasks.values()):
            return None
        automatic = task["automatic"] and task["project"] == rules["project"]
        if task["kind"] == "report" and (task["requested"] or automatic and rules["autoReports"]):
            return "report"
        if task["kind"] in ("fix", "feature") and (task["requested"] or
                task["kind"] == "fix" and automatic and rules["autoFixes"]):
            return "patch"
        return None

    def execute(self, task, rules, evidence, *, stop=None):
        key, attempt = task["id"], task["attempt"]["id"]
        stop = stop if stop is not None else Event()
        feedback = AttemptFeedback()

        def progress(message, *, stop_unconfirmed=False):
            nonlocal feedback
            feedback = AttemptFeedback(message, stop_unconfirmed)
            try:
                self.store.stage(key, attempt, message)
            except (OSError, StateError):
                # A failed progress write must not interrupt cancellation or the worker.
                pass

        try:
            if self.stopping.is_set() or self.cancelled(task):
                return AttemptFeedback("The task stopped before submission.")
            prepared = self.workers.prepare(task, rules, progress, evidence, stop)
            if prepared is None:
                return AttemptFeedback("The task stopped before submission.")
            work, worker, gpu = prepared
            self.active_work = work
            retry = 0
            while not stop.is_set() and not self.stopping.is_set() and not self.cancelled(task):
                if self.harness.queue.status(attempt) != "queued":
                    break
                waiting = ""

                def blocked(message):
                    nonlocal waiting
                    waiting = message
                    progress(message.capitalize() + ".")

                if self.harness.run_next(worker, job_id=attempt, waiting=blocked,
                                         accelerator_available=available_nvidia_vram() if gpu else None):
                    break
                retry += 1
                if retry >= 60 and waiting:
                    self.harness.cancel_work(work)
                    return AttemptFeedback(f"Waiting for capacity timed out. {waiting.capitalize()}. Mark ready to try again.")
                self.stopping.wait(1)
            if self.harness.queue.status(attempt) == "queued":
                self.harness.cancel_work(work)
            return feedback
        except VoiceError as exc:
            return AttemptFeedback(str(exc), feedback.stop_unconfirmed)
        except (OSError, ValueError, StateError, SubprocessError):
            return AttemptFeedback("The worker could not prepare or save its result. Check the task inputs and configuration.",
                                   feedback.stop_unconfirmed)
        except Exception:
            return AttemptFeedback("The task worker stopped unexpectedly. Inspect the saved attempt before trying again.",
                                   feedback.stop_unconfirmed)

    def recover(self):
        with self.store.connect() as db:
            tasks = self.store.tasks(db)
        for task in tasks.values():
            if task["state"] in UNFINISHED:
                self.finish(task, AttemptFeedback("The host stopped during this task. Inspect the saved attempt before choosing Run."),
                            recovering=True)

    def finish(self, started, feedback, *, recovering=False):
        key, attempt = started["id"], started["attempt"]
        job = attempt["id"]
        status = self.harness.queue.status(job)
        if status == "queued":
            self.harness.queue.cancel(job)
        ref = self.harness.queue.result(job)
        with self.store.connect(write=True) as db:
            row = db.execute("SELECT body FROM task WHERE id=?", (key,)).fetchone()
            if row is None:
                return
            task = json.loads(row[0])
            if task["state"] not in UNFINISHED or task["attempt"] != attempt:
                return
            if task["state"] == "cancelling":
                self.finish_cancellation(db, task, attempt, feedback, status, ref, recovering)
            elif (status == "cancelled" and attempt["kind"] == "plan" and not recovering
                  and not self.stopping.is_set() and not feedback.message.startswith("Waiting for capacity timed out")):
                task.update(state="untriaged", reason="Planning yielded to interactive work and will resume when admitted.")
            elif ref:
                self.apply_result(db, task, attempt, ref)
            else:
                reason = feedback.message or "The task ended without a saved result. Check its inputs and try again."
                if status in ("interrupted", "queued") or recovering or self.stopping.is_set():
                    reason = "The attempt was interrupted. " + reason
                if attempt["session"]:
                    reason += f" Codex session {job} may contain partial work."
                task.update(state="needs_you", reason=reason)
                self.store.add_note(task, "Harness", reason)
            self.store.put(db, task)
        if not self.stopping.is_set():
            self.refresh_documents()

    def finish_cancellation(self, db, task, attempt, feedback, status, ref, recovering):
        if feedback.stop_unconfirmed or (recovering and attempt["session"] and status != "completed" and not ref):
            reason = feedback.message if feedback.stop_unconfirmed else (
                "The host stopped before confirming cancellation. Check the retained Codex session.")
            task.update(state="needs_you", reason=reason)
        else:
            reason = "The attempt stopped."
            if ref and attempt["kind"] != "plan":
                if not self.apply_result(db, task, attempt, ref):
                    return
                reason += " A result arrived during cancellation. Review it below."
            elif attempt["session"]:
                reason += " Inspect the retained Codex session before retrying."
            task.update(state="paused", reason=reason)
        self.store.add_note(task, "Harness", task["reason"])

    def apply_result(self, db, task, attempt, ref):
        try:
            output = self.harness.catalog.read_result(ref, attempt["id"])
            if attempt["kind"] == "plan":
                apply_plan(self.store, db, task, output)
                return True
            result = json.loads(output)
            if not isinstance(result, dict):
                raise ValueError
            if attempt["kind"] == "report":
                result = {"summary": result["report"], "revision": result["revision"]}
            if not isinstance(result.get("summary"), str) or not result["summary"].strip():
                raise ValueError
            self.store.add_note(task, "Office Pi" if attempt["kind"] == "report" else "Codex",
                                "Saved a report for review." if attempt["kind"] == "report" else result["summary"].split("\n\nWorktree:")[0])
            task["results"].append({**result, "job": attempt["id"], "artifact": asdict(ref)})
            task.update(state="needs_review", reason="Review the report or worktree and accept the result.")
            return True
        except (ValueError, KeyError, TypeError, VoiceError) as exc:
            reason = str(exc) if isinstance(exc, VoiceError) else "The worker result was incomplete or invalid. Review the brief and retry."
            task.update(state="needs_you", reason=reason)
            self.store.add_note(task, "Harness", reason)
            return False
