"""Own the headless Supernote browse, import, and preview workflow."""

from base64 import b64encode
from hashlib import sha256
import re
from threading import Event, Lock, Thread
from uuid import uuid4

from .contracts import VoiceError
from .supernote_device import BrowseAccess, TransferCancelled, device_address
from .supernote_render import RenderError, render_page
from .supernote_store import SupernoteStore


_DIGEST = re.compile(r"[0-9a-f]{64}")


class _Cancelled(Exception):
    pass


class SupernoteImport:
    def __init__(self, path, *, device=None, renderer=render_page):
        self.store = SupernoteStore(path)
        self.device = BrowseAccess() if device is None else device
        self.renderer = renderer
        self._lock = Lock()
        self._worker = None
        self._job = None
        self._cancel = None
        self._closed = False
        self._address = None
        self._folder = ()
        self._entries = {}
        self._preview = None

    def close(self):
        with self._lock:
            self._closed = True
            worker = self._worker
            if self._cancel is not None:
                self._cancel.set()
        if worker is not None:
            worker.join(timeout=6)

    def _snapshot(self):
        settings, notes = self.store.state()
        job = settings.get("job")
        if job and job["state"] == "running" and self._worker is None:
            lease = self.store.claim()
            if lease is not None:
                with lease:
                    settings, notes = self.store.state()
                    job = settings.get("job")
                    if job and job["state"] == "running":
                        job = {**job, "state": "interrupted", "message": _with_progress(
                            job, "Supernote work was interrupted. Try again.")}
                        self.store.remember(job=job)
        preview = None
        if self._preview:
            note_id, revision, index = self._preview
            note = next((note for note in notes if note["id"] == note_id and note["revision"] == revision), None)
            if note:
                preview = {**note, "index": index}
        return {
            "address": self._address or settings.get("address", ""),
            "folder": "/" + "/".join(entry.name for entry in self._folder) if self._address else None,
            "hasParent": bool(self._folder),
            "entries": [{"id": key, "name": item.name, "directory": item.directory}
                        for key, item in self._entries.items()],
            "notes": notes,
            "job": job,
            "canCancel": bool(self._worker and self._job["state"] == "running" and not self._cancel.is_set()),
            "preview": preview,
        }

    def current(self):
        with self._lock:
            return self._snapshot()

    def change(self, value):
        if not isinstance(value, dict):
            raise ValueError
        with self._lock:
            if self._closed:
                raise VoiceError("Monitor is closing.")
            if value.get("action") == "cancel":
                if self._worker and value.get("job") == self._job["id"] and self._job["state"] == "running":
                    self._cancel.set()
                    self._update("Cancelling", "Cancelling Supernote work…")
                return self._snapshot()
            if self._worker:
                raise VoiceError("Supernote work is already in progress.")
            return self._start_command(value)

    def _start_command(self, value):
        action = value.get("action")
        if action == "browse":
            address = device_address(value.get("address"))
            folder = self._folder if address == self._address else ()
            return self._start("Listing", "Reading Supernote folders and notes…",
                               lambda: self._browse(address, folder))
        if action == "up" and self._folder:
            return self._start("Listing", "Reading Supernote folders and notes…",
                               lambda: self._browse(self._address, self._folder[:-1]))
        if action in ("folder", "import"):
            key = value.get("entry")
            entry = self._entries.get(key) if isinstance(key, str) else None
            if entry is None or entry.directory != (action == "folder"):
                raise VoiceError("Browse Supernote and select an entry from the current folder.")
            if entry.directory:
                return self._start("Listing", "Reading Supernote folders and notes…",
                                   lambda: self._browse(self._address, (*self._folder, entry)))
            return self._start("Downloading", "Downloading the selected notebook…",
                               lambda: self._import(self._address, entry))
        if action == "view":
            note_id, revision, index = value.get("note"), value.get("revision"), value.get("index")
            self._validate_page(note_id, revision, index)
            _, notes = self.store.state()
            if not any(note["id"] == note_id and note["revision"] == revision and index < note["pages"]
                       for note in notes):
                raise VoiceError("Choose a page from the current imported notebook.")
            return self._start("Rendering", f"Opening page {index + 1}…",
                               lambda: self._view(note_id, revision, index))
        raise ValueError

    def _start(self, stage, message, work):
        lease = self.store.claim()
        if lease is None:
            raise VoiceError("Supernote work is already in progress in another Monitor window.")
        try:
            self._job = {"id": uuid4().hex, "state": "running", "stage": stage, "message": message, "count": None}
            self.store.remember(job=self._job)
            self._cancel = Event()
            self._worker = Thread(target=self._run, args=(lease, work), name="supernote-import", daemon=True)
            result = self._snapshot()
            self._worker.start()
            return result
        except BaseException:
            self._worker = self._cancel = None
            lease.close()
            raise

    def _check(self):
        if self._cancel.is_set():
            raise _Cancelled

    def _update(self, stage, message, *, state="running", count=None):
        job = self._job_state(stage, message, state, count)
        self.store.remember(job=job)
        self._job = job

    def _job_state(self, stage, message, state, count):
        return {**self._job, "state": state, "stage": stage, "message": message,
                "count": self._job["count"] if count is None else count}

    def _run(self, lease, work):
        try:
            result = work()
            error = None
        except Exception as exc:
            error = exc
        with self._lock:
            try:
                if error is not None:
                    raise error
                message, count, publish = result
                self._check()
                job = self._job_state("Complete", message, "complete", count)
                publish(job)
                self._job = job
            except (_Cancelled, TransferCancelled):
                self._stop_job("cancelled", "Supernote work cancelled.")
            except (VoiceError, RenderError) as exc:
                self._stop_job("failed", str(exc))
            except Exception:
                self._stop_job("failed", "Could not finish Supernote work. Check local storage and try again.")
            finally:
                try:
                    lease.close()
                finally:
                    self._worker = self._cancel = None

    def _stop_job(self, state, message):
        self._update(self._job["stage"], _with_progress(self._job, message), state=state)

    def _browse(self, address, folder):
        location = folder[-1] if folder else None
        entries = self.device.list_folder(address, location.path if location else (), self._cancel,
                                          trailing_slash=bool(location and location.trailing_slash))

        def publish(job):
            self.store.remember(address=address, job=job)
            self._address, self._folder = address, folder
            self._entries = {uuid4().hex: entry for entry in entries}

        count = len(entries)
        return f"Found {count} folders and notes.", count, publish

    def _import(self, address, entry):
        data = self.device.download(address, entry, self._cancel)
        note_id = sha256((address + "/" + "/".join(entry.path)).encode()).hexdigest()
        revision = sha256(data).hexdigest()
        if self.store.has_page(note_id, revision, 0):
            return "This notebook revision is already imported.", None, self._cached_page(note_id, revision, 0)
        with self._lock:
            self._check()
            self._update("Rendering", "Downloaded one notebook. Rendering the first page…", count=1)
        first = self.renderer(data, 0, self._check)

        def publish(job):
            self.store.save(note_id, address, entry, revision, data, first, job=job)
            self._show(note_id, revision, 0)

        return f"Imported {first.count} page{'s' if first.count != 1 else ''}.", first.count, publish

    def _view(self, note_id, revision, index):
        if self.store.has_page(note_id, revision, index):
            return "Page ready.", 1, self._cached_page(note_id, revision, index)
        original = self.store.original(note_id, revision)
        if original is None:
            raise VoiceError("This notebook revision has been replaced. Open the latest import.")
        page = self.renderer(original, index, self._check)

        def publish(job):
            self.store.save_page(note_id, index, page, job=job)
            self._show(note_id, revision, index)

        return "Page ready.", 1, publish

    def _cached_page(self, note_id, revision, index):
        def publish(job):
            self.store.remember(job=job)
            self._show(note_id, revision, index)
        return publish

    def _show(self, note_id, revision, index):
        self._preview = note_id, revision, index

    @staticmethod
    def _validate_page(note_id, revision, index):
        if (not all(isinstance(value, str) and _DIGEST.fullmatch(value) for value in (note_id, revision))
                or type(index) is not int or not 0 <= index < 2000):
            raise ValueError

    def page(self, note_id, revision, index):
        self._validate_page(note_id, revision, index)
        result = self.store.page(note_id, revision, index)
        if result is None:
            raise VoiceError("This page is unavailable. Open the latest import.")
        image, text = result
        return {"image": b64encode(image).decode("ascii"), "text": text}


def _with_progress(job, message):
    # A running import records its completed download before it renders the first page.
    if job["count"] == 1:
        return message + " One notebook was downloaded."
    return message
