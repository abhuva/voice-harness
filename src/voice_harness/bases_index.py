"""Reconcile approved Markdown roots through small, cancellable harness jobs."""

from dataclasses import dataclass, field
from hashlib import sha256
from io import TextIOWrapper
import json
import os
from pathlib import Path, PurePosixPath
import sqlite3
from stat import S_ISDIR, S_ISREG
from threading import Event, Lock, Thread
from time import monotonic, time, time_ns

from .bases_links import REFERENCE_TYPES, link_keys, path_key, yaml_links
from .bases_store import EXCLUDED_FOLDERS
from .bases_tags import scan_markdown, tag_key
from .bases_watch import DirectoryWatch
from .bases_yaml import base_source, frontmatter_source, loader, mapping
from .contracts import VoiceError
from .harness import WorkerSpec
from .local_files import MARKDOWN_TYPES, is_link_or_junction
from .work_types import ResourceProfile, WorkRequest


CAPABILITY = "bases.index"
RESOURCE = ResourceProfile(resident_bytes=16 * 1024**2, extra_bytes=8 * 1024**2, cpu_threads=1,
                           basis="Bases estimate for bounded YAML, streamed metadata, and batched filesystem reads")
DOCUMENT_TYPES = REFERENCE_TYPES
BATCH_SIZE = 256
RECONCILE_SECONDS = 1800
RETRY_SECONDS = 30
SHUTDOWN_SECONDS = 2


@dataclass(frozen=True)
class UnavailableDirectory:
    path: Path


def available_root(root):
    stat = root.lstat()
    return S_ISDIR(stat.st_mode) and not is_link_or_junction(stat) and root.resolve(strict=True) == root


def walk(store, root):
    """Yield the paths of candidate files and checkpoints for other entries."""
    pending = [root]
    while pending:
        directory = pending.pop()
        try:
            if not available_root(directory):
                raise OSError
            with os.scandir(directory) as entries:
                for entry in entries:
                    path = Path(entry.path)
                    if entry.is_dir(follow_symlinks=False):
                        if (entry.name.lower() not in EXCLUDED_FOLDERS and not store.excluded(path)
                                and not is_link_or_junction(entry.stat(follow_symlinks=False))):
                            pending.append(path)
                    elif path.suffix.lower() in DOCUMENT_TYPES:
                        yield path
                        continue
                    yield None
        except OSError:
            yield UnavailableDirectory(directory)


def describe(root, path, old, *, force, interrupted):
    info = path.lstat()
    if is_link_or_junction(info) or not S_ISREG(info.st_mode):
        raise FileNotFoundError
    ctime = getattr(info, "st_birthtime_ns", info.st_ctime_ns)
    stamp = f"{info.st_ino}:{info.st_ctime_ns}"
    metadata = info.st_size, info.st_mtime_ns, ctime, stamp
    ext = path.suffix.lower()
    markdown = ext in MARKDOWN_TYPES
    same_metadata = old is not None and metadata == tuple(old[:4])
    if not force and os.name != "nt" and same_metadata and old["link_path"] and old["link_name"] and (
            not markdown or old["tags"] is not None and old["link_digest"] is not None
            and old["outgoing"] is not None):
        return None
    source, error = b"", None
    tags, links = set(), {}
    # Exact casing also discards the old path reported for a case-only Windows rename.
    if str(path.resolve(strict=True)) != str(path):
        raise FileNotFoundError
    try:
        if markdown or ext == ".base":
            with path.open("rb") as stream:
                source = frontmatter_source(stream) if markdown else base_source(stream)
                if markdown:
                    with TextIOWrapper(stream, encoding="utf-8-sig", errors="replace") as body:
                        tags, links = scan_markdown(body, interrupted)
    except VoiceError as exc:
        error = str(exc)
    current = path.lstat()
    if (info.st_ino, info.st_mtime_ns, info.st_size, info.st_ctime_ns) != (
            current.st_ino, current.st_mtime_ns, current.st_size, current.st_ctime_ns):
        raise OSError
    digest = sha256(source).hexdigest() if error is None else error
    same_source = old is not None and old["digest"] == digest
    if same_source:
        properties, error = old["properties"], old["error"]
    else:
        value = {}
        if source and error is None:
            try:
                value = mapping(source, "Frontmatter" if markdown else "Base definition")
            except VoiceError as exc:
                error = str(exc)
        properties = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    relative = path.relative_to(root)
    relative_path = relative.as_posix()
    indexed_tags = link_digest = references = outgoing = None
    if markdown:
        frontmatter = json.loads(properties)
        frontmatter_tags = frontmatter.get("tags")
        if isinstance(frontmatter_tags, list):
            tags.update(key for value in frontmatter_tags if (key := tag_key(value)))
        indexed_tags = json.dumps(sorted(tags), ensure_ascii=False, separators=(",", ":"))
        outgoing_links = dict.fromkeys(yaml_links(frontmatter))
        outgoing_links.update(links)
        outgoing = json.dumps(list(outgoing_links), ensure_ascii=False, separators=(",", ":"))
        references = link_keys(relative_path, outgoing_links)
        link_digest = sha256(json.dumps(references, ensure_ascii=False).encode("utf-8")).hexdigest()
        if old is not None and old["link_digest"] == link_digest:
            references = None
    link_path, link_name = path_key(relative_path), path_key(path.name)
    if (same_source and same_metadata and old["tags"] == indexed_tags and old["link_digest"] == link_digest
            and old["link_path"] == link_path and old["link_name"] == link_name and old["outgoing"] == outgoing):
        return None
    folder = "/".join(relative.parts[:-1])
    values = (relative_path, folder, path.name, ext, *metadata, properties, error, digest, indexed_tags,
              link_path, link_name, link_digest, outgoing)
    return values, references


@dataclass
class Scan:
    root: str
    directory: Path
    paths: object
    generation: int = 0
    examined: int = 0
    unavailable: int = 0
    exhausted: bool = False
    complete: bool = False
    workflow: str | None = None
    waiting: str | None = None
    work: object = None
    pending_path: Path | None = None
    unverified_files: set = field(default_factory=set)
    unverified_dirs: set = field(default_factory=set)
    prune_after: str = ""

    def prune(self, db):
        stale = db.execute("""SELECT path FROM entries WHERE root=? AND generation<>? AND path>?
                             ORDER BY path LIMIT ?""",
                           (self.root, self.generation, self.prune_after, BATCH_SIZE)).fetchall()
        if stale:
            self.prune_after = stale[-1][0]
        confirmed = ((self.root, path) for (path,) in stale if path not in self.unverified_files and not
                     any(parent.as_posix() in self.unverified_dirs for parent in PurePosixPath(path).parents))
        removed = db.executemany("DELETE FROM entries WHERE root=? AND path=?", confirmed).rowcount
        self.complete = len(stale) < BATCH_SIZE
        return removed

    def batch(self, store, work, stop, closing):
        try:
            if not available_root(self.directory):
                raise OSError
        except OSError:
            self.complete = True
            self.unavailable += 1
            if not closing.is_set():
                store.stage(self.root, "Folder unavailable", self.examined, self.unavailable, work.scope.job_id,
                            reconciled=bool(self.generation))
            return
        changes, seen, deleted = [], [], []
        deadline = monotonic() + 0.12

        def interrupted():
            return stop.is_set() or closing.is_set()

        with store.connect() as db:
            for _ in range(BATCH_SIZE):
                if closing.is_set():
                    stop.set()
                if self.exhausted or stop.is_set() or monotonic() >= deadline:
                    break
                if self.pending_path is not None:
                    path, self.pending_path = self.pending_path, None
                else:
                    try:
                        path = next(self.paths)
                    except StopIteration:
                        self.exhausted = True
                        break
                if isinstance(path, UnavailableDirectory):
                    self.unavailable += 1
                    self.unverified_dirs.add(path.path.relative_to(self.directory).as_posix())
                elif path is not None:
                    relative = path.relative_to(self.directory).as_posix()
                    old = db.execute("""SELECT size, mtime, ctime, stamp, properties, error, digest, tags, link_digest,
                                       link_path, link_name, outgoing
                                       FROM entries
                                       WHERE root=? AND path=?""", (self.root, relative)).fetchone()
                    self.examined += 1
                    try:
                        values = describe(self.directory, path, old, force=not self.generation, interrupted=interrupted)
                        if values is not None:
                            changes.append(values)
                        elif old and self.generation:
                            seen.append(relative)
                    except InterruptedError:
                        self.examined -= 1
                        self.pending_path = path
                        break
                    except (FileNotFoundError, NotADirectoryError):
                        if not self.generation:
                            deleted.append(relative)
                    except OSError:
                        self.unavailable += 1
                        self.unverified_files.add(relative)
        if closing.is_set():
            stop.set()
            return
        with store.connect(write=True) as db:
            if not db.execute("SELECT 1 FROM roots WHERE id=?", (self.root,)).fetchone():
                self.complete = True
                stop.set()
                return
            db.executemany("""INSERT INTO entries
                           (root,path,folder,name,ext,size,mtime,ctime,stamp,properties,error,digest,tags,
                            link_path,link_name,link_digest,outgoing,generation)
                           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                           ON CONFLICT(root,path) DO UPDATE SET folder=excluded.folder, name=excluded.name,
                           ext=excluded.ext, size=excluded.size, mtime=excluded.mtime, ctime=excluded.ctime,
                           stamp=excluded.stamp, properties=excluded.properties, error=excluded.error,
                           generation=excluded.generation, digest=excluded.digest, tags=excluded.tags,
                           link_path=excluded.link_path, link_name=excluded.link_name, link_digest=excluded.link_digest,
                           outgoing=excluded.outgoing""",
                           ((self.root, *values, self.generation) for values, _ in changes))
            refreshed = [(values[0], links) for values, links in changes if links is not None]
            db.executemany("DELETE FROM note_links WHERE root=? AND source=?",
                           ((self.root, source) for source, _ in refreshed))
            db.executemany("INSERT INTO note_links(root, source, target, fallback) VALUES (?, ?, ?, ?)",
                           ((self.root, source, target, fallback) for source, links in refreshed
                            for target, fallback in links))
            db.executemany("UPDATE entries SET generation=? WHERE root=? AND path=?",
                           ((self.generation, self.root, path) for path in seen))
            removed = db.executemany("DELETE FROM entries WHERE root=? AND path=?",
                                     ((self.root, path) for path in deleted)).rowcount
            self.complete = self.exhausted
            if self.exhausted and self.generation:
                self.complete = False
                if not stop.is_set():
                    removed += self.prune(db)
            stage = "Checking folders" if self.generation else "Updating changed files"
            if self.complete:
                stage = "Folders or files unavailable" if self.unavailable else "Up to date"
            elif stop.is_set():
                stage = "Paused for interactive work"
            store.save_stage(db, self.root, stage, self.examined, self.unavailable, work.scope.job_id,
                             reconciled=self.complete and bool(self.generation), changed=bool(changes or removed))


@dataclass
class RootWatch:
    directory: Path
    due: float = 0
    watch: DirectoryWatch | None = None
    retry_watch: float = 0
    events: dict = field(default_factory=dict)
    changed: float = 0
    overflow: bool = False


class BasesRunner:
    """Coalesce notifications, schedule scans, and let the harness own each claim."""

    def __init__(self, store, harness):
        self.store = store
        self.harness = harness
        self.closing = Event()
        self.shutdown_by = float("inf")
        self.notice = Event()
        self.lock = Lock()
        self.roots = {}
        self.thread = Thread(target=self.loop, name="Bases scheduler", daemon=True)

    @property
    def stopped(self):
        # A daemon blocked in filesystem I/O cannot hold the host open.
        return not self.thread.is_alive() or monotonic() >= self.shutdown_by

    def start(self):
        self.thread.start()

    def close(self):
        if not self.closing.is_set():
            self.shutdown_by = monotonic() + SHUTDOWN_SECONDS
        self.closing.set()
        self.notice.set()

    def notify(self, watch, path, action):
        if path is not None:
            relative = Path(path)
            if (relative.anchor or not relative.parts or ".." in relative.parts
                    or any(part.lower() in EXCLUDED_FOLDERS for part in relative.parts)
                    or self.store.excluded(watch.directory / relative)):
                return
        with self.lock:
            if watch.overflow:
                return
            if path is None or len(watch.events) >= 4096:
                watch.overflow = True
                watch.events.clear()
            else:
                watch.events[path] = action
            watch.changed = monotonic()
        self.notice.set()

    def update_watches(self):
        roots = self.store.roots()
        now = monotonic()
        for root in self.roots.keys() - roots.keys():
            state = self.roots.pop(root)
            if state.watch:
                state.watch.close()
        for ident, path in roots.items():
            state = self.roots.setdefault(ident, RootWatch(path))
            if os.name == "nt" and now >= state.retry_watch and (
                    state.watch is None or not state.watch.thread.is_alive()):
                state.retry_watch = now + 5
                try:
                    if not available_root(path):
                        continue
                except OSError:
                    continue
                state.watch = DirectoryWatch(path, lambda path, action, state=state: self.notify(state, path, action))
                state.watch.start()

    def changes(self, root, state):
        with self.lock:
            if monotonic() < state.changed + 0.25:
                return []
            if state.overflow:
                state.overflow = False
                state.due = 0
            events, state.events = state.events, {}
        try:
            return self.classify_changes(root, state, events)
        except (OSError, sqlite3.Error):
            state.due = 0
            raise

    def classify_changes(self, root, state, events):
        paths = []
        with self.store.connect() as db:
            for name, action in events.items():
                relative = Path(name)
                path = state.directory / relative
                if action in (2, 4):
                    prefix = relative.as_posix()
                    if db.execute("SELECT 1 FROM entries WHERE root=? AND path>=? AND path<? LIMIT 1",
                                  (root, prefix + "/", prefix + "0")).fetchone():
                        state.due = 0
                        continue
                if action != 3 and path.is_dir():
                    state.due = 0
                elif path.suffix.lower() in DOCUMENT_TYPES:
                    paths.append(path)
        return paths

    def scheduled(self):
        now = monotonic()
        for root, state in self.roots.items():
            if state.watch and state.watch.thread.is_alive() and not state.watch.ready.is_set() and now < state.retry_watch:
                continue
            if state.overflow and now < state.changed + 0.25:
                continue
            paths = self.changes(root, state) if state.events or state.overflow else []
            if now >= state.due:
                state.due = now + RECONCILE_SECONDS
                return Scan(root, state.directory, walk(self.store, state.directory), time_ns())
            if paths:
                return Scan(root, state.directory, iter(paths))
        return None

    def loop(self):
        scan = None
        heartbeat = 0
        ready = False
        try:
            while not self.closing.is_set():
                try:
                    if not ready:
                        self.store.prepare()
                        ready = True
                    if monotonic() >= heartbeat:
                        self.store.activity(time())
                        self.update_watches()
                        heartbeat = monotonic() + 2
                    if scan is not None and scan.root not in self.roots:
                        self.finish(scan)
                        scan = None
                    if scan is None:
                        scan = self.scheduled()
                    if scan is not None:
                        ran = self.run_scan(scan)
                        if scan.complete:
                            self.finish(scan)
                            scan = None
                        if ran:
                            continue
                except (OSError, sqlite3.Error):
                    if scan is not None:
                        scan.unavailable += 1
                        try:
                            self.finish(scan)
                            self.store.stage(scan.root, "Indexing failed", scan.examined, scan.unavailable)
                        except sqlite3.Error:
                            pass
                        scan = None
                self.notice.wait(0.5)
                self.notice.clear()
        finally:
            try:
                if scan is not None:
                    self.finish(scan)
                    self.store.stage(scan.root, "Interrupted by harness shutdown", scan.examined, scan.unavailable)
            finally:
                for state in self.roots.values():
                    if state.watch:
                        state.watch.close()
                if ready:
                    try:
                        self.store.activity(0)
                    except sqlite3.Error:
                        pass

    def finish(self, scan):
        if scan.generation:
            scan.paths.close()
        if scan.work is not None:
            self.harness.cancel_work(scan.work)
        if scan.unavailable and (state := self.roots.get(scan.root)):
            state.due = min(state.due, monotonic() + RETRY_SECONDS)

    def run_scan(self, scan):
        if scan.work is None:
            try:
                loader()
            except VoiceError as exc:
                scan.complete = True
                scan.unavailable = 1
                self.store.stage(scan.root, str(exc), 0, 1)
                return False
            scan.work = self.harness.submit_work(WorkRequest(CAPABILITY, session_only=True, targeted=True,
                                                              yield_to_interactive=True), workflow_id=scan.workflow)
            scan.workflow = scan.work.scope.workflow_id
            scan.waiting = None
        job = scan.work.scope.job_id
        worker = WorkerSpec("bases-local", {CAPABILITY: lambda work, _access, stop:
                            scan.batch(self.store, work, stop, self.closing)}, lambda _work: RESOURCE)

        def blocked(reason):
            if reason != scan.waiting:
                self.store.stage(scan.root, reason[:1].upper() + reason[1:], scan.examined, scan.unavailable, job)
                scan.waiting = reason

        if not self.harness.run_next(worker, job_id=job, waiting=blocked):
            # A queued batch may be cancelled before the worker gets its claim.
            if self.harness.queue.status(job) != "queued":
                scan.work = None
            return False
        scan.work = None
        if self.harness.queue.status(job) == "failed":
            scan.complete = True
            scan.unavailable += 1
            self.store.stage(scan.root, "Indexing failed", scan.examined, scan.unavailable, job)
        return True
