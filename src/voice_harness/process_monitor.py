"""Sample the local processes displayed by Monitor."""

from concurrent.futures import ThreadPoolExecutor
from math import isfinite
import os
from threading import Lock
from time import monotonic, time

from .gpu_counters import GpuCounters
from .resources import windows_process_sample
from .windows_inventory import windows_process_inventory


_TICKS_PER_SECOND = 10_000_000
_UNIX_EPOCH = 116_444_736_000_000_000
_LABELS = {
    "monitor": "Monitor",
    "voice": "Voice host",
    "codex": "Codex service",
    "worker": "Model worker",
    "inference": "Local inference",
    "hermes": "Local Hermes gateway",
    "app-server": "Codex App Server",
}


def _voice_details(snapshot, roots):
    if not isinstance(snapshot.get("host"), dict):
        return {}, None
    status = snapshot.get("host") or {}
    diagnostics = snapshot.get("diagnostics") or {}
    candidates = [pid for pid, row in roots.items() if row["role"] == "voice"]
    pid = status.get("pid", candidates[0] if len(candidates) == 1 else None)
    if pid not in candidates:
        return {}, None
    shared = list(diagnostics.get("modules", ()))
    operation = (snapshot.get("voice") or {}).get("operation") or {}
    active = bool(shared) or operation.get("busy") is True
    if operation.get("busy") is True and operation.get("stage"):
        shared.append(operation["stage"])
    models = {}
    for model in diagnostics.get("models", ()):
        name = " · ".join(filter(None, (model.get("kind"), model.get("model"), model.get("backend"))))
        child = model.get("pid")
        if child is None or child == pid:
            shared.append(f"{name} · {model['state']}")
        else:
            entry = models.setdefault(child, {"name": name, "state": model["state"], "details": []})
            label = f"{name} · {model['state']}"
            if label not in entry["details"]:
                entry["details"].append(label)
    state = status.get("state")
    models[pid] = {"state": state.title() if state in ("starting", "stopping")
                   else "Working" if active else "Idle",
                   "details": list(dict.fromkeys(shared))}
    return models, pid


def _codex_details(reported, roots):
    if not isinstance(reported, dict):
        return {}, None
    pid = reported.get("pid")
    if pid not in roots or roots[pid]["role"] != "codex":
        return {}, None
    revision = reported.get("revision")
    details = {pid: {"details": [f"Started from {revision}"] if revision else []}}
    for row in reported.get("sessions", ()):
        if type(row.get("pid")) is not int:
            continue
        details[row["pid"]] = {"name": row["name"] or "Codex App Server", "state": row["state"],
                               "details": [value for value in (row["folder"], row["branch"]) if value]}
    return details, pid


class ProcessSampler:
    def __init__(self, root, voice, codex, *, inventory=windows_process_inventory, measure=windows_process_sample,
                 gpu_factory=None, monitor_pid=None, clock=monotonic, cores=None):
        self.root, self.voice, self.codex = root, voice, codex
        self.inventory, self.measure = inventory, measure
        self.gpu_factory = gpu_factory or (lambda: GpuCounters(adapter_memory=True))
        self.monitor_pid = monitor_pid if monitor_pid is not None else os.getpid()
        self.clock, self.cores = clock, cores or os.cpu_count() or 1
        self.gpu = None
        self.adapter_dedicated_bytes = None
        self.prior = {}

    def sample(self):
        rows = {row["pid"]: row for row in self.inventory(self.root) if row["pid"] > 0}
        voice_snapshot = self.voice() or {}
        codex_snapshot = self.codex() or {}
        for pid, role in (((voice_snapshot.get("host") or {}).get("pid"), "voice"),
                          (codex_snapshot.get("pid"), "codex"), (self.monitor_pid, "monitor")):
            if pid in rows:
                rows[pid] = {**rows[pid], "role": role}
        owners = {pid: row for pid, row in rows.items() if row["role"] in _LABELS and row["role"] != "app-server"}
        roots = {pid: row for pid, row in owners.items()
                 if not self.same_launcher(row, owners.get(row["parent"]))}
        children = {}
        for pid, row in rows.items():
            parent = rows.get(row["parent"])
            if pid not in roots and parent and parent["pid"] != pid and parent["started"] <= row["started"]:
                children.setdefault(parent["pid"], []).append(row)

        voice, voice_pid = _voice_details(voice_snapshot, owners)
        codex, codex_pid = _codex_details(codex_snapshot, owners)
        metadata = {voice_pid: voice, codex_pid: codex}
        if self.gpu is None:
            self.gpu = self.gpu_factory()
        _, vram = self.gpu.read()
        self.adapter_dedicated_bytes = self.gpu.adapter_dedicated_bytes
        now = self.clock()
        prior = {}
        groups = []
        for root in roots.values():
            pending = [(root, 0, {})]
            processes = []
            while pending:
                row, depth, labels = pending.pop()
                labels = metadata.get(row["pid"], labels)
                ident = f"{row['pid']}:{row['started']}"
                ram, cpu_seconds, creation = self.measure(row["pid"])
                # CIM timestamps have microsecond precision. Confirm that the
                # native handle still belongs to the observed PID incarnation.
                confirmed = creation is not None and abs(creation - row["started"]) < 10
                cpu = None
                if confirmed and cpu_seconds is not None:
                    prior[ident] = now, cpu_seconds
                    if ident in self.prior:
                        at, previous = self.prior[ident]
                        if now > at and cpu_seconds >= previous:
                            cpu = min(100, 100 * (cpu_seconds - previous) / (now - at) / self.cores)
                dedicated = vram.get(row["pid"]) if confirmed and vram is not None else None
                vram_bytes = int(dedicated) if dedicated is not None and isfinite(dedicated) and dedicated >= 0 else None
                item = {"id": ident, "pid": row["pid"], "depth": depth,
                        "name": _LABELS.get(row["role"], row["image"]), "state": "Running",
                        "image": row["image"], "details": [], "started": (row["started"] - _UNIX_EPOCH) / _TICKS_PER_SECOND,
                        "cpu": cpu, "ram": ram if confirmed else None,
                        "vram": vram_bytes}
                processes.append(item | labels.get(row["pid"], {}))
                pending.extend((child, depth + 1, labels) for child in reversed(children.get(row["pid"], ())))
            owner = next((item for item in processes if item["pid"] in metadata), processes[0])
            groups.append({"id": processes[0]["id"], "name": _LABELS[root["role"]], "state": owner["state"],
                           "processes": processes, "notice": ("Session details unavailable"
                                                               if root["role"] == "codex" and owner["pid"] != codex_pid
                                                               else "")})
        self.prior = prior
        return groups

    @staticmethod
    def same_launcher(row, parent):
        # A Windows Python virtual environment can expose a redirector and
        # its interpreter with the same launch arguments.
        return (parent is not None and parent["pid"] != row["pid"]
                and parent["started"] <= row["started"] and parent["role"] == row["role"])

    def close(self):
        if self.gpu is not None:
            self.gpu.close()


class ProcessReadings:
    """Keep process and hardware queries off the workspace request thread."""

    def __init__(self, sampler, interval=2):
        self.sampler, self.interval = sampler, interval
        self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="monitor-processes")
        self.lock = Lock()
        self.pending = None
        self.latest = {"state": "sampling", "at": None, "groups": []}
        self.next_sample = 0
        self.closed = False

    def read(self):
        with self.lock:
            if self.pending is not None and self.pending.done():
                try:
                    self.latest = self.pending.result()
                except Exception:
                    self.latest = {**self.latest, "state": "unavailable"}
                finally:
                    self.pending = None
            now = monotonic()
            if not self.closed and self.pending is None and now >= self.next_sample:
                self.pending = self.executor.submit(self.capture)
                self.next_sample = now + self.interval
            return self.latest

    def capture(self):
        groups = self.sampler.sample()
        return {"state": "ready", "groups": groups, "at": time(),
                "adapter_vram": self.sampler.adapter_dedicated_bytes}

    def close(self):
        with self.lock:
            if not self.closed:
                self.closed = True
                if self.pending is not None:
                    self.pending.cancel()
                if self.next_sample:
                    self.executor.submit(self.sampler.close)
                self.executor.shutdown(wait=False)
