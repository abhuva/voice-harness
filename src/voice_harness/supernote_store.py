"""Private local storage for imported notebooks and their rendered pages."""

from contextlib import closing, contextmanager
import json
import os
import sqlite3
from threading import Lock
from time import time

from .private_storage import protect_directory


_SCHEMA = """
CREATE TABLE IF NOT EXISTS monitor (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS notebooks (
    id TEXT PRIMARY KEY, device TEXT NOT NULL, path TEXT NOT NULL, name TEXT NOT NULL,
    revision TEXT NOT NULL, imported REAL NOT NULL, pages INTEGER NOT NULL, original BLOB NOT NULL
);
CREATE TABLE IF NOT EXISTS previews (
    notebook TEXT NOT NULL REFERENCES notebooks(id) ON DELETE CASCADE,
    page INTEGER NOT NULL, image BLOB NOT NULL, text TEXT NOT NULL,
    PRIMARY KEY (notebook, page)
);
PRAGMA user_version = 1;
"""


class SupernoteStore:
    def __init__(self, path):
        self.path = path
        self._setup_lock = Lock()
        self._protected = False

    def _prepare(self):
        with self._setup_lock:
            if not self._protected:
                children = [self.path, self.path.with_suffix(".lock")]
                children.extend(self.path.with_name(self.path.name + suffix) for suffix in ("-journal", "-wal", "-shm"))
                protect_directory(self.path.parent, children)
                self._protected = True

    def claim(self):
        """Return a file handle that holds the per-inbox operation lease, or None."""
        self._prepare()
        handle = self.path.with_suffix(".lock").open("a+b")
        try:
            handle.seek(0)
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            handle.close()
            return None
        return handle

    @contextmanager
    def database(self):
        self._prepare()
        with closing(sqlite3.connect(self.path, timeout=1)) as db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys = ON")
            if db.execute("PRAGMA user_version").fetchone()[0] == 0:
                db.executescript(_SCHEMA)
            with db:
                yield db

    def state(self):
        if not self.path.is_file():
            return {}, []
        with self.database() as db:
            db.execute("BEGIN")
            settings = {row["key"]: json.loads(row["value"]) for row in db.execute("SELECT * FROM monitor")}
            notes = [dict(row) for row in db.execute(
                "SELECT id, name, revision, imported, pages FROM notebooks ORDER BY imported DESC, name")]
        return settings, notes

    def remember(self, **values):
        with self.database() as db:
            self._remember(db, **values)

    @staticmethod
    def _remember(db, **values):
        db.executemany("INSERT OR REPLACE INTO monitor VALUES (?, ?)",
                       ((key, json.dumps(value)) for key, value in values.items()))

    def save(self, note_id, address, entry, revision, original, first, *, job):
        with self.database() as db:
            db.execute("DELETE FROM notebooks WHERE id = ?", (note_id,))
            db.execute("INSERT INTO notebooks VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                       (note_id, address, "/" + "/".join(entry.path), entry.name, revision, time(), first.count, original))
            db.execute("INSERT INTO previews VALUES (?, 0, ?, ?)", (note_id, first.image, first.text))
            self._remember(db, job=job)

    def original(self, note_id, revision):
        with self.database() as db:
            row = db.execute("SELECT original FROM notebooks WHERE id = ? AND revision = ?", (note_id, revision)).fetchone()
            return row["original"] if row else None

    def save_page(self, note_id, index, page, *, job):
        with self.database() as db:
            db.execute("INSERT INTO previews VALUES (?, ?, ?, ?)", (note_id, index, page.image, page.text))
            self._remember(db, job=job)

    def has_page(self, note_id, revision, index):
        with self.database() as db:
            return db.execute(
                "SELECT 1 FROM previews JOIN notebooks ON notebooks.id = previews.notebook "
                "WHERE notebook = ? AND revision = ? AND page = ?", (note_id, revision, index)).fetchone() is not None

    def page(self, note_id, revision, index):
        if not self.path.is_file():
            return None
        with self.database() as db:
            row = db.execute(
                "SELECT image, text FROM previews JOIN notebooks ON notebooks.id = previews.notebook "
                "WHERE notebook = ? AND revision = ? AND page = ?", (note_id, revision, index)).fetchone()
            return (row["image"], row["text"]) if row else None
