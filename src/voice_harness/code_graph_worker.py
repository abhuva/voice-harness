"""Own one on-demand background graph build for Monitor."""

import json
import logging
import os
import sqlite3
from threading import Event, Lock, Thread
from uuid import uuid4

from .code_graph import Cancelled, CodeGraph, json_text
from .contracts import VoiceError


ACTIVE = {"running", "cancelling", "finalizing"}


class CodeGraphWorker:
    def __init__(self, root):
        self.index = CodeGraph(root)
        self.lock = Lock()
        self.stop = Event()
        self.record = self.index.database.with_name("build.json")
        self.state = self.restore()
        self.closed = False

    def claim(self):
        self.record.parent.mkdir(parents=True, exist_ok=True)
        handle = self.record.with_suffix(".lock").open("a+b")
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

    def restore(self):
        try:
            if self.record.is_file() and (lease := self.claim()):
                with lease:
                    saved = json.loads(self.record.read_bytes())
                    if isinstance(saved, dict) and saved["status"] in ACTIVE:
                        if saved["status"] == "finalizing":
                            for snapshot in self.index.list():
                                if snapshot["commit"] == saved.get("commit"):
                                    return {**saved, **snapshot, "status": "completed", "parsed": saved.get("parsed", 0)}
                        return {**saved, "status": "interrupted"}
                    if isinstance(saved, dict):
                        return saved
        except (OSError, sqlite3.Error, ValueError, KeyError, TypeError):
            pass
        return {"status": "idle"}

    def remember(self):
        temp = self.record.with_name(f".build-{uuid4().hex}.tmp")
        try:
            temp.write_text(json_text(self.state), encoding="utf-8")
            temp.replace(self.record)
        finally:
            temp.unlink(missing_ok=True)

    def current(self):
        with self.lock:
            return {"build": dict(self.state), "snapshots": self.index.list()}

    def close(self):
        with self.lock:
            self.closed = True
            if self.state["status"] == "running":
                self.stop.set()

    def start(self, revision):
        if not isinstance(revision, str) or not revision.strip() or len(revision) > 200:
            raise VoiceError("Enter HEAD, a local Git ref, or a commit SHA.")
        with self.lock:
            if self.closed or self.state["status"] in ACTIVE:
                raise VoiceError("Wait for the current graph build to finish.")
            self.stop.clear()
            self.state = {"status": "running", "stage": "Starting index", "revision": revision}
            try:
                Thread(target=self.run, args=(revision,), daemon=True, name="code-graph").start()
            except RuntimeError:
                self.state = {"status": "failed", "error": "Could not start the graph worker."}
            return dict(self.state)

    def cancel(self):
        with self.lock:
            if self.state["status"] == "running":
                self.state.update(status="cancelling", stage="Waiting for the current index step")
                self.stop.set()
            return dict(self.state)

    def progress(self, **fields):
        with self.lock:
            if self.state["status"] == "running":
                self.state.update(fields)
                self.remember()

    def finalize(self, **fields):
        with self.lock:
            if self.stop.is_set():
                raise Cancelled
            self.state.update(fields, status="finalizing", stage="Saving code graph snapshot")
            self.remember()

    def run(self, revision):
        lease = None
        try:
            lease = self.claim()
            if lease is None:
                raise VoiceError("Another Monitor is indexing this checkout.")
            with self.lock:
                self.remember()
            result = self.index.build(revision, self.progress, self.stop.is_set, self.finalize)
            final = {"status": "completed", **result}
        except Cancelled:
            final = {"status": "cancelled"}
        except VoiceError as exc:
            final = {"status": "failed", "error": str(exc)}
        except (OSError, sqlite3.Error):
            final = {"status": "failed", "error": "Could not save the local code graph index."}
        except Exception:
            logging.getLogger(__name__).error("Unexpected code graph index failure.")
            final = {"status": "failed", "error": "The code graph worker stopped unexpectedly."}
        with self.lock:
            self.state.update(final)
            if lease:
                with lease:
                    try:
                        self.remember()
                    except OSError:
                        logging.getLogger(__name__).error("Could not save terminal code graph build status.")
