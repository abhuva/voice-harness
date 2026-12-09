"""Device-local index shared by the headless writer and read-only clients."""

from contextlib import closing, contextmanager
import os
from pathlib import Path
import sqlite3
from time import time
from uuid import uuid4

from .contracts import VoiceError
from .local_files import MARKDOWN_TYPES, local_file, path_parts


EXCLUDED_FOLDERS = frozenset({".git", ".obsidian", ".trash"})
HEARTBEAT_SECONDS = 15
NOTE_ROWS = "ext IN (" + ", ".join(f"'{ext}'" for ext in sorted(MARKDOWN_TYPES)) + ")"
SCHEMA = """
CREATE TABLE IF NOT EXISTS runtime (id INTEGER PRIMARY KEY CHECK(id=1), heartbeat REAL NOT NULL);
CREATE TABLE IF NOT EXISTS roots (
    id TEXT PRIMARY KEY, directory TEXT NOT NULL, canonical TEXT UNIQUE NOT NULL,
    stage TEXT NOT NULL DEFAULT 'Waiting for harness', checked REAL, examined INTEGER NOT NULL DEFAULT 0,
    unavailable INTEGER NOT NULL DEFAULT 0, revision INTEGER NOT NULL DEFAULT 0, job TEXT,
    reconcile_unavailable INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS entries (
    root TEXT NOT NULL REFERENCES roots(id) ON DELETE CASCADE,
    path TEXT NOT NULL, folder TEXT NOT NULL, name TEXT NOT NULL, ext TEXT NOT NULL,
    size INTEGER NOT NULL, mtime INTEGER NOT NULL, ctime INTEGER NOT NULL,
    stamp TEXT NOT NULL, properties TEXT NOT NULL, error TEXT, generation INTEGER NOT NULL, digest TEXT NOT NULL,
    tags TEXT, link_path TEXT, link_name TEXT, link_digest TEXT, outgoing TEXT,
    PRIMARY KEY (root, path)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS entries_kind ON entries(root, ext, folder, path);
CREATE INDEX IF NOT EXISTS entries_generation ON entries(root, generation, path);
CREATE TABLE IF NOT EXISTS note_links (
    root TEXT NOT NULL, source TEXT NOT NULL, target TEXT NOT NULL, fallback TEXT NOT NULL,
    PRIMARY KEY (root, source, target, fallback),
    FOREIGN KEY (root, source) REFERENCES entries(root, path) ON DELETE CASCADE
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS note_links_target ON note_links(root, target, source);
CREATE INDEX IF NOT EXISTS note_links_fallback ON note_links(root, fallback, source) WHERE fallback<>'';
"""


class BasesStore:
    def __init__(self, local):
        self.local = Path(local).resolve()
        self.path = self.local / "bases" / "index.sqlite3"

    def prepare(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path, timeout=1)) as db:
            db.execute("PRAGMA journal_mode=WAL")
            with db:
                db.executescript("BEGIN IMMEDIATE;\n" + SCHEMA)
                entry_columns = {row[1] for row in db.execute("PRAGMA table_info(entries)")}
                if "digest" not in entry_columns:
                    db.execute("ALTER TABLE entries ADD COLUMN digest TEXT NOT NULL DEFAULT ''")
                if "tags" not in entry_columns:
                    db.execute("ALTER TABLE entries ADD COLUMN tags TEXT")
                for name in ("link_path", "link_name", "link_digest", "outgoing"):
                    if name not in entry_columns:
                        db.execute(f"ALTER TABLE entries ADD COLUMN {name} TEXT")
                db.execute("CREATE INDEX IF NOT EXISTS entries_link_path ON entries(root, link_path)")
                db.execute("CREATE INDEX IF NOT EXISTS entries_link_name ON entries(root, link_name)")
                if "reconcile_unavailable" not in {row[1] for row in db.execute("PRAGMA table_info(roots)")}:
                    db.execute("ALTER TABLE roots ADD COLUMN reconcile_unavailable INTEGER NOT NULL DEFAULT 0")

    @contextmanager
    def connect(self, *, write=False):
        uri = self.path.as_uri() + ("?mode=rwc" if write else "?mode=ro")
        with closing(sqlite3.connect(uri, uri=True, timeout=1)) as db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys=ON")
            with db:
                # Resolve writes and root removals in a single transaction.
                db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                yield db

    def add(self, directory):
        if not isinstance(directory, str) or not 1 <= len(directory) <= 4096:
            raise VoiceError("Choose an absolute local folder for Bases.")
        try:
            selected = Path(directory)
            if not selected.is_absolute() or directory.startswith(("\\\\", "//")):
                raise ValueError
            root = selected.resolve(strict=True)
            if not root.is_dir() or root.is_relative_to(self.local):
                raise ValueError
        except (OSError, ValueError, RuntimeError):
            raise VoiceError("Choose an available local folder outside harness runtime state.") from None
        self.prepare()
        with self.connect(write=True) as db:
            key = os.path.normcase(str(root))
            found = db.execute("SELECT id FROM roots WHERE canonical=?", (key,)).fetchone()
            if found:
                return found["id"]
            ident = uuid4().hex
            db.execute("INSERT INTO roots(id, directory, canonical) VALUES (?, ?, ?)", (ident, str(root), key))
            return ident

    def remove(self, root):
        if not self.path.is_file():
            return
        with self.connect(write=True) as db:
            db.execute("DELETE FROM roots WHERE id=?", (root,))

    def roots(self):
        with self.connect() as db:
            return {row["id"]: Path(row["directory"]) for row in db.execute("SELECT id, directory FROM roots")}

    def scoped_entry(self, root, relative, suffixes):
        if not isinstance(root, str) or not isinstance(relative, str) or not self.path.is_file():
            raise VoiceError("Choose a file inside an approved Bases folder.")
        parts = path_parts(relative.split("/"))
        with self.connect() as db:
            row = db.execute("SELECT directory FROM roots WHERE id=?", (root,)).fetchone()
        if row is None:
            raise VoiceError("This Bases folder is no longer approved.")
        directory = Path(row["directory"])
        if self.excluded(directory.joinpath(*parts)) or any(part.lower() in EXCLUDED_FOLDERS for part in parts[:-1]):
            raise VoiceError("Choose a file inside an approved Bases folder.")
        if Path(parts[-1]).suffix.lower() not in suffixes:
            raise VoiceError("Choose a supported file for Bases.")
        return directory, parts

    def entry_path(self, root, relative, suffixes):
        directory, parts = self.scoped_entry(root, relative, suffixes)
        return directory, parts, local_file(directory, parts)

    def excluded(self, path):
        return path.is_relative_to(self.local)

    def activity(self, heartbeat):
        with self.connect(write=True) as db:
            db.execute("INSERT INTO runtime VALUES (1, ?) ON CONFLICT(id) DO UPDATE SET heartbeat=excluded.heartbeat",
                       (heartbeat,))

    def stage(self, root, stage, examined, unavailable=0, job=None, *, reconciled=False):
        with self.connect(write=True) as db:
            self.save_stage(db, root, stage, examined, unavailable, job, reconciled=reconciled)

    @staticmethod
    def save_stage(db, root, stage, examined, unavailable, job, *, reconciled=False, changed=False):
        db.execute("""UPDATE roots SET
                   stage=CASE WHEN :stage='Up to date' AND coalesce(:health, reconcile_unavailable)>0
                              THEN 'Folders or files unavailable' ELSE :stage END,
                   examined=:examined, unavailable=max(:unavailable, coalesce(:health, reconcile_unavailable)),
                   reconcile_unavailable=coalesce(:health, reconcile_unavailable),
                   job=:job, checked=coalesce(:checked, checked), revision=revision+:changed WHERE id=:root""",
                   dict(stage=stage, examined=examined, unavailable=unavailable, job=job, root=root,
                        health=unavailable if reconciled else None, changed=int(changed),
                        checked=time() if reconciled and not unavailable else None))

    def status(self, root=None):
        if not self.path.is_file():
            return {"online": False, "roots": [], "bases": [], "issues": [], "indexed": 0}
        with self.connect() as db:
            heartbeat = db.execute("SELECT heartbeat FROM runtime WHERE id=1").fetchone()
            online = bool(heartbeat and 0 <= time() - heartbeat[0] < HEARTBEAT_SECONDS)
            roots = [dict(row) for row in db.execute("""SELECT id, directory, stage, checked, examined,
                                                       unavailable, revision FROM roots ORDER BY directory""")]
            if not any(row["id"] == root for row in roots):
                return {"online": online, "roots": roots, "bases": [], "issues": [], "indexed": 0}
            bases = [row[0] for row in db.execute("SELECT path FROM entries WHERE root=? AND ext='.base' ORDER BY path",
                                                  (root,))]
            indexed, issues = db.execute(f"""SELECT count(*), count(error) FROM entries
                                            WHERE root=? AND {NOTE_ROWS}""", (root,)).fetchone()
            details = [dict(row) for row in db.execute("""SELECT path, error FROM entries WHERE root=?
                                                          AND ext<>'.base' AND error IS NOT NULL
                                                          ORDER BY path LIMIT 20""", (root,))]
            return {"online": online, "roots": roots, "bases": bases, "indexed": indexed,
                    "issueCount": issues, "issues": details}
