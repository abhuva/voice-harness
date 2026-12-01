"""Bounded requests between approved Voice Harness nodes."""

import ipaddress
from http.client import HTTPConnection, HTTPException, HTTPResponse
from io import BufferedReader, RawIOBase
import json
import re
from select import select
from socket import SHUT_RDWR
from dataclasses import dataclass, asdict, field
from threading import Event, Thread
from time import monotonic
from urllib.parse import urlsplit
from uuid import UUID

from .contracts import VoiceError
from .presets import SynthesisSettings


CAPABILITIES = ("stt", "tts", "decision", "completion")
MODEL_SETTINGS = ("stt", "decision")
LABELS = {"stt": "SST", "tts": "TTS", "decision": "Jevos", "completion": "Text completion"}
PORT = 18771
API = "/node/v1"
COMPLETION_HEADER = "X-Voice-Harness-Completion"
MONITOR_HEADER = "X-Voice-Harness-Monitor"
RECENT_OBSERVED_SPANS = 80
MAX_WORKER_CLAIMS = 32
MAX_OBSERVED_SPANS = RECENT_OBSERVED_SPANS + MAX_WORKER_CLAIMS
MAX_INPUT = 768 * 1024
MAX_COMPLETION_INPUT = 8 * 1024 * 1024
MAX_REPLY = 16 * 1024 * 1024
TAILNET = ipaddress.ip_network("100.64.0.0/10")


class WorkerUnavailable(VoiceError):
    pass


class WorkerTransportError(WorkerUnavailable):
    """A lost or temporarily unavailable HTTP exchange."""


class WorkerBusy(WorkerUnavailable):
    pass


class WorkerResponseStream(RawIOBase):
    def __init__(self, wire, check):
        super().__init__()
        self.wire = wire.dup()
        self.check = check

    def makefile(self, _mode):
        return BufferedReader(self)

    def readable(self):
        return True

    def readinto(self, data):
        while True:
            self.check()
            ready, _, _ = select((self.wire,), (), (), 0.05)
            if ready:
                self.check()
                return self.wire.recv_into(data)

    def close(self):
        if not self.closed:
            self.wire.close()
        super().close()


def retry_worker(action, stop, *, deadline=None, retry=(WorkerTransportError,), on_retry=None):
    """Give an idempotent exchange time to recover, or stop when its job is cancelled."""
    expires = monotonic() + 12
    if deadline is not None:
        expires = min(expires, deadline)
    interval, delay = Event(), 0.15
    reported = False
    while not stop.is_set():
        if monotonic() >= expires:
            raise WorkerTransportError("The worker exchange exceeded its deadline.")
        try:
            return action(stop=stop, deadline=expires)
        except retry:
            if stop.is_set():
                return None
            remaining = expires - monotonic()
            if remaining <= 0:
                raise
            if not reported and on_retry is not None:
                on_retry()
                reported = True
            until = monotonic() + min(remaining, delay)
            while not stop.is_set() and monotonic() < until:
                interval.wait(max(0, min(0.1, until - monotonic())))
            delay = min(1, delay * 2)
    return None


def private_address(value):
    address = ipaddress.IPv4Address(value)
    if address != ipaddress.IPv4Address("127.0.0.1") and address not in TAILNET:
        raise ValueError("Use a Tailscale IPv4 address or 127.0.0.1.")
    return str(address)


def worker_origin(value):
    url = urlsplit(value)
    if (url.scheme != "http" or url.username is not None or url.path not in ("", "/")
            or url.query or url.fragment or not url.port):
        raise ValueError("Use a private worker URL with a port.")
    return f"http://{private_address(url.hostname)}:{url.port}"


def node_id(value):
    return str(UUID(value))


def valid_token(value):
    return isinstance(value, str) and re.fullmatch(r"[a-f0-9]{64}", value) is not None


@dataclass(frozen=True)
class Offer:
    kind: str
    model: str
    backend: str
    preset: str = ""
    voice_version: str = ""

    def __post_init__(self):
        if (self.kind not in CAPABILITIES or self.backend not in ("cpu", "cuda", "vulkan")
                or not isinstance(self.model, str) or not 1 <= len(self.model) <= 80
                or not isinstance(self.preset, str) or len(self.preset) > 80
                or not isinstance(self.voice_version, str) or len(self.voice_version) > 128):
            raise ValueError("Invalid worker model identity.")


@dataclass(frozen=True)
class TtsChoice:
    offer: Offer
    temperature: float = 0.3

    def __post_init__(self):
        if (self.offer.kind != "tts" or type(self.temperature) not in (int, float)
                or not 0 <= self.temperature <= 1):
            raise ValueError("Invalid TTS selection.")

    @classmethod
    def decode(cls, value):
        return cls(Offer(**value["offer"]), value["temperature"])

    @property
    def synthesis(self):
        return SynthesisSettings(self.offer.model, self.offer.preset, self.temperature, self.offer.backend)


@dataclass(frozen=True)
class TtsVoice:
    choice: TtsChoice
    label: str

    @classmethod
    def decode(cls, value):
        label = value["label"]
        if not isinstance(label, str) or not label.isprintable() or not 1 <= len(label) <= 100:
            raise ValueError("Invalid voice label.")
        return cls(TtsChoice.decode(value["choice"]), label)


@dataclass(frozen=True)
class TtsDefaults:
    revision: int
    choice: TtsChoice

    @classmethod
    def decode(cls, value):
        revision = value["revision"]
        if type(revision) is not int or revision < 0:
            raise ValueError("Invalid TTS defaults revision.")
        return cls(revision, TtsChoice.decode(value["choice"]))


@dataclass(frozen=True)
class ModelChoice:
    offer: Offer
    threads: int | None = None

    def __post_init__(self):
        if (self.offer.kind not in MODEL_SETTINGS or self.offer.backend not in ("cpu", "vulkan")
                or self.offer.preset or self.offer.voice_version
                or (self.offer.kind == "stt" and (type(self.threads) is not int or not 1 <= self.threads <= 16))
                or (self.offer.kind == "decision" and self.threads is not None)):
            raise ValueError("Invalid model settings.")

    @classmethod
    def decode(cls, value):
        return cls(Offer(**value["offer"]), value.get("threads"))


@dataclass(frozen=True)
class ModelDefaults:
    revision: int
    choice: ModelChoice

    @classmethod
    def decode(cls, value):
        revision = value["revision"]
        if type(revision) is not int or revision < 0:
            raise ValueError("Invalid model defaults revision.")
        return cls(revision, ModelChoice.decode(value["choice"]))


@dataclass(frozen=True)
class DiscoveredModel:
    model: str
    backend: str = ""
    source: str = "file"
    reason: str = ""
    capabilities: tuple[str, ...] = ()
    ram_mib: int = 0
    vram_mib: int = 0
    gpu_reserve_mib: int = 0
    busy: bool = False

    def __post_init__(self):
        if (not isinstance(self.model, str) or not 1 <= len(self.model) <= 160 or not self.model.isprintable()
                or self.backend not in ("", "cpu", "cuda", "vulkan") or self.source not in ("file", "server")
                or not isinstance(self.reason, str) or len(self.reason) > 160
                or (self.reason and not self.reason.isprintable())
                or any(kind not in ("completion", "review") for kind in self.capabilities)
                or type(self.busy) is not bool or any(type(value) is not int or not 0 <= value <= 262144
                                                     for value in (self.ram_mib, self.vram_mib, self.gpu_reserve_mib))):
            raise ValueError("Invalid discovered model.")

    @classmethod
    def decode(cls, value):
        return cls(**{**value, "capabilities": tuple(value["capabilities"])})


@dataclass(frozen=True)
class NodeStatus:
    ident: str
    name: str
    offers: tuple[Offer, ...]
    warm: tuple[Offer, ...]
    busy: tuple[str, ...]
    ram: int | None
    vram: int | None
    cpus: int | None
    failed: tuple[Offer, ...] = ()
    tts_voices: tuple[TtsVoice, ...] = ()
    tts_defaults: TtsDefaults | None = None
    tts_editable: bool = False
    model_defaults: dict[str, ModelDefaults] = field(default_factory=dict)
    model_editable: tuple[str, ...] = ()
    discovered: tuple[DiscoveredModel, ...] = ()
    completion_stale: bool = False
    observation: dict | None = None

    @classmethod
    def decode(cls, value):
        if value["version"] != 1:
            raise ValueError("Unsupported worker protocol.")
        name, busy = value["name"], tuple(value["busy"])
        readings = tuple(value[key] for key in ("ram", "vram", "cpus"))
        if (not isinstance(name, str) or not name.isprintable() or not 1 <= len(name) <= 100
                or any(kind not in CAPABILITIES for kind in busy)
                or any(item is not None and (type(item) is not int or item < 0) for item in readings)):
            raise ValueError("Invalid worker status.")
        offers, warm = (tuple(Offer(**item) for item in value[key]) for key in ("offers", "warm"))
        failed = tuple(Offer(**item) for item in value.get("failed", ()))
        if (len(offers) > 1000 or len(warm) > len(CAPABILITIES) or len(failed) > len(offers)
                or any(item not in offers for item in (*warm, *failed))):
            raise ValueError("Invalid worker offers.")
        voices = tuple(TtsVoice.decode(item) for item in value.get("tts_voices", ()))
        defaults = value.get("tts_defaults")
        editable = value.get("tts_editable", False)
        if (len(voices) > len(offers) or any(voice.choice.offer not in offers for voice in voices)
                or type(editable) is not bool):
            raise ValueError("Invalid worker TTS catalogue.")
        model_defaults = {kind: ModelDefaults.decode(item) for kind, item in value.get("model_defaults", {}).items()}
        model_editable = tuple(value.get("model_editable", ()))
        if (any(kind not in MODEL_SETTINGS or item.choice.offer.kind != kind for kind, item in model_defaults.items())
                or any(kind not in model_defaults for kind in model_editable)):
            raise ValueError("Invalid worker model settings.")
        discovered = value.get("discovered", ())
        completion_stale = value.get("completion_stale", False)
        if (not isinstance(discovered, (list, tuple)) or len(discovered) > 128
                or type(completion_stale) is not bool):
            raise ValueError("Invalid discovery inventory.")
        try:
            observation = decode_observation(value.get("observation"))
        except (ValueError, KeyError, TypeError):
            observation = None
        return cls(node_id(value["ident"]), name, offers, warm, busy, *readings, failed,
                   voices, TtsDefaults.decode(defaults) if defaults is not None else None, editable,
                   model_defaults, model_editable, tuple(DiscoveredModel.decode(item) for item in discovered),
                   completion_stale, observation)

    def encode(self):
        value = {"version": 1, **asdict(self)}
        if not self.completion_stale:
            del value["completion_stale"]
        if self.observation is None:
            del value["observation"]
        return value


def decode_observation(value):
    if value is None or value["version"] != 1:
        return None

    def label(text):
        return isinstance(text, str) and len(text) <= 256

    def number(item, maximum):
        return type(item) in (float, int) and 0 <= item <= maximum

    def units(item):
        return item is None or type(item) is int and 0 <= item <= 2**40

    sample, spans = value["resources"], value["activity"]
    if sample is not None:
        cpu, gpus = sample["cpu"], sample["gpus"]
        if (not number(sample["at"], 10**11) or not label(cpu["name"])
                or not units(cpu["cores"]) or cpu["used"] is not None and not number(cpu["used"], 100)
                or not isinstance(gpus, list) or len(gpus) > 32):
            raise ValueError("Invalid host sample.")
        for gpu in gpus:
            if (not label(gpu["name"]) or gpu["used"] is not None and not number(gpu["used"], 100)
                    or not units(gpu["vram_available"]) or not units(gpu["vram_total"])
                    or type(gpu.get("stale", False)) is not bool):
                raise ValueError("Invalid GPU sample.")
    if not isinstance(spans, list) or len(spans) > MAX_OBSERVED_SPANS:
        raise ValueError("Invalid activity history.")
    for span in spans:
        if (not all(label(span[key]) for key in ("id", "module", "stage", "outcome", "job", "workflow", "turn", "model"))
                or not number(span["start"], 10**11)
                or span["end"] is not None and not number(span["end"], 10**11)):
            raise ValueError("Invalid activity stage.")
    return {"version": 1, "resources": sample, "activity": spans}


class NodeClient:
    def __init__(self, url, token, ident, *, name="approved worker"):
        self.url, self.ident = worker_origin(url), node_id(ident)
        origin = urlsplit(self.url)
        self._address = origin.hostname, origin.port
        self.name = name
        if not valid_token(token):
            raise ValueError("Invalid worker key.")
        self._token = token

    def request(self, method, path, payload=None, *, timeout=2, stop=None, deadline=None, monitoring=False):
        end = monotonic() + timeout
        if deadline is not None:
            end = min(end, deadline)

        def check():
            if stop is not None and stop.is_set():
                raise WorkerTransportError("The worker exchange was cancelled.")
            if monotonic() >= end:
                raise WorkerTransportError("The worker exchange exceeded its deadline.")

        data = json.dumps(payload).encode() if payload is not None else None
        check()
        connection = HTTPConnection(*self._address, timeout=max(0.001, min(1, end - monotonic())))
        connection.response_class = lambda wire, **options: HTTPResponse(WorkerResponseStream(wire, check), **options)
        done = Event()
        watcher = None
        wire = None
        try:
            connection.connect()
            connection.sock.settimeout(max(0.001, end - monotonic()))
            # HTTPConnection relinquishes its socket on a connection-close response.
            wire = connection.sock.dup()

            def interrupt():
                while not done.wait(max(0, min(0.05, end - monotonic()))):
                    if (stop is not None and stop.is_set()) or monotonic() >= end:
                        try:
                            wire.shutdown(SHUT_RDWR)
                        except OSError:
                            pass
                        return

            watcher = Thread(target=interrupt, name="worker-exchange", daemon=True)
            watcher.start()
            check()
            headers = {"Authorization": "Bearer " + self._token, COMPLETION_HEADER: "1",
                       "Content-Type": "application/json"}
            if monitoring:
                headers[MONITOR_HEADER] = "1"
            connection.request(method, API + path, data, headers)
            with connection.getresponse() as reply:
                check()
                self._check_status(reply.status, path)
                body = bytearray()
                while chunk := reply.read1(32768):
                    check()
                    body.extend(chunk)
                    if len(body) > MAX_REPLY:
                        raise VoiceError("The worker reply exceeded its size limit.")
                check()
                if reply.length:
                    raise WorkerTransportError("The worker network connection was interrupted.")
                result = json.loads(body)
                if not isinstance(result, dict):
                    raise ValueError
                return result
        except (HTTPException, OSError):
            check()
            raise WorkerTransportError("The worker network connection was interrupted.") from None
        except ValueError:
            raise VoiceError("The worker returned an invalid response.") from None
        finally:
            done.set()
            if watcher is not None and watcher.ident is not None:
                watcher.join()
            if wire is not None:
                wire.close()
            connection.close()

    @staticmethod
    def _check_status(code, path):
        if code == 409:
            if path.endswith("-defaults"):
                raise VoiceError("Worker defaults changed. Reload them before saving.")
            raise WorkerBusy("Worker is busy or has insufficient capacity.")
        if code == 403 and path.endswith("-defaults"):
            raise VoiceError("This client cannot edit the worker's defaults.")
        if code == 404:
            raise WorkerUnavailable("Worker job expired or is unavailable.")
        if code in (400, 422):
            raise VoiceError("The worker rejected the requested model or input.")
        if code in (408, 429, 502, 503, 504):
            raise WorkerTransportError(f"Temporary worker response (HTTP {code}).")
        if code != 200:
            raise WorkerUnavailable(f"Worker request failed (HTTP {code}).")

    def status(self, **limits):
        try:
            result = NodeStatus.decode(self.request("GET", "/status", **limits))
        except (KeyError, ValueError, TypeError, AttributeError):
            raise WorkerUnavailable("The worker returned incompatible capabilities.") from None
        if result.ident != self.ident:
            raise WorkerUnavailable("The worker identity does not match the approved node.")
        return result

    def save_tts_defaults(self, revision, choice):
        return self._save_defaults("tts", revision, choice, TtsDefaults)

    def save_model_defaults(self, kind, revision, choice):
        if kind not in MODEL_SETTINGS or choice.offer.kind != kind:
            raise ValueError("Invalid capability for model settings.")
        return self._save_defaults(kind, revision, choice, ModelDefaults)

    def _save_defaults(self, kind, revision, choice, defaults_type):
        result = self.request("PUT", f"/{kind}-defaults", {
            "node": self.ident, "revision": revision, "choice": asdict(choice),
        })
        try:
            if node_id(result["node"]) != self.ident:
                raise ValueError
            defaults = defaults_type.decode(result["defaults"])
            if defaults.choice.offer.kind != kind:
                raise ValueError
            return defaults
        except (KeyError, ValueError, TypeError, AttributeError):
            raise WorkerUnavailable("Could not confirm the worker saved its defaults. Reload to check.") from None
