"""Headless generation for an explicitly selected loopback endpoint."""

from dataclasses import dataclass, field
from threading import Event, Lock, Thread

from .completion import generate, loopback_endpoint
from .completion_work import CompletionConversation
from .contracts import VoiceError


@dataclass(frozen=True)
class Generation:
    stop: Event = field(default_factory=Event)


class PlaygroundCompletion:
    def __init__(self):
        self.lock = Lock()
        self.active = None
        self.conversation = CompletionConversation()

    @property
    def history(self):
        with self.lock:
            return tuple(self.conversation.history)

    def start(self, endpoint, model, request, *, include_history, report, finished):
        loopback_endpoint(endpoint)
        with self.lock:
            if self.active is not None:
                raise VoiceError("Finish the current generation before sending a prompt.")
            target = endpoint, model
            request = self.conversation.prepare(target, request, include_history)
            job = self.active = Generation()
            try:
                Thread(target=self._run, name="playground-generation", args=(
                    job, target, request, self.conversation.revision, report, finished)).start()
            except RuntimeError as exc:
                self.active = None
                raise VoiceError("Could not start the local request.") from exc
            return job

    def _run(self, job, target, request, revision, report, finished):
        result = None
        try:
            result = generate(*target, request, job.stop, report)
            note = result.status() if result is not None else "Stopped."
        except VoiceError as exc:
            note = str(exc)
        except Exception:
            note = "Could not complete the local request."
        with self.lock:
            if job.stop.is_set():
                note, result = "Stopped.", None
            if result is not None:
                self.conversation.remember(target, revision, request.prompt, result)
            self.active = None
        finished(job, note, result)

    def cancel(self, job):
        with self.lock:
            if self.active is job:
                job.stop.set()

    def clear(self):
        with self.lock:
            self.conversation.clear()
            if self.active is not None:
                self.active.stop.set()
