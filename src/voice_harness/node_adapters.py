"""Recognition, synthesis and scoring adapters backed by a selected worker."""

import base64
from dataclasses import asdict, replace
import json
from threading import Event
from time import monotonic
from uuid import uuid4

import numpy as np

from .contracts import PCM, VoiceError
from .node_protocol import (
    LABELS, MAX_COMPLETION_INPUT, RECOVERY_SECONDS, REQUEST_SECONDS,
    WorkerBusy, WorkerTransportError, WorkerUnavailable, retry_worker, worker_job_seconds,
)


SYNTHESIS_REQUEST_SECONDS = 15
SYNTHESIS_RECOVERY_SECONDS = 30


def run_job(client, offer, options, scope, payload, stop, stage=None, *, progress=None):
    if stop.is_set():
        return None
    if offer.kind == "completion" and len(json.dumps(payload).encode()) > MAX_COMPLETION_INPUT:
        raise VoiceError("The routed completion exceeds 8 MiB. Shorten the prompt, system prompt, or history.")
    scope = replace(scope, job_id=uuid4().hex, turn_id=scope.turn_id or scope.job_id)
    ticket = scope.job_id
    label = LABELS[offer.kind]
    name = getattr(client, "name", "approved worker")
    operation = "model preparation" if payload == {"warm": True} else {
        "stt": "transcription", "tts": "synthesis", "decision": "scoring", "completion": "generation",
    }[offer.kind]
    synthesis = operation == "synthesis"
    seconds = worker_job_seconds(offer.kind, payload) + (SYNTHESIS_RECOVERY_SECONDS if synthesis else 4)
    phase = "reserving job"
    deadline = None

    def check(value):
        if (value.get("id"), value.get("job"), value.get("node")) != (ticket, scope.job_id, client.ident):
            raise VoiceError("The worker replied for a different job or node.")
        state = value.get("state")
        if state not in ("reserved", "running", "completed", "failed", "cancelled"):
            raise VoiceError("The worker returned an invalid job state.")
        if progress is not None and not stop.is_set():
            progress(value.get("progress", {}))
        return state

    def recovering():
        if stage is not None:
            stage(f"{label} on {name} · retrying {phase}")

    try:
        envelope = {"offer": asdict(offer), "options": options, "scope": asdict(scope), "request_id": ticket}
        receipt = retry_worker(lambda **limits: client.request("POST", "/jobs", envelope, **limits), stop,
                               retry=(WorkerTransportError, WorkerBusy), on_retry=recovering)
        if receipt is None or stop.is_set():
            return None
        accepted = receipt.get("id")
        if not isinstance(accepted, str) or len(accepted) != 32 or any(char not in "0123456789abcdef" for char in accepted):
            raise VoiceError("The worker returned an invalid job receipt.")
        ticket = accepted
        path = "/jobs/" + ticket
        state = check(receipt)
        deadline = monotonic() + seconds
        if state == "reserved":
            phase = "submitting input"

            def submit(**limits):
                try:
                    return client.request("POST", path, payload, **limits)
                except (WorkerTransportError, WorkerBusy):
                    # Recover the same ticket after an ambiguous response. The worker can only start it once.
                    existing = client.request("GET", path, **limits)
                    if check(existing) == "reserved":
                        raise
                    return existing

            receipt = retry_worker(submit, stop, deadline=deadline,
                                   retry=(WorkerTransportError, WorkerBusy), on_retry=recovering)
            if receipt is None:
                return None
            state = check(receipt)
            if synthesis:
                deadline = monotonic() + seconds
        phase = "reading result"
        request_seconds = SYNTHESIS_REQUEST_SECONDS if synthesis else REQUEST_SECONDS
        recovery_seconds = SYNTHESIS_RECOVERY_SECONDS if synthesis else RECOVERY_SECONDS
        interval = Event()
        while state == "running" and not stop.is_set() and monotonic() < deadline:
            interval.wait(0.15)
            receipt = retry_worker(lambda **limits: client.request("GET", path, timeout=request_seconds, **limits),
                                   stop, deadline=deadline, recovery_seconds=recovery_seconds, on_retry=recovering)
            if receipt is None:
                return None
            state = check(receipt)
        if stop.is_set():
            return None
        if state == "completed":
            result = receipt.get("result")
            if isinstance(result, dict):
                return result
            raise VoiceError("The worker returned an invalid result.")
        if state == "failed":
            detail = receipt.get("result", {}).get("error", "")
            message = "The worker could not run the selected model."
            if isinstance(detail, str) and detail.isprintable() and len(detail) <= 240:
                message += " " + detail
            raise VoiceError(message.rstrip())
        if state == "running" and monotonic() >= deadline:
            raise WorkerTransportError("The worker job deadline elapsed.")
        raise WorkerUnavailable("The worker did not complete the job.")
    except VoiceError as exc:
        detail = str(exc)
        if isinstance(exc, WorkerTransportError) and deadline is not None and monotonic() >= deadline:
            detail = f"The job exceeded the host's {seconds}-second deadline."
        raise type(exc)(f"{label} on {name} · {operation} · {phase}. {detail}") from None
    finally:
        try:
            client.request("DELETE", "/jobs/" + ticket, timeout=0.5)
        except VoiceError:
            pass


class RemoteRecognizer:
    def __init__(self, client, offer, threads, scope, stop, idle_seconds=45, stage=None):
        self.client, self.offer, self.threads = client, offer, threads
        self.scope, self.stop = scope, stop
        self.options = {"threads": threads, "idle_seconds": idle_seconds}
        self.stage = stage

    def prepare(self):
        return run_job(self.client, self.offer, self.options, self.scope, {"warm": True}, self.stop, self.stage)

    def transcribe(self, samples):
        pcm = np.asarray(samples, dtype="<i2").tobytes()
        value = run_job(self.client, self.offer, self.options, self.scope,
                        {"pcm": base64.b64encode(pcm).decode("ascii")}, self.stop, self.stage)
        if value is None:
            return ""
        text = value.get("text")
        if not isinstance(text, str) or len(text) > 16_384:
            raise VoiceError(f"SST on {self.client.name} returned an invalid transcript.")
        return text


class RemoteSynthesis:
    def __init__(self, client, offer, temperature, scope, stage=None):
        self.client, self.offer, self.temperature = client, offer, temperature
        self.scope = scope
        self.stage = stage

    def set_turn(self, turn_id):
        self.scope = replace(self.scope, turn_id=turn_id)

    def prepare(self, stop):
        return run_job(self.client, self.offer, {"temperature": self.temperature}, self.scope, {"warm": True}, stop,
                       self.stage)

    def render(self, text, stop):
        value = run_job(self.client, self.offer, {"temperature": self.temperature}, self.scope, {"text": text}, stop,
                        self.stage)
        if value is None:
            return None
        try:
            rate, pcm = value["rate"], base64.b64decode(value["pcm"], validate=True)
            if type(rate) is not int or not 8000 <= rate <= 96000 or len(pcm) % 4 or not pcm:
                raise ValueError
        except (KeyError, TypeError, ValueError):
            raise VoiceError(f"TTS on {self.client.name} returned invalid speech audio.") from None
        return PCM(rate, pcm)


def remote_scores(client, offer, scope, messages, questions, stop, stage=None):
    content = [{"speaker": message.speaker, "body": message.body} for message in messages]
    value = run_job(client, offer, {}, scope, {"messages": content, "questions": list(questions)}, stop, stage)
    if value is None:
        return None
    scores = value.get("scores")
    if (not isinstance(scores, list) or len(scores) != len(questions)
            or any(type(value) not in (int, float) or not 0 <= value <= 1 for value in scores)):
        raise VoiceError(f"Jevos on {client.name} returned invalid scores.")
    return tuple(scores)
