"""Bounded requests between approved Voice Harness nodes."""

import ipaddress
import json
import re
from dataclasses import dataclass, asdict, field
from threading import Event
from time import monotonic
from urllib.parse import urlsplit
from uuid import UUID

import requests

from .contracts import VoiceError
from .presets import SynthesisSettings


CAPABILITIES = ("stt", "tts", "decision", "completion")
MODEL_SETTINGS = ("stt", "decision")
LABELS = {"stt": "SST", "tts": "TTS", "decision": "Jevos", "completion": "Text completion"}
PORT = 18771
API = "/node/v1"
COMPLETION_HEADER = "X-Voice-Harness-Completion"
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


def retry_worker(action, stop, *, deadline=None, retry=(WorkerTransportError,), on_retry=None):
    """Give an idempotent exchange time to recover, or stop when its job is cancelled."""
    expires = monotonic() + 12
    if deadline is not None:
        expires = min(expires, deadline)
    interval, delay = Event(), 0.15
    reported = False
    while not stop.is_set():
        try:
            return action()
        except retry:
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
        return cls(node_id(value["ident"]), name, offers, warm, busy, *readings, failed,
                   voices, TtsDefaults.decode(defaults) if defaults is not None else None, editable,
                   model_defaults, model_editable, tuple(DiscoveredModel.decode(item) for item in discovered),
                   completion_stale)

    def encode(self):
        value = {"version": 1, **asdict(self)}
        if not self.completion_stale:
            del value["completion_stale"]
        return value


class NodeClient:
    def __init__(self, url, token, ident, *, name="approved worker"):
        self.url, self.ident = worker_origin(url), node_id(ident)
        self.name = name
        if not valid_token(token):
            raise ValueError("Invalid worker key.")
        self._token = token

    def request(self, method, path, payload=None, *, timeout=2):
        with requests.Session() as session:
            session.trust_env = False
            try:
                with session.request(method, self.url + API + path, json=payload,
                                     headers={"Authorization": "Bearer " + self._token, COMPLETION_HEADER: "1"},
                                     timeout=(min(timeout, 1), timeout), allow_redirects=False, stream=True) as reply:
                    if reply.status_code == 409:
                        if path.endswith("-defaults"):
                            raise VoiceError("Worker defaults changed. Reload them before saving.")
                        raise WorkerBusy("Worker is busy or has insufficient capacity.")
                    if reply.status_code == 403 and path.endswith("-defaults"):
                        raise VoiceError("This client cannot edit the worker's defaults.")
                    if reply.status_code == 404:
                        raise WorkerUnavailable("Worker job expired or is unavailable.")
                    if reply.status_code in (400, 422):
                        raise VoiceError("The worker rejected the requested model or input.")
                    if reply.status_code in (408, 429, 502, 503, 504):
                        raise WorkerTransportError(f"Temporary worker response (HTTP {reply.status_code}).")
                    if reply.status_code != 200:
                        raise WorkerUnavailable(f"Worker request failed (HTTP {reply.status_code}).")
                    body = bytearray()
                    for chunk in reply.iter_content(32768):
                        body.extend(chunk)
                        if len(body) > MAX_REPLY:
                            raise VoiceError("The worker reply exceeded its size limit.")
                    result = json.loads(body)
                    if not isinstance(result, dict):
                        raise ValueError
                    return result
            except requests.ConnectTimeout:
                raise WorkerTransportError("Connection to the worker timed out.") from None
            except requests.Timeout:
                raise WorkerTransportError("Timed out waiting for the worker response.") from None
            except (requests.RequestException, OSError):
                raise WorkerTransportError("The worker network connection was interrupted.") from None
            except ValueError:
                raise VoiceError("The worker returned an invalid response.") from None

    def status(self):
        try:
            result = NodeStatus.decode(self.request("GET", "/status"))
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
