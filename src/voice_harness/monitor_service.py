"""Translate host and worker observations into the local Monitor client contract."""

from collections import OrderedDict
from dataclasses import asdict
from os import getpid
from socket import gethostname
from time import monotonic, time
from urllib.parse import urlsplit

from .contracts import VoiceError
from .hermes_run import HermesRun
from .monitor_inventory import TailnetInventory
from .monitor_ipc import OPERATOR_COMMANDS, VOICE_COMMANDS
from .monitor_operator import OperatorService
from .monitor_voice import dispatch_voice, voice_snapshot
from .node_protocol import CAPABILITIES
from .placement import LOCAL


TELEMETRY_STALE_SECONDS = 30


class MonitorService:
    def __init__(self, application, origin=None, *, headless=False):
        self.application = application
        self.origin = origin
        self.headless = headless
        self.operator = OperatorService(application, HermesRun(application.settings))
        self.inventory = TailnetInventory()
        self.workers = {}
        self.next_presence = 0
        self.snapshot = None

    def refresh(self):
        app = self.application
        if monotonic() >= self.next_presence:
            app.tailnet.refresh()
            self.next_presence = monotonic() + 8
        snapshot = app.monitor.snapshot()
        placement = app.placement
        candidates = placement.snapshot()
        available, peers = app.tailnet.snapshot()
        inventory = self.inventory.poll()
        activity = [dict(span, node="local", machine=placement.identity.name)
                    for span in app.harness.telemetry.activity.snapshot()]
        by_address = {}
        for ident, peer in placement.peers.items():
            row = candidates.get(ident)
            address = urlsplit(peer.client.url).hostname
            by_address.setdefault(address, []).append((ident, peer, row))
            status = row.status if row else None
            observed = status is not None and status.observation is not None and not row.missed_probes
            if observed:
                sample, history = self.workers.setdefault(ident, (None, OrderedDict()))
                self.workers[ident] = (status.observation["resources"] or sample, history)
                seen = set()
                verified = time() - (monotonic() - row.verified_at)
                for span in status.observation["activity"]:
                    key = span["id"]
                    seen.add(key)
                    history[key] = dict(span, node=address or ident, machine=peer.name, observed=verified)
                for key, span in history.items():
                    if span["end"] is None and key not in seen:
                        history[key] = self.unobserved(span)
                while len(history) > 400:
                    history.popitem(last=False)
            if ident in self.workers:
                _, history = self.workers[ident]
                activity.extend(span if observed or span["end"] is not None else self.unobserved(span)
                                for span in history.values())
        now = time()
        nodes = self._nodes(available, peers, inventory, by_address, snapshot.resources, now)
        routing = {
            "host": placement.identity.name, "routes": dict(placement.routes),
            "options": {kind: placement.route_options(kind) for kind in CAPABILITIES},
            "notice": placement.error, "discovery_error": placement.discovery_error,
            "nodes": [{"local": ident == LOCAL, "name": row.name, "latency": row.latency,
                       "error": row.probe_error, "missed": row.missed_probes,
                       "approved": list(CAPABILITIES if ident == LOCAL else placement.peers[ident].capabilities),
                       "status": {key: value for key, value in row.status.encode().items() if key != "observation"}
                       if row.status else None}
                      for ident, row in candidates.items() if ident == LOCAL or ident in placement.peers],
            "editable": not app.controls().busy and not app.closing,
        }
        self.snapshot = {"at": now, "nodes": nodes, "routing": routing, "phone": self._phone(),
                         "presence": available, "inventory_error": self.inventory.error,
                         "activity": activity, "diagnostics": self._diagnostics(snapshot),
                         "host": self.host_status(), "voice": voice_snapshot(app)}

    def host_status(self):
        return {"state": "stopping" if self.application.closing else "running",
                "mode": "headless" if self.headless else "desktop", "phone": bool(self.origin)}

    def _nodes(self, available, peers, inventory, workers, local_sample, now):
        peers = peers or ((True, {"HostName": gethostname()}),)
        visible_addresses = {ip for _, item in peers for ip in item.get("TailscaleIPs") or ()}
        visible_names = {item.get("DNSName", "").rstrip(".") for _, item in peers}
        registered = [(False, item) for item in inventory
                      if not visible_addresses.intersection(item["TailscaleIPs"])
                      and item["DNSName"].rstrip(".") not in visible_names]
        rows = []
        seen = set()
        gateway = self.application.gateway
        receivers = self.application.phone_destinations()
        phone = gateway.active if gateway is not None else None
        phone_address = phone.address if phone is not None and not phone.closed.is_set() else None
        for local, item in (*peers, *registered):
            addresses = item.get("TailscaleIPs") or ()
            matching = [worker for address in (*addresses, *(("127.0.0.1",) if local else ()))
                        for worker in workers.get(address, ())]
            seen.update(ident for ident, _, _ in matching)
            name = item.get("HostName") or item.get("DNSName") or "Unknown device"
            sample = local_sample if local else self._sample(matching)
            online = item.get("Online") if available else None
            state = "Unknown" if online is None else "Online" if online else "Offline"
            if any(row and row.status and not row.missed_probes for _, _, row in matching):
                worker = "Worker reachable"
            elif matching:
                worker = "Worker unreachable"
            else:
                worker = "Harness host" if local else ""
            endpoints = [worker] if worker else []
            if phone_address in addresses:
                endpoints.append("Phone microphone")
            if any(receiver.address in addresses for receiver in receivers):
                endpoints.append("Playback receiver connected")
            rows.append({"name": name, "state": state, "worker": worker, "sample": sample,
                         "last_seen": item.get("LastSeen"), "local": local,
                         "addresses": list(addresses), "registered": (False, item) in registered,
                         "details": " · ".join(endpoints),
                         "telemetry": self._telemetry(local, state, matching, sample, now)})
        for address, entries in workers.items():
            for ident, peer, row in entries:
                if ident not in seen:
                    matching = ((ident, peer, row),)
                    sample = self._sample(matching)
                    rows.append({"name": peer.name, "state": "Unknown", "local": False,
                                 "worker": "Worker reachable" if row and row.status and not row.missed_probes
                                 else "Worker unreachable", "sample": sample, "last_seen": None,
                                 "addresses": [address], "registered": False, "details": "",
                                 "telemetry": self._telemetry(False, "Unknown", matching, sample, now)})
        return rows

    @staticmethod
    def _telemetry(local, presence, matching, sample, now):
        if not local and not matching:
            return "not_enrolled"
        reachable = [row.status for _, _, row in matching if row and row.status and not row.missed_probes]
        if not local and (presence == "Offline" or not reachable):
            return "stale" if sample else "unreachable"
        if not local and all(status.observation is None for status in reachable):
            return "unsupported"
        if sample and now - sample["at"] > TELEMETRY_STALE_SECONDS:
            return "stale"
        if not sample or sample["cpu"]["used"] is None:
            return "sampling"
        return "live"

    def _sample(self, matching):
        samples = [self.workers[ident][0] for ident, _, _ in matching
                   if ident in self.workers and self.workers[ident][0] is not None]
        return max(samples, key=lambda sample: sample["at"], default=None)

    @staticmethod
    def unobserved(span):
        return dict(span, end=max(span["start"], span["observed"]), outcome="worker status unknown")

    def _phone(self):
        app = self.application
        available, peers = app.tailnet.snapshot()
        endpoints = [("This PC", self.origin + "/listen")] if self.origin else []
        if available:
            for local, peer in peers:
                dns = peer.get("DNSName", "").rstrip(".")
                if not local and peer.get("Online") and dns.lower().endswith(".ts.net"):
                    endpoints.append((peer.get("HostName") or dns, f"https://{dns}/listen"))
        destinations = [("Smartphone", "phone"), ("Work PC default audio output", "desktop")]
        destinations.extend((f"{node.name} ({node.address})" if node.address else node.name, f"receiver:{node.ident}")
                            for node in app.phone_destinations())
        if app.phone_output not in {value for _, value in destinations}:
            destinations.append(("Saved playback receiver disconnected", app.phone_output))
        return {"origin": self.origin, "saved": app.phone_output,
                "error": app.phone_output_error, "destinations": destinations, "endpoints": endpoints}

    @staticmethod
    def _diagnostics(snapshot):
        models = [{"kind": row.key.kind, "backend": row.key.configuration[-1],
                   "model": row.key.configuration[1] if row.key.kind in ("stt", "tts") else "",
                   "state": row.state, "memory": row.memory, "id": row.id, "pid": row.pid} for row in snapshot.models]
        return {"hardware": snapshot.hardware, "models": models,
                "usage": {str(ident): asdict(row) for ident, row in snapshot.usage.items()},
                "load_seconds": snapshot.load_seconds, "released_bytes": snapshot.released_bytes,
                "modules": sorted(snapshot.modules), "jobs": snapshot.jobs,
                "turns": [(timing.started.strftime("%H:%M:%S"), timing.seconds(), scope.turn_id)
                          for scope, timing in reversed(snapshot.turns)]}

    def dispatch(self, command, argument):
        if command == "snapshot":
            if self.snapshot is not None:
                self.snapshot["host"] = self.host_status()
                self.snapshot["voice"]["operation"] = self.application.operation_status
            return self.snapshot
        if command == "operator_state":
            return self.operator.snapshot()
        if command in OPERATOR_COMMANDS:
            return self.operator.dispatch(command, argument)
        if command == "host_status":
            return self.host_status()
        if command == "processes":
            diagnostics = (self.snapshot or {}).get("diagnostics", {})
            return {"host": {**self.host_status(), "pid": getpid()},
                    "diagnostics": {key: diagnostics.get(key, []) for key in ("models", "modules")},
                    "voice": {"operation": self.application.operation_status}}
        if command == "stop_host":
            if not self.headless:
                raise VoiceError("Close the old Voice Harness desktop before starting a headless host.")
            self.application.close()
            return self.host_status()
        if command in VOICE_COMMANDS:
            dispatch_voice(self.application, command, argument)
            if self.snapshot is not None:
                self.snapshot["voice"] = voice_snapshot(self.application)
            return self.snapshot
        if command == "save_routing":
            if (not isinstance(argument, dict) or set(argument) != set(CAPABILITIES)
                    or not all(isinstance(value, str) for value in argument.values())):
                raise VoiceError("Choose a destination for each capability.")
            self.application.save_placement(argument)
        elif command == "save_phone":
            if not isinstance(argument, str) or argument not in {value for _, value in self._phone()["destinations"]}:
                raise VoiceError("Choose an available playback destination.")
            self.application.save_phone_output(argument)
        else:
            raise VoiceError("Unsupported Monitor command.")
        if self.snapshot is not None:
            self.snapshot["phone"] = self._phone()
            self.snapshot["routing"]["routes"] = dict(self.application.placement.routes)
        return self.snapshot

    def close(self):
        self.operator.close()
        self.inventory.close()
