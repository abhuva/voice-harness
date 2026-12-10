"""Local personal tasks shared by Monitor and assistant adapters."""

from contextlib import closing, contextmanager
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
import json
import re
import sqlite3
from uuid import uuid4

from .contracts import VoiceError


IDENTIFIER = re.compile(r"[0-9a-f]{32}")
BUCKETS = ("Overdue", "Today", "Upcoming", "No date", "Done")
# Together these keep even a snapshot of maximally escaped details below 4 MiB.
OPEN_LIMIT = 250
DONE_VISIBLE = 50


def task_text(value, label, limit, *, required=False):
    if not isinstance(value, str) or len(value) > limit or any(
        char == "\0" or 0xD800 <= ord(char) <= 0xDFFF for char in value
    ) or required and not value.strip():
        raise VoiceError(f"Enter {label} of up to {limit} characters.")
    return value.strip()


def task_due(value):
    if value == "":
        return ""
    try:
        if isinstance(value, str) and len(value) == 10:
            return date.fromisoformat(value).isoformat()
        if isinstance(value, str) and "T" in value and len(value) <= 35:
            instant = datetime.fromisoformat(value)
            if instant.utcoffset() is not None:
                # The deadline must also be representable in the display time zone.
                instant.astimezone()
                return instant.astimezone(timezone.utc).isoformat(timespec="seconds")
    except (ValueError, OverflowError):
        pass
    raise VoiceError("Use a date or a time with a UTC offset.")


def bucket(task, now):
    if task["done"]:
        return "Done"
    due = task["due"]
    if not due:
        return "No date"
    if len(due) == 10:
        day = date.fromisoformat(due)
        overdue = day < now.date()
    else:
        instant = datetime.fromisoformat(due)
        day = instant.astimezone().date()
        overdue = instant < now
    return "Overdue" if overdue else "Today" if day == now.date() else "Upcoming"


class HannahTasks:
    def __init__(self, state):
        self.database = state / "hannah-tasks.sqlite3"

    @contextmanager
    def connect(self, *, write=False):
        self.database.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.database, timeout=3)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("""
                CREATE TABLE IF NOT EXISTS task (
                    id TEXT PRIMARY KEY, title TEXT NOT NULL, details TEXT NOT NULL, due TEXT NOT NULL,
                    done INTEGER NOT NULL, source TEXT NOT NULL, revision INTEGER NOT NULL,
                    request_id TEXT NOT NULL, fingerprint TEXT NOT NULL, UNIQUE (source, request_id)
                )
            """)
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield db

    @staticmethod
    def record(row):
        fields = ("id", "title", "details", "due", "done", "source", "revision")
        task = {field: row[field] for field in fields}
        task["done"] = bool(task["done"])
        return task

    def snapshot(self):
        groups = {name: [] for name in BUCKETS}
        now = datetime.now().astimezone()
        with self.connect() as db:
            for row in db.execute("SELECT * FROM task WHERE done = 0 ORDER BY due, rowid DESC"):
                task = self.record(row)
                groups[bucket(task, now)].append(task)
            groups["Done"] = [self.record(row) for row in db.execute(
                "SELECT * FROM task WHERE done = 1 ORDER BY rowid DESC LIMIT ?", (DONE_VISIBLE,))]
        return {"groups": groups}

    def find_open(self, query):
        query = task_text(query, "a search term", 160).casefold()
        with self.connect() as db:
            rows = db.execute("SELECT * FROM task WHERE done = 0 ORDER BY due = '', due, rowid DESC")
            matches = []
            for row in rows:
                if query in row["title"].casefold():
                    matches.append({field: row[field] for field in ("id", "title", "due")})
                    if len(matches) == 11:
                        break
        return {"tasks": matches[:10], "more": len(matches) > 10}

    def change(self, data, *, source):
        if not isinstance(data, dict):
            raise VoiceError("Send a task request.")
        action = data.get("action")
        if action == "add":
            return self.add(data, source)
        if action == "find" and source == "Hannah":
            return self.find_open(data.get("query", ""))
        if action != "update":
            raise VoiceError("Choose a task action.")
        ident = data.get("id")
        if not isinstance(ident, str) or not IDENTIFIER.fullmatch(ident):
            raise VoiceError("Choose an existing task.")
        with self.connect(write=True) as db:
            row = db.execute("SELECT * FROM task WHERE id = ?", (ident,)).fetchone()
            if row is None:
                raise VoiceError("Task unavailable.")
            if "revision" in data and data["revision"] != row["revision"]:
                raise VoiceError("This task changed. Refresh and reopen it before saving.")
            task = self.record(row)
            title = task_text(data.get("title", task["title"]), "a title", 160, required=True)
            details = task_text(data.get("details", task["details"]), "details", 2000)
            due = self.due_from(data, default=task["due"])
            done = data.get("done", task["done"])
            if type(done) is not bool:
                raise VoiceError("Choose whether the task is done.")
            if task["done"] and not done:
                self.require_open_slot(db)
            db.execute("UPDATE task SET title = ?, details = ?, due = ?, done = ?, revision = revision + 1 WHERE id = ?",
                       (title, details, due, done, ident))
            task.update(title=title, details=details, due=due, done=done, revision=task["revision"] + 1)
            return {"task": task}

    @staticmethod
    def due_from(data, *, default=""):
        if "inMinutes" not in data:
            return task_due(data.get("due", default))
        minutes = data["inMinutes"]
        if "due" in data or type(minutes) is not int or not 1 <= minutes <= 525600:
            raise VoiceError("Supply either a date or a delay of 1 to 525600 minutes.")
        return (datetime.now(timezone.utc) + timedelta(minutes=minutes)).isoformat(timespec="seconds")

    def add(self, data, source):
        request = data.get("requestId")
        if not isinstance(request, str) or not IDENTIFIER.fullmatch(request):
            raise VoiceError("A task request ID is required.")
        title = task_text(data.get("title"), "a title", 160, required=True)
        details = task_text(data.get("details", ""), "details", 2000)
        due = self.due_from(data)
        original_due = data.get("inMinutes", due)
        fingerprint = sha256(json.dumps([title, details, original_due]).encode()).hexdigest()
        with self.connect(write=True) as db:
            row = db.execute("SELECT * FROM task WHERE source = ? AND request_id = ?", (source, request)).fetchone()
            if row is not None:
                if row["fingerprint"] != fingerprint:
                    raise VoiceError("That request ID was already used for a different task.")
                return {"task": self.record(row)}
            self.require_open_slot(db)
            ident = uuid4().hex
            db.execute("INSERT INTO task VALUES (?, ?, ?, ?, 0, ?, 1, ?, ?)",
                       (ident, title, details, due, source, request, fingerprint))
            return {"task": self.record(db.execute("SELECT * FROM task WHERE id = ?", (ident,)).fetchone())}

    @staticmethod
    def require_open_slot(db):
        if db.execute("SELECT count(*) FROM task WHERE done = 0").fetchone()[0] >= OPEN_LIMIT:
            raise VoiceError(f"Complete an open task before adding or reopening another. The limit is {OPEN_LIMIT}.")
