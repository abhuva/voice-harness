"""Submit a scoped review through the Voice Harness queue and artifact catalog."""

from dataclasses import asdict
import json
from threading import Event
from time import monotonic

from .contracts import VoiceError
from .harness import WorkerSpec
from .node_protocol import NodeClient, WorkerBusy, WorkerTransportError, retry_worker
from .review_contract import CAPABILITY, JOB_SECONDS, MAX_REPORT, MEDIA_TYPE, ROUTE, encode, snapshot
from .work_types import DataGrant, ResourceProfile, WorkRequest


STAGES = {
    "checking_capacity": "Office PC is checking review capacity.",
    "loading_model": "Office PC is loading Bonsai.",
    "reviewing": "Pi is reviewing {files} granted files.",
    "cancelling": "Office PC is stopping the review.",
}


def submit_review(harness, request, *, workflow_id=None, turn_id=None, job_id=None, targeted=False):
    snapshot(request)
    ref = harness.catalog.save(encode(request), media_type=MEDIA_TYPE, source="git", revision=request["revision"])
    return harness.submit_work(WorkRequest(CAPABILITY, grants=(DataGrant(ref),), targeted=targeted),
                               workflow_id=workflow_id, turn_id=turn_id, job_id=job_id)


class RemoteReview:
    def __init__(self, origin, node, token, *, progress=lambda _message: None, completed=lambda _result: None):
        self.client = NodeClient(origin, token, node, name="Office review worker")
        self.progress, self.completed = progress, completed

    def status(self):
        status = retry_worker(lambda **limits: self.client.request("GET", ROUTE + "/status", **limits), Event())
        if status.get("node") != self.client.ident or status.get("capability") != CAPABILITY:
            raise VoiceError("Review worker identity or capability does not match enrollment.")
        return status

    def worker(self):
        return WorkerSpec(self.client.ident, {CAPABILITY: self.run}, lambda _work: ResourceProfile(
            resident_bytes=0, extra_bytes=0, cpu_threads=1, basis="Tailnet dispatch only; model admission on Office PC",
        ))

    def run(self, work, artifacts, stop):
        (grant,) = work.request.grants
        info = artifacts.describe(grant.ref)
        request = snapshot(json.loads(artifacts.read(grant.ref)))
        if info.media_type != MEDIA_TYPE or info.revision != request["revision"]:
            raise VoiceError("Review input does not match the granted revision.")
        scope = asdict(work.scope)
        jobs = ROUTE + "/jobs"
        path = jobs + "/" + work.scope.job_id
        deadline = monotonic() + JOB_SECONDS + 16
        accepted = terminal = False
        last_stage = None
        try:
            self.progress("Submitting review to Office PC.")
            accepted = not stop.is_set()
            receipt = retry_worker(lambda **limits: self.client.request(
                                       "POST", jobs, {"scope": scope, "input": request}, **limits),
                                   stop, deadline=deadline, retry=(WorkerTransportError, WorkerBusy),
                                   on_retry=lambda: self.progress("Waiting for the Office review worker."))
            while not stop.is_set() and receipt is not None:
                if receipt.get("node") != self.client.ident or receipt.get("scope") != scope:
                    raise VoiceError("Office review receipt does not match this job.")
                state, stage = receipt.get("state"), receipt.get("stage")
                if stage != last_stage and stage in STAGES:
                    self.progress(STAGES[stage].format(files=len(request["files"])))
                    last_stage = stage
                if state == "completed":
                    terminal = True
                    result = receipt.get("result")
                    if (not isinstance(result, dict) or result.get("revision") != request["revision"]
                            or not isinstance(result.get("report"), str)
                            or len(result["report"].encode()) > MAX_REPORT):
                        raise VoiceError("Office review returned an invalid report.")
                    ref = artifacts.save_result(encode(result), media_type=MEDIA_TYPE)
                    self.completed(result)
                    return ref
                if state in {"failed", "interrupted", "cancelled"}:
                    terminal = True
                    raise VoiceError(receipt.get("error") or f"Office review {state}.")
                if state not in {"running", "cancelling"}:
                    raise VoiceError("Office review returned an unknown job state.")
                if monotonic() >= deadline:
                    raise VoiceError("Timed out waiting for the Office review.")
                stop.wait(0.65)
                receipt = retry_worker(lambda **limits: self.client.request("GET", path, **limits), stop, deadline=deadline,
                                       on_retry=lambda: self.progress("Reconnecting to the Office review worker."))
        except VoiceError as exc:
            self.progress(str(exc))
            raise
        finally:
            if accepted and not terminal:
                self.progress("Requesting cancellation on Office PC.")
                try:
                    retry_worker(lambda **limits: self.client.request("DELETE", path, scope, **limits),
                                 Event(), deadline=monotonic() + 3)
                except VoiceError:
                    self.progress("Office cancellation could not be confirmed. The worker enforces the job deadline.")
