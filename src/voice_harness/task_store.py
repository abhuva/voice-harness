"""Local task records, inbox intake, and operator commands."""

from collections import Counter
from contextlib import closing, contextmanager
from dataclasses import asdict
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import re
import sqlite3
from stat import S_IMODE, S_IWRITE
from uuid import uuid4

from .contracts import VoiceError
from .local_file_updates import document_lock
from .local_files import DocumentVersion, local_file
from .node_protocol import Offer
from .review_contract import valid_path
from .task_prompts import DEFAULT_PROMPT, PlanningPrompt, prompt_path, read_prompt, seed_prompt


KINDS = ("idea", "task", "report", "fix", "feature")
PLAN_SOURCE_LIMIT = 16000
PLAN_TOO_LONG = "Split the long inbox note into smaller tasks."
ID = re.compile(r"[0-9a-f]{32}")
LIST = re.compile(r"^(?:[-*+]\s+|\d+[.)]\s+)")
DEFAULT_RULES = {"model": "", "project": "", "repository": "", "reportPaths": [],
                 "officeConfig": "", "autoReports": False, "autoFixes": False}


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def clean(value, limit, label, *, required=False):
    if (not isinstance(value, str) or len(value) > limit or any(
            char in "\x00\r" or 0xD800 <= ord(char) <= 0xDFFF for char in value)
            or required and not value.strip()):
        raise VoiceError(f"Enter {label} of up to {limit:,} characters.")
    return value.strip()


def ident(value):
    if not isinstance(value, str) or not ID.fullmatch(value):
        raise VoiceError("Choose an existing task.")
    return value


def notes_in(text):
    """Keep paragraphs together, including indented list continuations and fenced code."""
    lines, fenced = [], None
    blank_lines = 0
    for line in text.splitlines():
        marker = re.match(r"^\s*(`{3,}|~{3,})", line)
        if fenced:
            lines.append(line)
            if marker and marker[1][0] == fenced[0] and len(marker[1]) >= len(fenced):
                fenced = None
            continue
        if not line.strip():
            blank_lines += 1
            continue
        if lines:
            continuation = line[0].isspace() and LIST.match(lines[0])
            if LIST.match(line) or (blank_lines and not continuation):
                yield "\n".join(lines).strip()
                lines = []
            elif blank_lines:
                lines.extend([""] * blank_lines)
        blank_lines = 0
        if marker:
            fenced = marker[1]
        lines.append(line)
    if lines:
        yield "\n".join(lines).strip()


def title_for(note):
    return LIST.sub("", note.splitlines()[0]).lstrip("# ")[:160].strip() or "Inbox note"


def fields(data):
    result = {key: clean(data.get(key, ""), limit, label, required=key == "title")
              for key, limit, label in (("title", 160, "a title"), ("description", 16000, "a description"),
                                        ("acceptance", 4000, "acceptance criteria"), ("project", 100, "a project"))}
    kind, priority = data.get("kind", "task"), data.get("priority", 2)
    if kind not in KINDS or type(priority) is not int or priority not in (1, 2, 3):
        raise VoiceError("Choose a task type and priority.")
    result.update(kind=kind, priority=priority)
    return result


def new_task(data, *, parent=None, source="", state="draft", reason=""):
    return dict(fields(data), id=uuid4().hex, parent=parent, source=source, state=state, reason=reason,
                automatic=True, requested=False, dependencies=[], updates=[], results=[], attempt=None,
                created=now(), updated=now(), revision=1)


def task_graph(tasks):
    """Return a traversal that includes children as prerequisites for accepting their parent."""
    edges = {task["id"]: list(task["dependencies"]) for task in tasks.values()}
    for key, task in tasks.items():
        if (parent := task["parent"]) and key not in edges[parent]:
            edges[parent].append(key)
    pending = {key: len(deps) for key, deps in edges.items()}
    dependents = {key: [] for key in edges}
    for key, deps in edges.items():
        for dep in deps:
            dependents[dep].append(key)
    ready = [key for key, count in pending.items() if not count]
    visited = 0
    while ready:
        key = ready.pop()
        visited += 1
        for other in dependents[key]:
            pending[other] -= 1
            if not pending[other]:
                ready.append(other)
    if visited != len(tasks):
        raise VoiceError("That dependency would create a cycle with another task or subtask.")
    return edges, dependents


class TaskStore:
    def __init__(self, directory):
        self.directory = Path(directory)
        self.inbox = self.directory / "inbox.md"
        self.documents = self.directory / "documents"
        self.prompts = self.directory / "prompts"
        self.database = self.directory / "tasks.sqlite3"
        self.prepared = False

    def prepare(self):
        self.directory.mkdir(parents=True, exist_ok=True)
        if self.directory.resolve() != self.directory or self.database.is_symlink():
            raise VoiceError("Task state must stay in the local task directory.")
        self.ensure_inbox()
        if self.prepared and self.database.is_file():
            return
        with self.connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS task (id TEXT PRIMARY KEY, body TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS capture (digest TEXT NOT NULL, occurrence INTEGER NOT NULL,
                    task_id TEXT NOT NULL, PRIMARY KEY (digest, occurrence));
                CREATE TABLE IF NOT EXISTS setting (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            """)
        self.prepared = True

    def ensure_inbox(self, mode=0o600):
        if not self.inbox.exists():
            try:
                self.inbox.touch(mode=mode, exist_ok=False)
            except FileExistsError:
                pass

    @contextmanager
    def connect(self, *, write=False):
        with closing(sqlite3.connect(self.database, timeout=2)) as db, db:
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield db

    @staticmethod
    def tasks(db):
        return {key: json.loads(body) for key, body in db.execute("SELECT id, body FROM task ORDER BY rowid")}

    @staticmethod
    def rules(db):
        row = db.execute("SELECT value FROM setting WHERE key = 'rules'").fetchone()
        return {**DEFAULT_RULES, **(json.loads(row[0]) if row else {})}

    @staticmethod
    def put(db, task, *, initial=False):
        if not initial:
            task.update(updated=now(), revision=task["revision"] + 1)
        db.execute("INSERT INTO task VALUES (?, ?) ON CONFLICT(id) DO UPDATE SET body=excluded.body",
                   (task["id"], json.dumps(task, ensure_ascii=False)))

    @staticmethod
    def setting(db, key, value):
        db.execute("INSERT INTO setting VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                   (key, json.dumps(value, ensure_ascii=False)))

    @staticmethod
    def planning_prompt(db):
        row = db.execute("SELECT value FROM setting WHERE key = 'planning-prompt'").fetchone()
        return PlanningPrompt(**json.loads(row[0])) if row else read_prompt(DEFAULT_PROMPT)

    def prompt_choices(self):
        with self.connect(write=True) as db:
            seed_prompt(self.prompts)
            active = self.planning_prompt(db)
        names = sorted((path.name for path in self.prompts.iterdir()
                        if path.suffix.lower() == ".md" and not path.is_symlink() and path.is_file()),
                       key=str.casefold)
        return {"files": names, "active": active.name, "revision": active.revision}

    def activate_prompt(self, name, revision):
        prompt = read_prompt(prompt_path(self.prompts, name))
        if prompt.revision != revision:
            raise VoiceError("The prompt changed on disk. Reload the file before activating it.")
        with self.connect(write=True) as db:
            self.setting(db, "planning-prompt", asdict(prompt))
        return {"active": prompt.name, "revision": prompt.revision}

    def report_intake(self, message):
        with self.connect(write=True) as db:
            self.setting(db, "intake", message)

    def capture(self, text, *, drain=None):
        counts = Counter()
        added = 0
        with self.connect(write=True) as db:
            rules = self.rules(db)
            for note in notes_in(text):
                digest = sha256(note.encode()).hexdigest()
                counts[digest] += 1
                oversized = len(note) > PLAN_SOURCE_LIMIT
                task = new_task({"title": title_for(note), "project": rules["project"], "kind": "idea",
                                 "description": note[:16000]}, source=note,
                                state="untriaged" if rules["model"] and not oversized else "draft",
                                reason=PLAN_TOO_LONG if oversized else "")
                row = db.execute("INSERT OR IGNORE INTO capture VALUES (?, ?, ?)",
                                 (digest, counts[digest], task["id"]))
                if row.rowcount:
                    self.put(db, task, initial=True)
                    added += 1
            self.setting(db, "intake", "")
            if drain is not None:
                self.setting(db, "inbox-drain", drain)
        return added

    def inbox_archive(self, generation):
        directory = self.directory / "inbox-archive"
        directory.mkdir(mode=0o700, exist_ok=True)
        if directory.resolve() != directory:
            raise VoiceError("The inbox archive must be local to the task store.")
        return directory / f"{ident(generation)}.md"

    def retire_inbox_receipts(self):
        with self.connect(write=True) as db:
            db.execute("DELETE FROM capture")
            db.execute("DELETE FROM setting WHERE key = 'inbox-drain'")
            self.setting(db, "intake", "")

    def finish_inbox_drain(self, archived, revision, result):
        self.ensure_inbox(S_IMODE(archived.lstat().st_mode))
        try:
            version = DocumentVersion.read(local_file(archived.parent, (archived.name,)))
        except VoiceError as exc:
            result["warning"] = f"A newer inbox edit is preserved in inbox-archive/{archived.name}. {exc}"
        else:
            if version.revision != revision:
                result["added"] += self.capture(version.text)
        self.retire_inbox_receipts()

    def process_inbox(self, revision=None):
        entry = self.directory, (self.inbox.name,)
        with document_lock(self.inbox):
            result = {"added": 0}
            with self.connect() as db:
                pending = db.execute("SELECT value FROM setting WHERE key = 'inbox-drain'").fetchone()
            if pending is not None:
                drain = json.loads(pending[0])
                archived = self.inbox_archive(drain["id"])
                if archived.exists():
                    self.finish_inbox_drain(archived, drain["revision"], result)
                    if result.get("warning"):
                        return result
            path = local_file(*entry)
            current = DocumentVersion.read(path)
            if revision is not None and current.revision != revision:
                return result if result["added"] or result.get("warning") else None
            if not current.text:
                self.retire_inbox_receipts()
                return result

            generation = uuid4().hex
            archived = self.inbox_archive(generation)
            result["added"] += self.capture(current.text, drain={"id": generation, "revision": current.revision})
            try:
                if DocumentVersion.read(local_file(*entry)).revision != current.revision:
                    result["warning"] = "Notes were saved. The inbox changed during capture and still needs processing."
                    return result
                if not path.stat().st_mode & S_IWRITE:
                    raise OSError("Inbox is read-only")
                # Move the exact file at the path into the archive. A later writer can create a new inbox.
                path.rename(archived)
                self.finish_inbox_drain(archived, current.revision, result)
            except (OSError, sqlite3.Error, VoiceError):
                result["warning"] = "Notes were saved. Could not finish clearing inbox.md. Check the file and retry."
            return result

    def snapshot(self, *, summary=False):
        with self.connect() as db:
            tasks, rules = self.tasks(db), self.rules(db)
            intake = db.execute("SELECT value FROM setting WHERE key = 'intake'").fetchone()
        edges, dependents = task_graph(tasks)
        rows = []
        for task in tasks.values():
            children = [key for key in dict.fromkeys(edges[task["id"]]) if tasks[key]["parent"] == task["id"]]
            waiting = [key for key in edges[task["id"]] if tasks[key]["state"] != "done"]
            display = task["state"]
            if display == "ready":
                display = "blocked" if waiting else "needs_review" if children else display
            rows.append({**task, "display": display, "children": children, "waiting": list(dict.fromkeys(waiting)),
                         "blocks": [key for key in dependents[task["id"]] if task["id"] in tasks[key]["dependencies"]]})
            if summary:
                for field in ("description", "acceptance", "source", "updates", "results", "sessions"):
                    rows[-1].pop(field, None)
        return {"tasks": rows, "rules": rules, "intake": json.loads(intake[0]) if intake else ""}

    def detail(self, key):
        ident(key)
        with self.connect() as db:
            row = db.execute("SELECT body FROM task WHERE id=?", (key,)).fetchone()
        if row is None:
            raise VoiceError("This task no longer exists.")
        return json.loads(row[0])

    def change(self, data):
        if not isinstance(data, dict):
            raise ValueError
        action = data.get("action")
        with self.connect(write=True) as db:
            if action == "rules":
                rules = self.validate_rules(data.get("rules"))
                self.setting(db, "rules", rules)
                if rules["model"]:
                    for item in self.tasks(db).values():
                        if (item["state"] == "draft" and item["revision"] == 1
                                and 0 < len(item["source"]) <= PLAN_SOURCE_LIMIT):
                            item["state"] = "untriaged"
                            self.put(db, item)
                return {}
            if action == "add":
                automatic = data.get("automatic", True)
                if type(automatic) is not bool:
                    raise ValueError
                task = new_task(data)
                if "id" in data:
                    key = ident(data["id"])
                    if db.execute("SELECT 1 FROM task WHERE id=?", (key,)).fetchone():
                        return {"id": key}
                    task["id"] = key
                task["automatic"] = automatic
                self.put(db, task, initial=True)
                return {"id": task["id"]}
            tasks = self.tasks(db)
            task = tasks.get(ident(data.get("id")))
            if task is None:
                raise VoiceError("This task no longer exists.")
            if action == "stop":
                if not task["attempt"] or data.get("attempt") != task["attempt"]["id"]:
                    raise VoiceError("That task attempt is no longer active.")
            elif data.get("revision") != task["revision"]:
                raise VoiceError("This task changed. Refresh and retry your edit.")
            self.edit(db, tasks, task, action, data)
            return {"id": task["id"]}

    @staticmethod
    def validate_rules(data):
        if not isinstance(data, dict):
            raise ValueError
        rules = {key: clean(data.get(key, ""), length, label) for key, length, label in (
            ("project", 100, "a project name"),
            ("repository", 1024, "a repository path"), ("officeConfig", 1024, "an Office configuration path"))}
        model = data.get("model", "")
        if isinstance(model, dict):
            try:
                offer = Offer(**model)
            except (TypeError, ValueError):
                raise VoiceError("Choose an advertised planning model.") from None
            if offer.kind != "completion":
                raise VoiceError("Choose an advertised planning model.")
            rules["model"] = asdict(offer)
        else:
            rules["model"] = clean(model, 240, "a local model name")
        paths = data.get("reportPaths", [])
        if not isinstance(paths, list) or len(paths) > 32 or any(not valid_path(path) for path in paths):
            raise VoiceError("Enter up to 32 exact committed paths using forward slashes.")
        rules["reportPaths"] = list(dict.fromkeys(paths))
        for key in ("autoReports", "autoFixes"):
            value = data.get(key, False)
            if type(value) is not bool:
                raise ValueError
            rules[key] = value
        if any(value and not Path(value).is_absolute() for value in (rules["repository"], rules["officeConfig"])):
            raise VoiceError("Use absolute paths for the approved repository and Office configuration.")
        if (rules["autoReports"] or rules["autoFixes"]) and not (rules["project"] and rules["repository"]):
            raise VoiceError("Set the project and approved repository before enabling automatic work.")
        if rules["autoReports"] and not (rules["officeConfig"] and rules["reportPaths"]):
            raise VoiceError("Choose the Office review configuration and approved report files first.")
        return rules

    def edit(self, db, tasks, task, action, data):
        active = task["state"] in ("running", "cancelling")
        if action == "note":
            self.add_note(task, "Marc", clean(data.get("text"), 12000, "a progress note", required=True))
        elif action == "stop" and task["state"] == "running":
            task.update(state="cancelling", reason="Stopping the active attempt.")
        elif active:
            raise VoiceError("Stop the current attempt before changing the task.")
        elif action == "delete":
            self.delete(db, tasks, task)
            return
        elif action == "edit":
            task.update(fields(data))
            if type(data.get("automatic")) is not bool:
                raise ValueError
            task["automatic"] = data["automatic"]
        elif action == "dependency":
            dependency = ident(data.get("dependency"))
            if dependency not in tasks or type(data.get("add")) is not bool:
                raise VoiceError("Choose an existing prerequisite.")
            if task["state"] == "done" and data["add"] and tasks[dependency]["state"] != "done":
                raise VoiceError("Reopen this task before adding an unfinished prerequisite.")
            values = task["dependencies"]
            task["dependencies"] = list(dict.fromkeys([*values, dependency])) if data["add"] else [
                key for key in values if key != dependency]
            task_graph(tasks)
        elif action == "subtask":
            if task["state"] == "done":
                raise VoiceError("Reopen the parent before adding a subtask.")
            child = new_task({**data, "project": task["project"]}, parent=task["id"])
            self.put(db, child, initial=True)
        elif action in ("ready", "run", "pause", "accept", "triage"):
            self.transition(db, tasks, task, action)
        else:
            raise VoiceError("That action is unavailable for this task.")
        self.put(db, task)

    def delete(self, db, tasks, task):
        key, parent = task["id"], task["parent"]
        for item in tasks.values():
            if item["id"] == key:
                continue
            is_parent, is_child = item["id"] == parent, item["parent"] == key
            prerequisite = key in item["dependencies"]
            if not (is_parent or is_child or prerequisite):
                continue
            if is_child:
                item["parent"] = parent
            if prerequisite:
                item["dependencies"] = [dependency for dependency in item["dependencies"] if dependency != key]
            if item["state"] == "ready" and (is_parent or prerequisite and task["state"] != "done"):
                reason = f"Review the task after removing {task['title']} from its prerequisites or subtasks."
                item.update(state="needs_you", reason=reason, requested=False)
                self.add_note(item, "Harness", reason)
            self.put(db, item)
        if self.documents.resolve() != self.documents:
            raise VoiceError("The task document directory must be local to the task store.")
        try:
            (self.documents / f"{key}.md").unlink(missing_ok=True)
        except OSError:
            raise VoiceError("Could not remove the task's Markdown document. Check the file and retry.") from None
        db.execute("DELETE FROM task WHERE id=?", (key,))

    def transition(self, db, tasks, task, action):
        edges, _ = task_graph(tasks)
        waiting = [key for key in edges[task["id"]] if tasks[key]["state"] != "done"]
        if action == "accept" and waiting:
            raise VoiceError("Accept or remove the remaining prerequisites and subtasks first.")
        if action == "triage" and (not self.rules(db)["model"] or not task["source"] or task["state"] == "done"):
            raise VoiceError("Choose a planning model and an open inbox task first.")
        if action == "triage" and len(task["source"]) > PLAN_SOURCE_LIMIT:
            raise VoiceError(PLAN_TOO_LONG)
        if action == "triage" and any(other["parent"] == task["id"] for other in tasks.values()):
            raise VoiceError("This task already has subtasks. Edit the existing plan in Tasks.")
        if action == "run":
            if any(other["parent"] == task["id"] for other in tasks.values()):
                raise VoiceError("Run the individual subtasks, then accept the parent.")
            if waiting:
                raise VoiceError("This task is waiting for its prerequisites or subtasks.")
            if task["kind"] not in ("report", "fix", "feature"):
                raise VoiceError("Choose Report, Fix, or Feature before requesting a worker.")
            problem = execution_problem(task, self.rules(db))
            if problem:
                raise VoiceError(problem)
        if task["state"] == "done" and action != "ready":
            raise VoiceError("Reopen this task before taking further action.")
        state = {"ready": "ready", "run": "ready", "pause": "paused", "accept": "done", "triage": "untriaged"}[action]
        task.update(state=state, reason="", requested=action == "run")
        self.add_note(task, "Marc", {"ready": "Marked ready.", "run": "Requested a worker.",
                                    "pause": "Paused the task.", "accept": "Accepted the work.",
                                    "triage": "Requested model planning."}[action])

    @staticmethod
    def add_note(task, author, text):
        task["updates"].append({"at": now(), "author": author, "text": text})

    def stage(self, key, attempt, reason):
        with self.connect(write=True) as db:
            row = db.execute("SELECT body FROM task WHERE id=?", (key,)).fetchone()
            if row is None:
                return
            task = json.loads(row[0])
            if task["attempt"]["id"] == attempt and task["state"] == "running" and task["reason"] != reason:
                task["reason"] = reason
                self.put(db, task)


def execution_problem(task, rules):
    if not rules["project"] or not rules["repository"] or task["project"] != rules["project"]:
        return "Choose the approved project and repository in Task Settings, and match the task’s project."
    if task["kind"] == "report" and not (rules["reportPaths"] and rules["officeConfig"]):
        return "Set the Office review configuration and the approved committed files in Task Settings."
    if not task["description"].strip() or not task["acceptance"].strip():
        return "Add a description and acceptance criteria before running this task."
    return ""
