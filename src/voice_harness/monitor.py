"""Read-only local runtime and hardware observations."""

from dataclasses import dataclass
from sqlite3 import Error as StateError

from .hardware import HardwareReadings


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
    resources: dict | None


class Monitor:
    def __init__(self, harness):
        self.harness = harness
        self.readings = HardwareReadings()

    def snapshot(self):
        models = self.harness.models.observations()
        sample = self.readings.poll(models)
        hardware, usage, resources = sample or (("Reading CPU, GPU and memory…",), {}, None)
        if self.readings.last_error:
            hardware = (self.readings.last_error, *hardware) if sample else (self.readings.last_error,)
        modules, turns = self.harness.telemetry.snapshot()
        load, released = self.harness.models.recognition_relief()
        try:
            jobs = tuple(self.harness.queue.recent())
        except StateError:
            jobs = None
        return MonitorSnapshot("\n".join(hardware), models, usage, load, released, modules, turns, jobs, resources)

    def close(self):
        self.readings.close()
