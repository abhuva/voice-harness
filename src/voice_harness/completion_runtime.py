"""Execute a selected local completion offer."""

from contextlib import nullcontext
from threading import Lock

from .completion import generate
from .contracts import VoiceError
from .local_llama import gpu_slot, open_model
from .model_discovery import MIB, ModelDiscovery, server_offers
from .strata_runtime import StrataProfile, open_strata


class CompletionRuntime:
    def __init__(self, local):
        self.local = local
        self.discovery = ModelDiscovery(local)
        self.error = self.discovery.error
        self.catalogue = None
        self.stale = False
        self.lock = Lock()

    def refresh(self):
        try:
            catalogue = self.discovery.scan()
        except Exception:
            self.stale = True
            raise
        self.catalogue = catalogue
        self.stale = False
        return catalogue

    def inventory(self):
        return self.catalogue if self.catalogue is not None else self.refresh()

    def offers(self):
        return tuple(self.inventory().targets)

    def resources(self, offer):
        target = self.inventory().targets.get(offer)
        if target is None:
            raise VoiceError("The selected model is no longer available on this node.")
        return target.ram_mib * MIB, target.vram_mib * MIB

    def generate(self, offer, request, stop, report, *, resident=None, target=None, extra_vram=0):
        with self.lock:
            if stop.is_set():
                return None
            if self.stale:
                raise VoiceError("The completion inventory could not be refreshed. Try again shortly.")
            if target is None:
                target = self.inventory().targets.get(offer)
            if target is None:
                raise VoiceError("The selected model is no longer available on this node.")
            with gpu_slot() if target.vram_mib else nullcontext():
                if target.profile is not None:
                    report("stage", "Loading the local model")
                    try:
                        open_runner = open_strata if isinstance(target.profile, StrataProfile) else open_model
                        with open_runner(target.profile, stop, resident=resident, extra_vram=extra_vram) as base:
                            if base is not None:
                                report("stage", "Checking model and prompt")
                                return generate(base + "/v1/chat/completions", offer.model, request, stop, report,
                                                zero_thinking_budget=target.profile.zero_thinking_budget)
                    except OSError:
                        raise VoiceError("Could not start or supervise the selected model runner.") from None
                    return None
                endpoint = target.endpoint
                if offer not in server_offers(endpoint, offer.backend, stop):
                    if stop.is_set():
                        return None
                    raise VoiceError("The selected model is unavailable on its completion server.")
                if not stop.is_set():
                    report("stage", "Checking model and prompt")
                    return generate(endpoint, offer.model, request, stop, report)
        return None
