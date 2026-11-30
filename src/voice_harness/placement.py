"""Discover approved workers and select a location for each capability."""

from concurrent.futures import ThreadPoolExecutor, wait
from dataclasses import dataclass
import json
import os
from threading import Lock
from time import monotonic, sleep
from urllib.parse import urlsplit
from uuid import uuid4

from .admission import available_memory
from .contracts import VoiceError
from .hardware import available_nvidia_vram
from .node_inventory import identity, inventory, tts_catalogue, tts_offer
from .node_protocol import (
    CAPABILITIES, LABELS, NodeClient, NodeStatus, Offer, TtsChoice, TtsVoice,
    WorkerTransportError, WorkerUnavailable, node_id, retry_worker,
)
from .presets import SILENCIO_VOICES, VoiceLibrary
from .settings import WORKER_DEFAULT
from .tailnet import read_presence, tailscale_binary


LOCAL = "local"
AUTO = "auto"
LEGACY_OFFICE = "office"


@dataclass(frozen=True)
class Peer:
    name: str
    client: NodeClient
    capabilities: tuple[str, ...]


@dataclass(frozen=True)
class Candidate:
    name: str
    status: NodeStatus | None = None
    client: NodeClient | None = None
    latency: float = 0.0
    verified_at: float = 0.0
    missed_probes: int = 0
    probe_error: str = ""


def read_peers(path):
    try:
        values = json.loads(path.read_text("utf-8-sig"))
        if not isinstance(values, list) or len(values) > 8:
            raise ValueError
        peers = {}
        for row in values:
            name, allowed = row["name"], tuple(row["capabilities"])
            if (not isinstance(name, str) or not name.isprintable() or not 1 <= len(name) <= 80
                    or not allowed or any(item not in CAPABILITIES for item in allowed)):
                raise ValueError
            client = NodeClient(row["url"], row["key"], row["id"], name=name)
            if client.ident in peers:
                raise ValueError
            peers[client.ident] = Peer(name, client, allowed)
        return peers, ""
    except FileNotFoundError:
        return {}, ""
    except (OSError, ValueError, AttributeError, TypeError, KeyError):
        return {}, "Could not read the approved worker list."


def apply_capability_grants(path, peers):
    try:
        grants = json.loads(path.read_text("utf-8-sig"))
        if not isinstance(grants, dict) or len(grants) > 8:
            raise ValueError
        updated = peers.copy()
        for ident, allowed in grants.items():
            ident = node_id(ident)
            if not isinstance(allowed, list) or any(kind not in CAPABILITIES for kind in allowed):
                raise ValueError
            if ident in peers:
                peer = peers[ident]
                updated[ident] = Peer(peer.name, peer.client, tuple(dict.fromkeys((*peer.capabilities, *allowed))))
        return updated, ""
    except FileNotFoundError:
        return peers, ""
    except (OSError, TypeError, ValueError):
        return peers, "Could not read the additional worker capability grants."


class Placement:
    def __init__(self, settings, decision_directory, *, models=None, legacy_office=False, completion=None):
        self.settings = settings
        self.identity = identity(settings.local)
        self.directory = decision_directory
        self.models = models
        self.completion = completion
        self.path = settings.local / "placement.json"
        self.peers, self.error = read_peers(settings.local / "node-peers.json")
        self.peers, grant_error = apply_capability_grants(settings.local / "node-capabilities.json", self.peers)
        self.error = self.error or grant_error
        self.routes = {kind: LOCAL for kind in CAPABILITIES}
        if legacy_office:
            self.routes["decision"] = next(
                (ident for ident, peer in self.peers.items()
                 if peer.name.casefold() == "office pc" and "decision" in peer.capabilities), LEGACY_OFFICE)
        try:
            values = json.loads(self.path.read_text("utf-8-sig"))
            if isinstance(values, dict) and set(values) == set(CAPABILITIES) - {"completion"}:
                values["completion"] = LOCAL
            if set(values) != set(CAPABILITIES) or any(not isinstance(item, str) or not item for item in values.values()):
                raise ValueError
            self.routes = values
        except FileNotFoundError:
            pass
        except (OSError, ValueError, TypeError, AttributeError):
            self.error = "Could not read saved model placement. Review Routing before starting work."
            self.routes = {kind: "" for kind in CAPABILITIES}
        self._lock = Lock()
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="worker-discovery")
        self._probes = ThreadPoolExecutor(max_workers=8, thread_name_prefix="worker-probe")
        self._pending = None
        self._current = None
        self.discovery_error = ""
        self._retry_at = 0.0
        self._closed = False

    def save(self, routes):
        if set(routes) == set(CAPABILITIES) - {"completion"}:
            routes = {**routes, "completion": self.routes["completion"]}
        if set(routes) != set(CAPABILITIES):
            raise VoiceError("Choose a placement for each capability.")
        for kind, target in routes.items():
            if target in (LOCAL, AUTO):
                continue
            if target == self.routes[kind] and (target == LEGACY_OFFICE or target in self.peers):
                continue
            if target not in self.peers or kind not in self.peers[target].capabilities:
                raise VoiceError(f"Choose an approved {LABELS[kind]} node.")
        tmp = self.path.with_name(f".placement-{uuid4().hex}.tmp")
        try:
            tmp.write_text(json.dumps(routes, indent=2), encoding="utf-8")
            tmp.replace(self.path)
            self.routes = dict(routes)
            if self.error.startswith("Could not read saved"):
                self.error = ""
        finally:
            tmp.unlink(missing_ok=True)

    def route_options(self, kind):
        return ((LOCAL, "This machine"), (AUTO, "Automatic"),
                *((ident, peer.name) for ident, peer in self.peers.items()
                  if ident != self.identity.ident and kind in peer.capabilities))

    def refresh(self):
        with self._lock:
            if self._closed:
                return
            if self._pending is not None and not self._pending.done():
                return
            if self._pending is not None:
                finished, self._pending = self._pending, None
                try:
                    self._current = finished.result()
                except Exception:
                    self.discovery_error = "Could not refresh model placement. Retrying discovery."
                    self._retry_at = monotonic() + 1
                else:
                    self.discovery_error = ""
                    self._retry_at = 0.0
            now = monotonic()
            if now >= self._retry_at and (self.discovery_error or self._current is None
                                          or now - self._current[0] >= 4):
                last = self._current[1] if self._current else {}
                self._pending = self._executor.submit(self._read, last)

    def snapshot(self):
        self.refresh()
        with self._lock:
            return self._current[1] if self._current is not None else {}

    def worker_rows(self):
        rows = self.snapshot()
        result = []
        for ident, peer in self.peers.items():
            row = rows.get(ident)
            status = row.status if row else None
            available = {offer.kind for offer in status.offers if offer not in status.failed} if status else set()
            if status and status.completion_stale:
                available.discard("completion")
            details = " · ".join(
                f"{LABELS[kind]} {'busy' if kind in status.busy else 'available' if kind in available else 'unavailable'}"
                for kind in peer.capabilities
            ) if status else (row.probe_error if row and row.probe_error else "Worker unreachable")
            if status and row.missed_probes:
                details += " · retrying worker check"
            result.append((urlsplit(peer.client.url).hostname, peer.name,
                           "Worker reachable" if status else "Unreachable", details))
        return tuple(result)

    def _read(self, last):
        try:
            local = inventory(self.settings, self.directory)
        except (OSError, ValueError, VoiceError):
            local = ()
        catalogue, discovered, completion_stale = None, (), False
        if self.completion is not None:
            try:
                catalogue = self.completion.refresh()
            except Exception:
                completion_stale = True
                previous = last.get(LOCAL)
                if previous is not None and previous.status is not None:
                    local = (*local, *(offer for offer in previous.status.offers if offer.kind == "completion"))
                    discovered = previous.status.discovered
        if catalogue is not None:
            local = (*local, *catalogue.targets)
            discovered = catalogue.models
        warm = ()
        if self.models is not None:
            live = {key.kind: key for key, state, _ in self.models.snapshot() if state in ("Warm", "In use")}
            warm = tuple(item for item in local if item.kind in live and
                         live[item.kind].configuration[-1] == item.backend and
                         (item.kind == "decision" or live[item.kind].configuration[1] == item.model)
                         and (item.kind != "tts" or live[item.kind].configuration[2] == item.preset))
        library = VoiceLibrary(self.settings.pocket)
        rows = {LOCAL: Candidate(self.identity.name, NodeStatus(
            self.identity.ident, self.identity.name, local, warm, (), available_memory(), available_nvidia_vram(),
            os.cpu_count(), tts_voices=tts_catalogue(local, library),
            discovered=discovered, completion_stale=completion_stale,
        ))}
        peers_on_tailnet = None
        if any(urlsplit(peer.client.url).hostname != "127.0.0.1" for peer in self.peers.values()):
            binary = tailscale_binary()
            nodes = read_presence(binary) if binary else None
            if nodes is not None:
                peers_on_tailnet = {address for is_local, entry in nodes if not is_local
                                    for address in entry.get("TailscaleIPs") or ()}
        probes = {ident: self._probes.submit(self._probe, peer, last.get(ident), peers_on_tailnet)
                  for ident, peer in self.peers.items()}
        done, _ = wait(probes.values(), timeout=3)
        for ident, probe in probes.items():
            if probe in done:
                rows[ident] = probe.result()
            else:
                probe.cancel()
                rows[ident] = self._probe_failure(self.peers[ident], last.get(ident), "Worker status timed out.")
        return monotonic(), rows

    @staticmethod
    def _probe(peer, previous, peers_on_tailnet):
        started = monotonic()
        address = urlsplit(peer.client.url).hostname
        try:
            if address != "127.0.0.1":
                if peers_on_tailnet is None:
                    raise WorkerTransportError("Tailscale status is temporarily unavailable.")
                if address not in peers_on_tailnet:
                    raise WorkerUnavailable("Worker address is absent from this tailnet.")
            status = peer.client.status()
        except WorkerTransportError as exc:
            return Placement._probe_failure(peer, previous, str(exc))
        except VoiceError as exc:
            return Candidate(peer.name, client=peer.client, probe_error=str(exc))
        return Candidate(peer.name, status, peer.client, monotonic() - started, monotonic())

    @staticmethod
    def _probe_failure(peer, previous, error):
        if (previous is not None and previous.status is not None and previous.missed_probes < 2
                and monotonic() - previous.verified_at < 15):
            return Candidate(peer.name, previous.status, peer.client, previous.latency, previous.verified_at,
                             previous.missed_probes + 1, error)
        return Candidate(peer.name, client=peer.client, probe_error=error)

    @staticmethod
    def _worker_status(row, kind, stop):
        try:
            return retry_worker(row.client.status, stop)
        except VoiceError as exc:
            raise type(exc)(f"{LABELS[kind]} on {row.name} · reading worker defaults. {exc}") from None

    def _ready_rows(self, stop, wait_for_fresh):
        rows = self.snapshot()
        deadline = monotonic() + 12
        while wait_for_fresh and not stop.is_set() and monotonic() < deadline:
            with self._lock:
                if self._closed or (self._current is not None and monotonic() - self._current[0] < 5):
                    break
            sleep(0.05)
            rows = self.snapshot()
        return rows

    def tts_snapshot(self, target):
        rows = self.snapshot()
        if target != AUTO:
            peer = self.peers.get(target)
            if peer is None or "tts" not in peer.capabilities:
                return (), None
            row = rows.get(target)
            status = row.status if row else None
            return self._tts_voices(status), status
        voices = {}
        for ident, row in rows.items():
            if ident == LOCAL or "tts" in self.peers[ident].capabilities:
                for item in self._tts_voices(row.status):
                    voices.setdefault(item.choice.offer, item)
        return tuple(voices.values()), None

    def model_snapshot(self, target, kind):
        rows = self.snapshot()
        if target == AUTO:
            offers = dict.fromkeys(offer for key, row in rows.items()
                                   if row.status and (key == LOCAL or kind in self.peers[key].capabilities)
                                   and (kind != "completion" or not row.status.completion_stale)
                                   for offer in row.status.offers if offer.kind == kind)
            return tuple(offers), None
        if target in (LOCAL, self.identity.ident):
            row = rows.get(LOCAL)
            status = row.status if row is not None else None
            return (tuple(offer for offer in status.offers if offer.kind == kind), status) if status else ((), None)
        peer, row = self.peers.get(target), rows.get(target)
        status = row.status if peer is not None and kind in peer.capabilities and row is not None else None
        return (tuple(offer for offer in status.offers if offer.kind == kind), status) if status else ((), None)

    @staticmethod
    def _tts_voices(status):
        if status is None:
            return ()
        return status.tts_voices or tuple(
            TtsVoice(TtsChoice(offer), offer.preset) for offer in status.offers if offer.kind == "tts")

    def legacy_tts(self, voice):
        return TtsChoice(tts_offer(voice, VoiceLibrary(self.settings.pocket)), voice.temperature)

    def displayed_legacy_tts(self, voice):
        if voice.preset in ("alba", *SILENCIO_VOICES):
            return TtsChoice(Offer("tts", voice.model, voice.backend, voice.preset), voice.temperature)
        row = self.snapshot().get(LOCAL)
        offer = next((item for item in row.status.offers
                      if (item.kind, item.model, item.backend, item.preset) ==
                      ("tts", voice.model, voice.backend, voice.preset)), None) if row else None
        return TtsChoice(offer, voice.temperature) if offer else None

    def choose_tts(self, target, voice, preference, stop):
        if target in (LOCAL, self.identity.ident):
            return Candidate(self.identity.name), None, voice
        if preference == WORKER_DEFAULT:
            row = self._ready_rows(stop, True).get(target)
            if stop.is_set():
                return None, None, voice
            if row is None or row.status is None:
                raise WorkerUnavailable("The selected TTS worker is unreachable.")
            status = self._worker_status(row, "tts", stop)
            if status is None:
                return None, None, voice
            defaults = status.tts_defaults
            if defaults is None:
                raise WorkerUnavailable(f"{row.name} has no TTS defaults. Choose a voice in TTS.")
            preference = defaults.choice
        choice = preference if preference is not None else self.legacy_tts(voice)
        return self.choose(target, choice.offer, stop), choice.offer, choice.synthesis

    def choose_model(self, target, fallback, preference, stop, *, wait_for_fresh=True):
        if target in (LOCAL, self.identity.ident):
            return Candidate(self.identity.name), fallback
        kind = fallback.offer.kind
        if preference == WORKER_DEFAULT:
            row = self._ready_rows(stop, wait_for_fresh).get(target)
            if stop.is_set():
                return None, fallback
            if row is None or row.status is None:
                raise WorkerUnavailable(f"The selected {LABELS[kind]} worker is unreachable.")
            if kind not in self.peers[target].capabilities:
                raise WorkerUnavailable(f"No approved {LABELS[kind]} worker is registered for that placement.")
            status = self._worker_status(row, kind, stop)
            if status is None:
                return None, fallback
            defaults = status.model_defaults.get(kind)
            if defaults is None:
                raise WorkerUnavailable(f"{row.name} has no {LABELS[kind]} defaults. Choose a model in {LABELS[kind]}.")
            preference = defaults.choice
        choice = preference if preference is not None else fallback
        return self.choose(target, choice.offer, stop, wait_for_fresh=wait_for_fresh), choice

    def choose(self, target, offer, stop, *, wait_for_fresh=True):
        local = Candidate(self.identity.name)
        if target == LOCAL or target == self.identity.ident:
            return local
        if target != AUTO and (target not in self.peers or offer.kind not in self.peers[target].capabilities):
            raise WorkerUnavailable(f"No approved {LABELS[offer.kind]} worker is registered for that placement.")
        rows = self._ready_rows(stop, wait_for_fresh)
        if stop.is_set():
            return None
        if target != AUTO:
            row = rows.get(target)
            name = self.peers[target].name
            if row is None or row.status is None:
                detail = f" {row.probe_error}" if row and row.probe_error else ""
                raise WorkerUnavailable(f"{LABELS[offer.kind]} on {name} · worker is unreachable.{detail}")
            if offer not in row.status.offers:
                advice = (f" Open {LABELS[offer.kind]} to choose an installed "
                          f"{'voice' if offer.kind == 'tts' else 'model and device'}.")
                raise WorkerUnavailable(f"{name} lacks the selected {LABELS[offer.kind]} model, device, or voice." + advice)
            if offer.kind in row.status.busy:
                raise WorkerUnavailable(f"{name} is busy with {LABELS[offer.kind]}.")
            return row

        eligible = []
        for key, row in rows.items():
            info = row.status
            if key != LOCAL and (offer.kind not in self.peers[key].capabilities or info is None
                                 or info.ident == self.identity.ident):
                continue
            if info is None or offer not in info.offers or offer.kind in info.busy or offer in info.failed:
                continue
            if offer.kind == "completion" and info.completion_stale:
                continue
            mib = 1024 ** 2
            headroom = info.vram if offer.backend != "cpu" else info.ram
            warm = offer in info.warm
            minimum = 512 if warm else 1600
            if offer.kind == "completion":
                profile = next((item for item in info.discovered
                                if (item.model, item.backend) == (offer.model, offer.backend)
                                and "completion" in item.capabilities), None)
                if profile is not None:
                    minimum = profile.vram_mib + profile.gpu_reserve_mib if offer.backend != "cpu" else profile.ram_mib
                    if profile.busy or (info.ram is not None and info.ram < (profile.ram_mib + 512) * mib):
                        continue
                    if profile.source == "file" and offer.backend != "cpu":
                        # The runner validates its own adapter before loading.
                        headroom = None
                        minimum = 0
            if minimum and ((headroom is not None and headroom < minimum * mib)
                            or (offer.backend != "cpu" and headroom is None)):
                continue
            # A warm model avoids startup. Among comparable nodes prefer capacity and a low measured RTT.
            score = (warm, min((headroom or 0) / (1024 * mib), 16) - 30 * row.latency, key == LOCAL, key)
            eligible.append((score, row))
        if not eligible:
            raise WorkerUnavailable(f"No approved node is ready for the selected {LABELS[offer.kind]} model.")
        return max(eligible, key=lambda item: item[0])[1]

    def close(self):
        with self._lock:
            self._closed = True
            self._executor.shutdown(wait=False, cancel_futures=True)
            self._probes.shutdown(wait=False, cancel_futures=True)
