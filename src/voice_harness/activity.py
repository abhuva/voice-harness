"""Bounded observations of work stages, owned by the process doing the work."""

from collections import deque
from dataclasses import asdict, dataclass, replace
from threading import Lock
from time import time
from uuid import uuid4


@dataclass(frozen=True)
class Span:
    id: str
    module: str
    stage: str
    start: float
    end: float | None = None
    outcome: str = ""
    job: str = ""
    workflow: str = ""
    turn: str = ""
    model: str = ""


class Activity:
    def __init__(self, limit=400):
        self.lock = Lock()
        self.active = {}
        self.recent = deque(maxlen=limit)

    def stage(self, key, module, stage, scope=None, *, model="", audience=None, existing=False):
        with self.lock:
            at = time()
            previous = self.active.get(key)
            if previous is None and existing:
                return
            if previous is not None:
                span, owner = previous
                if span.stage == stage:
                    return
                self.recent.append((replace(span, end=max(at, span.start)), owner))
            self.active[key] = (Span(uuid4().hex, module, stage, at,
                                     job=scope.job_id if scope else "",
                                     workflow=scope.workflow_id if scope else "",
                                     turn=(scope.turn_id or "") if scope else "", model=model), audience)

    def finish(self, key, outcome=""):
        with self.lock:
            record = self.active.pop(key, None)
            if record is not None:
                span, audience = record
                self.recent.append((replace(span, end=max(time(), span.start), outcome=outcome), audience))

    def snapshot(self, audience=None, limit=400):
        with self.lock:
            recent = [span for span, owner in self.recent if owner == audience][-limit:]
            active = [span for span, owner in self.active.values() if owner == audience]
        return [asdict(span) for span in (*recent, *active)]
