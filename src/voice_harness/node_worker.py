"""Serve installed speech and decision models on an authorized node address."""

import argparse
import base64
from collections import Counter
from dataclasses import asdict, dataclass, field, replace
from hashlib import sha256
from hmac import compare_digest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
from threading import Event, Lock, Thread
from time import monotonic
from uuid import uuid4

import numpy as np

from .admission import available_memory
from .completion import CompletionRequest, completion_job_seconds
from .completion_runtime import CompletionRuntime
from .model_discovery import DEFAULT_RAM, DEFAULT_VRAM
from .contracts import CallInput, Message, ModelCleanupError, VoiceError
from .events import EventBus
from .fluid_vulkan import DEVICE, FluidVulkan
from .hardware import ProcessMemory, available_nvidia_vram
from .jevos import Jevos
from .jevos_vulkan import JevosVulkan, VULKAN_DIRECTORY
from .node_inventory import decision_offer, identity, inventory, stt_offer, tts_catalogue
from .node_protocol import (
    API, CAPABILITIES, COMPLETION_HEADER, MAX_COMPLETION_INPUT, MAX_INPUT, MAX_REPLY, MODEL_SETTINGS, PORT,
    ModelChoice, ModelDefaults,
    NodeStatus, Offer, TtsChoice, TtsDefaults, node_id, private_address, valid_token,
)
from .presets import OutputSettings, SynthesisSettings, VoiceLibrary
from .recognizer import DictateRecognizer, recognition_key
from .residency import ModelKey, ModelResidency
from .settings import Settings, validate_call
from .tailnet import read_presence, tailscale_binary
from .work_types import Lineage


MIB = 1024 ** 2
MEMORY = {"stt": 1200 * MIB, "tts": 1500 * MIB, "decision": 1152 * MIB, "completion": DEFAULT_RAM}
ACCELERATOR = {"stt": 1250 * MIB, "tts": 1024 * MIB, "decision": 1280 * MIB, "completion": DEFAULT_VRAM}
RELEASE_ERROR = "Model cleanup could not be confirmed. Restart the worker to use this capability."


class NativeModels:
    def __init__(self, settings, decision_directory, stt_device=DEVICE, *, completion=None):
        self.settings = settings
        self.decision_directory = decision_directory
        self.stt_device = stt_device
        self.models = ModelResidency(EventBus())
        self.completion = completion

    def selection(self, offer, options):
        if offer.kind == "stt":
            return validate_call(CallInput(model=offer.model, stt_backend=offer.backend, threads=options["threads"]))
        if offer.kind == "tts":
            temperature = options["temperature"]
            if type(temperature) not in (int, float) or not 0 <= temperature <= 1:
                raise ValueError("Invalid synthesis temperature.")
            voice = SynthesisSettings(offer.model, offer.preset, temperature, offer.backend)
            return OutputSettings().apply_to(voice)
        if options:
            raise ValueError("Unexpected model options.")
        return None

    def execute(self, offer, selection, payload, scope, stop, *, resident, progress=None):
        settings = self.settings
        kind = offer.kind
        if kind == "completion":
            result = self.completion.generate(offer, CompletionRequest.decode(payload), stop, progress,
                                              resident=resident)
            return asdict(result) if result is not None else {}
        warm = payload == {"warm": True} and kind in ("stt", "tts")
        if kind == "stt":
            key = recognition_key(settings.dictate, selection, vulkan_directory=settings.fluid_vulkan)

            def create():
                if offer.backend == "vulkan":
                    return FluidVulkan(settings.fluid_vulkan, selection.threads, lambda _pid: None,
                                       device=self.stt_device)
                model = DictateRecognizer(settings.dictate)
                model.select_model(offer.model, selection.threads)
                return model

            if not warm:
                pcm = base64.b64decode(payload["pcm"], validate=True)
                if not 0 < len(pcm) <= 8 * 16000 * 2 or len(pcm) % 2:
                    raise ValueError("Recognition audio exceeds its bound.")
                run = lambda model: {"text": model.transcribe(np.frombuffer(pcm, dtype="<i2").reshape(-1, 1).copy())}
        elif kind == "tts":
            key = settings.synthesis.key(selection)
            create = lambda: settings.synthesis.create(selection, process_started=lambda _pid: None)
            if not warm:
                text = payload["text"]
                if not isinstance(text, str) or not 1 <= len(text) <= 480:
                    raise ValueError("Invalid synthesis segment.")

                def run(model):
                    pcm = model.render(text, stop)
                    if pcm is None:
                        return {}
                    if len(pcm.data) > MAX_REPLY // 3:
                        raise VoiceError("Synthesized audio exceeded the worker reply limit.")
                    return {"rate": pcm.rate, "pcm": base64.b64encode(pcm.data).decode("ascii")}
        else:
            key = self.decision_key(offer)
            directory = Path(key.configuration[1])
            engine = JevosVulkan if offer.backend == "vulkan" else Jevos
            create = lambda: engine(directory, lambda _pid: None, keep_warm_on_cancel=True)
            questions, items = payload["questions"], payload["messages"]
            if (not isinstance(questions, list) or not 1 <= len(questions) <= 24
                    or any(not isinstance(item, str) or not 1 <= len(item) <= 240 for item in questions)
                    or len(set(questions)) != len(questions) or not isinstance(items, list) or len(items) != 3):
                raise ValueError("Invalid scoring snapshot.")
            messages = []
            for index, item in enumerate(items):
                speaker, body = item["speaker"], item["body"]
                if (not isinstance(speaker, str) or len(speaker) > 100
                        or not isinstance(body, str) or not 1 <= len(body) <= 128 * 1024):
                    raise ValueError("Invalid scoring message.")
                messages.append(Message(str(index), speaker, body))
            run = lambda model: {"scores": model.score(messages, questions, stop)}

        with self.models.borrow(key, create, stop, lambda _stage: None, scope) as model:
            if model is None or stop.is_set() or warm:
                return {}
            pid = getattr(model, "process_id", None)
            if pid:
                resident((pid,))
            try:
                return run(model)
            finally:
                resident(())

    def unload(self, *, only=None):
        self.models.evict_idle(only=only)

    def decision_key(self, offer):
        directory = (self.settings.local / VULKAN_DIRECTORY if offer.backend == "vulkan" else self.decision_directory)
        return ModelKey("decision", (offer.model, str(directory), offer.backend))

    def decision_resident(self, offer):
        key = self.decision_key(offer)
        return any(row[0] == key and row[1] == "Warm" for row in self.models.snapshot())


@dataclass
class Claim:
    id: str
    scope: Lineage
    offer: Offer
    selection: object
    deadline: float
    idle_seconds: int | None = 45
    reserved_ram: int = 0
    reserved_vram: int = 0
    state: str = "reserved"
    result: dict = field(default_factory=dict)
    stop: Event = field(default_factory=Event)
    input_digest: bytes | None = None
    progress: dict = field(default_factory=dict)
    reused: bool = False
    processes: tuple[int, ...] = ()
    observed: tuple[int, int] = (0, 0)
    voice_vram_reserve: int = 0


class Busy(Exception):
    pass


class WorkerConfiguration:
    def __init__(self, path, choices, initial, defaults_type):
        self.path, self.defaults_type = path, defaults_type
        self.offers = {choice.offer for choice in choices}
        self.defaults = None
        try:
            loaded = defaults_type.decode(json.loads(path.read_text("utf-8")))
            if loaded.choice.offer.kind != initial.kind:
                raise ValueError
            self.defaults = loaded
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            if choices:
                choice = next((item for item in choices if item.offer == initial), choices[0])
                self.defaults = defaults_type(0, choice)

    def save(self, revision, choice):
        if self.defaults is None or type(revision) is not int:
            raise ValueError("Invalid worker defaults.")
        if revision != self.defaults.revision:
            raise Busy
        if choice.offer not in self.offers:
            raise ValueError("The selected model is unavailable.")
        defaults = self.defaults_type(revision + 1, choice)
        temporary = self.path.with_name(f".{self.path.stem}-{uuid4().hex}.tmp")
        try:
            temporary.write_text(json.dumps(asdict(defaults), indent=2), encoding="utf-8")
            temporary.replace(self.path)
        finally:
            temporary.unlink(missing_ok=True)
        self.defaults = defaults
        return defaults


class TtsConfiguration(WorkerConfiguration):
    def __init__(self, path, voices):
        self.voices = voices
        super().__init__(path, tuple(item.choice for item in voices), Offer("tts", "18m", "cpu", "alba"), TtsDefaults)


class Worker:
    def __init__(self, identity, offers, models, *, read_ram=available_memory, read_vram=available_nvidia_vram,
                 read_usage=None, tts=None, model_settings=None):
        self.identity, self.models = identity, models
        self.read_ram, self.read_vram = read_ram, read_vram
        self.process_memory = ProcessMemory()
        self.read_usage = self.process_memory.read if read_usage is None else read_usage
        self.tts = tts
        self.model_settings = model_settings or {}
        self.completion = getattr(models, "completion", None)
        self.offers = tuple(offer for offer in offers if self.completion is None or offer.kind != "completion")
        self.memory, self.accelerator = MEMORY.copy(), ACCELERATOR.copy()
        self.catalogue = None
        self.completion_stale = False
        self.claims = {}
        self.warm = {}
        self.failed = {}
        self.evicting = set()
        self.quarantined = {}
        self.lock = Lock()
        self.closing = Event()
        self.readings = (None, None)
        self.janitor = Thread(target=self._maintain, name="node-residency", daemon=True)
        if self.completion is not None:
            self._refresh_catalogue(initial=True)

    def start(self):
        self._sample()
        self.janitor.start()
        if self.completion is not None:
            Thread(target=self._discover, name="node-model-inventory", daemon=True).start()

    def _discover(self):
        while not self.closing.wait(5):
            self._refresh_catalogue()

    def _refresh_catalogue(self, *, initial=False):
        try:
            catalogue = self.completion.inventory() if initial else self.completion.refresh()
        except Exception:
            with self.lock:
                self.completion_stale = True
            return
        with self.lock:
            self.catalogue = catalogue
            self.completion_stale = False
            self.offers = (*[offer for offer in self.offers if offer.kind != "completion"], *catalogue.targets)

    def _maintain(self):
        try:
            while not self.closing.wait(1):
                self._sample()
                self._expire(monotonic())
        finally:
            self.process_memory.close()

    def _sample(self):
        with self.lock:
            tracked = {claim.id: claim.processes for claim in self.claims.values() if claim.processes}
        owners = Counter(pid for processes in tracked.values() for pid in processes)
        pids = tuple(pid for pid, count in owners.items() if count == 1)
        # Credit only allocations observed on both sides of the free-capacity reading.
        before = self._observe(pids)
        readings = self.read_ram(), self.read_vram()
        after = self._observe(pids)
        credits = {pid: tuple(int(min(left or 0, right or 0)) for left, right in zip(before[pid], after[pid]))
                   for pid in before.keys() & after.keys()}
        with self.lock:
            self.readings = readings
            for claim in self.claims.values():
                if claim.processes and tracked.get(claim.id) == claim.processes:
                    claim.observed = tuple(sum(credits.get(pid, (0, 0))[index] for pid in claim.processes)
                                           for index in (0, 1))
                else:
                    claim.observed = (0, 0)

    def _observe(self, pids):
        try:
            return self.read_usage(pids) if pids else {}
        except (OSError, RuntimeError, ValueError):
            return {}

    def _expire(self, now):
        with self.lock:
            for ident, claim in tuple(self.claims.items()):
                if now > claim.deadline:
                    if claim.state == "running":
                        claim.stop.set()
                    else:
                        del self.claims[ident]
            busy = self._busy()
            expired = {kind: offer for kind, (offer, deadline) in self.warm.items()
                       if deadline is not None and now > deadline and kind not in busy}
            self.evicting.update(expired)
            for kind in expired:
                del self.warm[kind]
            for offer, deadline in tuple(self.failed.items()):
                if now > deadline:
                    del self.failed[offer]
        for kind, offer in expired.items():
            try:
                self._unload(offer)
            finally:
                with self.lock:
                    self.evicting.discard(kind)

    def _busy(self):
        return (*self.evicting, *(claim.offer.kind for claim in self.claims.values()
                                  if claim.state in ("reserved", "running")))

    def _estimate(self, offer, *, reused=False):
        target = self.catalogue.targets.get(offer) if self.catalogue is not None else None
        host = target.ram_mib * MIB if target else 128 * MIB if reused else self.memory[offer.kind]
        gpu = target.vram_mib * MIB if target else 128 * MIB if reused else self.accelerator[offer.kind]
        reserve = (target.profile.gpu_reserve_mib if target and target.profile is not None else 256) * MIB
        return host, gpu if offer.backend != "cpu" else 0, reserve

    def _quarantine(self, offer):
        with self.lock:
            self.warm.pop(offer.kind, None)
            self.quarantined[offer.kind] = self._estimate(offer)[:2]

    def _unload(self, offer):
        try:
            self.models.unload(only=offer.kind)
        except Exception:
            self._quarantine(offer)
            return False
        return True

    def status(self, tts_editable=False, model_editable=(), *, include_completion=True):
        with self.lock:
            offers = tuple(offer for offer in self.offers if include_completion or offer.kind != "completion")
            busy = tuple(kind for kind in self._busy() if include_completion or kind != "completion")
            return NodeStatus(self.identity.ident, self.identity.name, offers,
                              tuple(offer for offer, _ in self.warm.values()), busy,
                              *self.readings, os.cpu_count(),
                              tuple(offer for offer in offers if offer in self.failed or offer.kind in self.quarantined),
                              self.tts.voices if self.tts else (), self.tts.defaults if self.tts else None,
                              bool(tts_editable and self.tts and self.tts.voices),
                              {kind: config.defaults for kind, config in self.model_settings.items()
                               if config.defaults is not None},
                              tuple(kind for kind in model_editable if kind in self.model_settings
                                    and self.model_settings[kind].offers),
                              self.catalogue.models if include_completion and self.catalogue is not None else (),
                              completion_stale=include_completion and self.completion_stale).encode()

    def save_defaults(self, kind, payload):
        config = self.tts if kind == "tts" else self.model_settings.get(kind)
        if config is None or node_id(payload["node"]) != self.identity.ident:
            raise ValueError("Invalid worker identity.")
        choice_type = TtsChoice if kind == "tts" else ModelChoice
        with self.lock:
            defaults = config.save(payload["revision"], choice_type.decode(payload["choice"]))
        return {"node": self.identity.ident, "defaults": asdict(defaults)}

    def reserve(self, payload):
        offer, options = Offer(**payload["offer"]), payload["options"]
        if not isinstance(options, dict):
            raise ValueError("The selected model is unavailable.")
        scope = Lineage(**payload["scope"])
        if any(not isinstance(item, str) or not 1 <= len(item) <= 128
               for item in (scope.workflow_id, scope.job_id, scope.turn_id)):
            raise ValueError("Missing work identity.")
        requested = payload.get("request_id")
        if requested is not None and (requested != scope.job_id or not re.fullmatch(r"[a-f0-9]{32}", requested)):
            raise ValueError("Invalid reservation identity.")
        selection = self.models.selection(offer, options)
        idle = options.get("idle_seconds", 45) if offer.kind == "stt" else 45 if offer.kind == "tts" else None
        if idle is not None and (type(idle) is not int or not 1 <= idle <= 3600):
            raise ValueError("Invalid worker idle limit.")
        with self.lock:
            existing = self.claims.get(requested)
            if existing is not None:
                if (existing.scope, existing.offer, existing.selection, existing.idle_seconds) != (
                        scope, offer, selection, idle):
                    raise ValueError("Reservation settings do not match.")
                return self._receipt(existing)
            if offer not in self.offers:
                raise ValueError("The selected model is unavailable.")
            if offer.kind in self.quarantined:
                raise ValueError(RELEASE_ERROR)
            if offer.kind == "completion" and self.completion_stale:
                raise Busy
            busy = self._busy()
            if (self.closing.is_set() or offer.kind in busy or len(self.claims) >= 32
                    or any(existing.scope == scope for existing in self.claims.values())):
                raise Busy
            ram, vram = self.readings
            reused = self.warm.get(offer.kind, (None, 0))[0] == offer
            host, required_gpu, gpu_reserve = self._estimate(offer, reused=reused)
            active = [claim for claim in self.claims.values() if claim.state in ("reserved", "running")]
            if offer.kind not in ("stt", "tts"):
                gpu_reserve = max(gpu_reserve, max((claim.voice_vram_reserve for claim in active), default=0))
            host_reserved = (sum(max(0, claim.reserved_ram - claim.observed[0]) for claim in active)
                             + sum(self.memory[kind] for kind in self.evicting)
                             + sum(cost[0] for cost in self.quarantined.values()))
            gpu_reserved = (sum(max(0, claim.reserved_vram - claim.observed[1]) for claim in active)
                            + sum(cost[1] for cost in self.quarantined.values()))
            if ((ram is not None and ram < host + host_reserved + 512 * MIB)
                    or required_gpu and (vram is None or vram < required_gpu + gpu_reserved + gpu_reserve)):
                raise Busy
            ident = requested or uuid4().hex
            self.claims[ident] = Claim(ident, scope, offer, selection, monotonic() + 30, idle, host, required_gpu,
                                       reused=reused, voice_vram_reserve=gpu_reserve if required_gpu else 0)
            return self._receipt(self.claims[ident])

    def submit(self, ident, payload):
        digest = sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).digest()
        with self.lock:
            claim = self.claims[ident]
            if claim.state != "reserved":
                if digest != claim.input_digest:
                    raise ValueError("Job input does not match the original submission.")
                return self._receipt(claim)
            limit = completion_job_seconds(payload) if claim.offer.kind == "completion" else 90
            claim.input_digest = digest
            claim.state, claim.deadline = "running", monotonic() + limit
            self.warm.pop(claim.offer.kind, None)
            try:
                Thread(target=self._execute, args=(claim, payload), name="node-model", daemon=False).start()
            except RuntimeError:
                claim.state, claim.deadline = "failed", monotonic() + 45
            return self._receipt(claim)

    def _execute(self, claim, payload):
        state, result = "failed", {}
        release_failed = False
        try:
            if not claim.stop.is_set():
                options = {"resident": lambda pids: self._resident(claim, pids)}
                if claim.offer.kind == "completion":
                    options["progress"] = lambda kind, value: self.report(claim, kind, value)
                result = self.models.execute(claim.offer, claim.selection, payload, claim.scope, claim.stop, **options)
                if not claim.stop.is_set() and len(json.dumps(result).encode()) <= MAX_REPLY // 2:
                    state = "completed"
                else:
                    result = {}
        except ModelCleanupError:
            release_failed = True
            self._quarantine(claim.offer)
        except VoiceError as exc:
            detail = str(exc)
            if detail.isprintable() and len(detail) <= 240:
                result = {"error": detail}
        except Exception:
            pass
        with self.lock:
            if state == "completed" and not claim.stop.is_set():
                until = None if claim.idle_seconds is None else monotonic() + claim.idle_seconds
                if claim.offer.kind != "completion":
                    self.warm[claim.offer.kind] = (claim.offer, until)
                self.failed.pop(claim.offer, None)
                claim.state, claim.result, claim.deadline = state, result, monotonic() + 45
                return
        self._resident(claim, ())
        try:
            keep_decision = (not release_failed and claim.offer.kind == "decision" and claim.stop.is_set()
                             and not self.closing.is_set() and self.models.decision_resident(claim.offer))
        except Exception:
            keep_decision = False
        if not keep_decision and not release_failed:
            release_failed = not self._unload(claim.offer)
        with self.lock:
            if keep_decision and not self.closing.is_set():
                self.warm[claim.offer.kind] = (claim.offer, None)
            if release_failed:
                state, result = "failed", {"error": RELEASE_ERROR}
            elif claim.stop.is_set():
                state = "cancelled"
            elif state == "failed":
                self.failed[claim.offer] = monotonic() + 60
            claim.state, claim.result = state, result if state in ("completed", "failed") else {}
            claim.deadline = monotonic() + 45

    def _resident(self, claim, pids):
        with self.lock:
            if not claim.reused and claim.state == "running" and claim.processes != pids:
                claim.processes = pids
                claim.observed = (0, 0)

    def _receipt(self, claim):
        receipt = {"id": claim.id, "node": self.identity.ident, "job": claim.scope.job_id,
                   "state": claim.state, "result": claim.result}
        if claim.offer.kind == "completion":
            receipt["progress"] = claim.progress.copy()
        return receipt

    def report(self, claim, kind, value):
        with self.lock:
            if not claim.stop.is_set():
                if kind in ("text", "thinking"):
                    value = claim.progress.get(kind, "") + value
                claim.progress[kind] = value

    def input_limit(self, ident):
        with self.lock:
            claim = self.claims.get(ident)
            return MAX_COMPLETION_INPUT if claim and claim.offer.kind == "completion" else MAX_INPUT

    def inspect(self, ident):
        with self.lock:
            return self._receipt(self.claims[ident])

    def cancel(self, ident):
        with self.lock:
            claim = self.claims[ident]
            claim.stop.set()
            if claim.state != "running":
                del self.claims[ident]
        return {}

    def close(self):
        self.closing.set()
        with self.lock:
            for claim in self.claims.values():
                claim.stop.set()
        try:
            self.models.unload()
        except Exception:
            pass


class Handler(BaseHTTPRequestHandler):
    def setup(self):
        self.request.settimeout(3)
        super().setup()

    def log_message(self, *_):
        pass

    def send_json(self, code, value):
        body = json.dumps(value, ensure_ascii=True).encode()
        try:
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)
        except OSError:
            pass

    def handle_request(self):
        if (self.client_address[0] not in self.server.clients or self.headers.get("Origin") is not None
                or not compare_digest(self.headers.get("Authorization", "").encode("latin-1"), self.server.authorization)):
            return self.send_json(403, {})
        worker = self.server.worker
        address = self.client_address[0]
        allowed = {kind for kind, clients in getattr(self.server, "settings_clients", {}).items() if address in clients}
        try:
            path = self.path
            if self.command == "GET" and path == API + "/status":
                return self.send_json(200, worker.status("tts" in allowed, tuple(kind for kind in MODEL_SETTINGS
                                                                                if kind in allowed),
                    include_completion=self.headers.get(COMPLETION_HEADER) == "1"))
            if self.command == "PUT" and path.startswith(API + "/") and path.endswith("-defaults"):
                kind = path.removeprefix(API + "/").removesuffix("-defaults")
                if kind not in CAPABILITIES:
                    return self.send_json(404, {})
                if kind not in allowed:
                    return self.send_json(403, {})
                return self.send_json(200, worker.save_defaults(kind, self.body()))
            prefix = API + "/jobs"
            if path == prefix and self.command == "POST":
                return self.send_json(200, worker.reserve(self.body()))
            if path.startswith(prefix + "/"):
                ident = path.removeprefix(prefix + "/")
                if self.command == "POST":
                    return self.send_json(200, worker.submit(ident, self.body(worker.input_limit(ident))))
                if self.command == "GET":
                    return self.send_json(200, worker.inspect(ident))
                if self.command == "DELETE":
                    return self.send_json(200, worker.cancel(ident))
        except Busy:
            return self.send_json(409, {})
        except (KeyError, ValueError, TypeError, RecursionError, OSError, VoiceError):
            return self.send_json(400 if self.command in ("POST", "PUT") else 404, {})
        self.send_json(404, {})

    def body(self, limit=MAX_INPUT):
        size = int(self.headers.get("Content-Length", "0"))
        if not 0 < size <= limit or self.headers.get_content_type() != "application/json":
            raise ValueError("Invalid request envelope.")
        return json.loads(self.rfile.read(size))

    do_GET = do_POST = do_DELETE = do_PUT = handle_request


def serve(bind, port, clients, token, worker, *, settings_clients=None):
    with ThreadingHTTPServer((bind, port), Handler) as server:
        server.worker, server.clients = worker, set(clients)
        server.authorization = ("Bearer " + token).encode("ascii")
        server.settings_clients = settings_clients or {}
        worker.start()
        print(f"Voice Harness worker {worker.identity.name} on {bind}:{port}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            worker.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--assets", type=Path, required=True)
    parser.add_argument("--bind", type=private_address, required=True)
    parser.add_argument("--client", type=private_address, action="append", required=True)
    parser.add_argument("--tts-settings-client", type=private_address, action="append", default=[])
    parser.add_argument("--sst-settings-client", type=private_address, action="append", default=[])
    parser.add_argument("--jevos-settings-client", type=private_address, action="append", default=[])
    parser.add_argument("--token-file", type=Path, required=True)
    parser.add_argument("--cuda-python", type=Path)
    parser.add_argument("--stt-vulkan-device", default=DEVICE)
    parser.add_argument("--port", type=int, default=PORT)
    parser.add_argument("--capability", choices=CAPABILITIES, action="append", required=True)
    args = parser.parse_args()
    grants = {"tts": set(args.tts_settings_client), "stt": set(args.sst_settings_client),
              "decision": set(args.jevos_settings_client)}
    if not set().union(*grants.values()).issubset(args.client):
        parser.error("Settings editors must also be approved clients.")
    if not 1024 <= args.port <= 65535:
        parser.error("Use a worker port between 1024 and 65535.")
    if not re.fullmatch(r"Vulkan\d+", args.stt_vulkan_device):
        parser.error("Choose an installed SST Vulkan device such as Vulkan0.")
    if args.bind != "127.0.0.1":
        binary = tailscale_binary()
        nodes = read_presence(binary) if binary else None
        if not nodes or args.bind not in (nodes[0][1].get("TailscaleIPs") or []):
            parser.error("Bind the worker to this machine's active Tailscale address.")
    elif args.client != ["127.0.0.1"]:
        parser.error("A loopback worker accepts loopback clients.")
    token = args.token_file.read_text("utf-8-sig").strip()
    if not valid_token(token):
        parser.error("The worker key must be 64 lowercase hexadecimal characters.")
    settings = Settings(args.root.resolve(), args.assets.resolve())
    if args.cuda_python is not None:
        if not args.cuda_python.is_absolute() or not args.cuda_python.is_file():
            parser.error("Use the full path to the installed Python for the CUDA worker.")
        settings.synthesis = replace(settings.synthesis, cuda_python=args.cuda_python)
    directory = settings.assets / "archive-models/jevos-v5-openvino-int8-v1"
    completion = CompletionRuntime(settings.local) if "completion" in args.capability else None
    offers = tuple(item for item in inventory(settings, directory) if item.kind in args.capability)
    ident = identity(settings.local)
    voices = tts_catalogue(offers, VoiceLibrary(settings.pocket))
    tts = TtsConfiguration(settings.local / "worker-tts.json", voices)
    initial = {"stt": stt_offer(CallInput()), "decision": decision_offer("cpu")}
    model_settings = {
        kind: WorkerConfiguration(settings.local / f"worker-{kind}.json",
                                  tuple(ModelChoice(offer, CallInput().threads if kind == "stt" else None)
                                        for offer in offers if offer.kind == kind), preferred, ModelDefaults)
        for kind, preferred in initial.items() if kind in args.capability
    }
    worker = Worker(ident, offers, NativeModels(settings, directory, args.stt_vulkan_device, completion=completion),
                    tts=tts, model_settings=model_settings)
    serve(args.bind, args.port, args.client, token, worker, settings_clients=grants)


if __name__ == "__main__":
    main()
