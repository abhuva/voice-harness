"""Completion placement, caller defaults, and workflow results."""

from collections import deque
from dataclasses import asdict, dataclass, replace
import json
from uuid import uuid4

from .completion import CompletionResult, GenerationSettings
from .contracts import VoiceError
from .llm import MAX_REPLY
from .node_adapters import run_job
from .node_protocol import Offer
from .placement import AUTO


LABEL = "Text completion"


class CompletionConversation:
    def __init__(self):
        self.target = None
        self.revision = 0
        self.history = deque(maxlen=8)

    def prepare(self, target, request, include_history):
        if target != self.target:
            self.target = target
            self.clear()
        return replace(request, history=tuple(self.history)) if include_history else request

    def remember(self, target, revision, prompt, result):
        if (target, revision) != (self.target, self.revision):
            return False
        self.history.append((prompt, result.text))
        return True

    def clear(self):
        self.revision += 1
        self.history.clear()


class CompletionPreferences:
    """Generation settings belong to the caller and the selected destination."""

    def __init__(self, path):
        self.path = path
        self.last, self.settings, self.error = {}, {}, ""
        try:
            data = json.loads(path.read_text("utf-8-sig"))
            self.last = {target: Offer(**offer) for target, offer in data["selected"].items()}
            self.settings = {key: GenerationSettings(**values) for key, values in data["settings"].items()}
            if any(offer.kind != "completion" for offer in self.last.values()):
                raise ValueError
        except FileNotFoundError:
            pass
        except (OSError, TypeError, ValueError, KeyError, AttributeError, VoiceError):
            self.last, self.settings = {}, {}
            self.error = "Could not read saved completion settings. The form uses defaults."

    @staticmethod
    def key(target, offer):
        return f"{target}/{offer.backend}/{offer.model}"

    def for_model(self, target, offer):
        return self.settings.get(self.key(target, offer), GenerationSettings())

    def save(self, target, offer, generation):
        if offer.kind != "completion" or not isinstance(generation, GenerationSettings):
            raise VoiceError("Choose a completion model and valid generation settings.")
        last, settings = {**self.last, target: offer}, {**self.settings, self.key(target, offer): generation}
        data = {"selected": {key: asdict(item) for key, item in last.items()},
                "settings": {key: asdict(item) for key, item in settings.items()}}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(f".completion-{uuid4().hex}.tmp")
        try:
            tmp.write_text(json.dumps(data, indent=2), "utf-8")
            tmp.replace(self.path)
        finally:
            tmp.unlink(missing_ok=True)
        self.last, self.settings, self.error = last, settings, ""


@dataclass
class CompletionOperation:
    placement: object
    runtime: object
    target: str
    offer: Offer
    request: object
    result: CompletionResult | None = None
    scope: object = None
    history_revision: int | None = None

    def __call__(self, context, stop):
        node = self.placement.choose(self.target, self.offer, stop)
        if node is None or stop.is_set():
            return f"{LABEL} stopped."
        context.report("completion_destination", f"{self.offer.model} on {node.name}")

        def report(kind, value):
            if not stop.is_set():
                context.report("completion_" + kind, value)

        if node.client is None:
            if self.target == AUTO:
                ram, _ = self.runtime.resources(self.offer)
                with context.harness.completion_memory(context.job, ram, stop, lambda text: report("stage", text)) as admitted:
                    if admitted:
                        self.result = self.runtime.generate(self.offer, self.request, stop, report)
            else:
                self.result = self.runtime.generate(self.offer, self.request, stop, report)
        else:
            previous = {}

            def update(snapshot):
                if not isinstance(snapshot, dict):
                    raise VoiceError("The worker returned invalid completion progress.")
                for key, current in snapshot.items():
                    limit = MAX_REPLY if key in ("text", "thinking") else 1024
                    if (key not in ("text", "thinking", "first", "budget", "stage")
                            or not isinstance(current, str) or len(current) > limit):
                        raise VoiceError("The worker returned invalid completion progress.")
                    before = previous.get(key, "")
                    if key in previous and before == current:
                        continue
                    if key in ("text", "thinking"):
                        if not current.startswith(before):
                            raise VoiceError("The worker returned inconsistent completion text.")
                        report(key, current[len(before):])
                    else:
                        report(key, current)
                    previous[key] = current

            values = run_job(node.client, self.offer, {}, self.scope or context.job.work.scope, self.request.encode(), stop,
                             stage=lambda message: report("stage", message), progress=update)
            if values is not None:
                try:
                    self.result = CompletionResult(**values)
                except TypeError:
                    raise VoiceError("The worker returned an invalid completion result.") from None
                if self.result.text != previous.get("text", ""):
                    raise VoiceError("The worker returned inconsistent completion text.")
        return self.result.status() if self.result is not None else f"{LABEL} stopped."
