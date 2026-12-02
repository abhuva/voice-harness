"""Device-local directory snapshots for the workspace explorer."""

from contextlib import closing, contextmanager
import sqlite3
from time import time


PAGE_SIZE = 100


class ExplorerCache:
    def __init__(self, path):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(path)) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS directories (
                    root TEXT, path TEXT, checked REAL, folders INTEGER, files INTEGER,
                    PRIMARY KEY (root, path)
                ) WITHOUT ROWID;
                CREATE TABLE IF NOT EXISTS entries (
                    root TEXT, path TEXT, kind INTEGER, sort TEXT, name TEXT,
                    PRIMARY KEY (root, path, kind, sort, name)
                ) WITHOUT ROWID;
                CREATE TABLE IF NOT EXISTS probes (
                    root TEXT, path TEXT, checked REAL, children INTEGER, files INTEGER,
                    PRIMARY KEY (root, path)
                ) WITHOUT ROWID;
            """)
            if not self._probes_have_counts(db):
                with db:
                    db.execute("BEGIN IMMEDIATE")
                    if not self._probes_have_counts(db):
                        db.execute("ALTER TABLE probes ADD COLUMN files INTEGER")

    @staticmethod
    def _probes_have_counts(db):
        return any(column[1] == "files" for column in db.execute("PRAGMA table_info(probes)"))

    @contextmanager
    def read(self, root):
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("BEGIN")
            yield DirectoryReader(db, str(root))

    def save_listing(self, root, path, folders, files, cancelled):
        root = str(root)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("DELETE FROM entries WHERE root = ? AND path = ?", (root, path))
            for kind, names in enumerate((folders, files)):
                for start in range(0, len(names), 2048):
                    if cancelled():
                        db.rollback()
                        return
                    db.executemany("INSERT INTO entries VALUES (?, ?, ?, ?, ?)", (
                        (root, path, kind, name.casefold(), name)
                        for name in names[start:start + 2048]
                    ))
            db.execute("REPLACE INTO directories VALUES (?, ?, ?, ?, ?)",
                       (root, path, time(), len(folders), len(files)))
            db.execute("DELETE FROM probes WHERE root = ? AND path = ?", (root, path))
            if cancelled():
                db.rollback()

    def save_probe(self, root, path, children, files, started):
        with closing(sqlite3.connect(self.path)) as db, db:
            # A full listing that finished during this probe already gives a newer answer.
            db.execute("""
                REPLACE INTO probes (root, path, checked, children, files)
                SELECT ?, ?, ?, ?, ?
                WHERE NOT EXISTS (
                    SELECT 1 FROM directories WHERE root = ? AND path = ? AND checked >= ?
                )
            """, (str(root), path, time(), children, files, str(root), path, started))


class DirectoryReader:
    def __init__(self, db, root):
        self.db = db
        self.root = root

    def listing(self, path):
        return self.db.execute(
            "SELECT checked, folders, files FROM directories WHERE root = ? AND path = ?",
            (self.root, path)).fetchone()

    def probe(self, path):
        return self.db.execute(
            "SELECT checked, children, files FROM probes WHERE root = ? AND path = ?",
            (self.root, path)).fetchone()

    def page(self, path, kind, count, requested):
        pages = max(1, (count + PAGE_SIZE - 1) // PAGE_SIZE)
        index = min(requested, pages - 1)
        start = index * PAGE_SIZE
        rows = self.db.execute("""
            SELECT name FROM entries WHERE root = ? AND path = ? AND kind = ?
            ORDER BY sort, name LIMIT ? OFFSET ?
        """, (self.root, path, kind, PAGE_SIZE, start))
        return [name for name, in rows], {
            "index": index, "pages": pages, "first": min(start + 1, count),
            "last": min(start + PAGE_SIZE, count), "count": count,
        }
