"""Read-only local runtime and hardware observations."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from sqlite3 import Error as StateError
from threading import Lock

from .hardware import HardwareSampler


@dataclass(frozen=True)
class MonitorSnapshot:
    hardware: str
    models: tuple
    usage: dict
    load_seconds: float | None
    released_bytes: int | None
    modules: frozenset[str]
    turns: tuple
    jobs: tuple | None


class Monitor:
    def __init__(self, harness):
        self.harness = harness
        self.sampler = HardwareSampler()
        self._lock = Lock()
        self._executor = None
        self._sample = None
        self._hardware = "Reading CPU, GPU and memory…"
        self._usage = {}
        self._closed = False

    def snapshot(self):
        models = self.harness.models.observations()
        with self._lock:
            if not self._closed:
                if self._executor is None:
                    self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="monitor-hardware")
                if self._sample is not None and self._sample.done():
                    try:
                        hardware, self._usage = self._sample.result()
                        self._hardware = "\n".join(hardware)
                    except Exception:
                        self._usage = {}
                        self._hardware = "Host readings are temporarily unavailable."
                    self._sample = None
                if self._sample is None:
                    self._sample = self._executor.submit(self.sampler.sample, models)
            hardware, usage = self._hardware, dict(self._usage)
        modules, turns = self.harness.telemetry.snapshot()
        load, released = self.harness.models.recognition_relief()
        try:
            jobs = tuple(self.harness.queue.recent())
        except StateError:
            jobs = None
        return MonitorSnapshot(hardware, models, usage, load, released, modules, turns, jobs)

    def close(self):
        with self._lock:
            self._closed = True
            if self._executor is not None:
                self._executor.submit(self.sampler.close)
                self._executor.shutdown(wait=False)
                self._executor = None
