"""Own job admission, claim lifetimes, events and cancellation."""

from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from threading import Condition, Event as StopToken, Lock
from collections.abc import Callable, Mapping

from .admission import Admission
from .catalog import ArtifactAccess, Catalog
from .contracts import VoiceError
from .events import Event, EventBus
from .profiler import Profiler
from .residency import ModelKey, ModelResidency
from .telemetry import Telemetry
from .work_store import Work, WorkStore
from .work_types import ArtifactRef, DataGrant, Lineage, ResourceProfile, WorkRequest


@dataclass(frozen=True)
class Job:
    work: Work
    label: str
    profile: ResourceProfile
    models: tuple[ModelKey, ...] = ()
    strict_memory: bool = False
    recognition_on_demand: bool = False
    stop: StopToken = field(default_factory=StopToken, compare=False)

    @property
    def id(self):
        return self.work.scope.job_id


@dataclass(frozen=True)
class Outcome:
    """A terminal result that reflects any effects already committed."""

    status: str


@dataclass(frozen=True)
class WorkerSpec:
    id: str
    capabilities: Mapping[str, Callable[[Work, ArtifactAccess, StopToken], ArtifactRef | None]]
    estimate: Callable[[Work], ResourceProfile]
    cloud: bool = False


class Harness:
    def __init__(self, state, *, admission=None):
        self.state = state
        self.events = EventBus()
        self.telemetry = Telemetry()
        self.models = ModelResidency(self.events, activity=self.telemetry.activity)
        self.queue = WorkStore(state)
        self.catalog = Catalog(state)
        self.admission = admission or Admission()
        self._lock = Lock()
        self._changed = Condition(self._lock)
        self._active = None
        self._background = {}
        self._reservations = {}
        self._profilers = {}
        self._running = False
        self._admitted = False
        self._recognition_loading = False
        self._call_phases = set()

    def submit(self, label, *, profile=None, models=(), strict_memory=False, recognition_on_demand=False,
               workflow_id=None, turn_id=None):
        request = WorkRequest("desktop." + label)
        profile = self.queue.calibrated(request.capability, profile or ResourceProfile())
        with self._lock:
            if self._active is not None:
                raise VoiceError("Another operation already owns the interactive slot.")
            work = self.queue.enqueue(request, foreground=True, workflow_id=workflow_id, turn_id=turn_id)
            job = Job(work, label, profile, tuple(models), strict_memory, recognition_on_demand)
            self.state.begin(job.id, job.label)
            self._active = job
            self._yield_background()
        self.events.publish(Event("job.queued", job.work.scope))
        return job

    def _yield_background(self, *, accelerator_only=False):
        for ident, (work_item, stop) in self._background.items():
            if work_item.request.yield_to_interactive and (
                not accelerator_only or self._reservations[ident].accelerator_bytes
            ):
                stop.set()

    @contextmanager
    def recognition_startup(self, job, stop, waiting, *, load_bytes=0, reclaim_decision=False):
        """Reserve the cold recognizer load inside an already admitted call."""
        with self._changed:
            active_call = self._active is job and self._admitted and not stop.is_set()
            if active_call:
                self._recognition_loading = True
                self._yield_background()
        if not active_call:
            yield False
            return

        profile = replace(job.profile, resident_bytes=0)
        if load_bytes:
            profile = replace(profile, extra_bytes=max(load_bytes, profile.extra_bytes or 0),
                              advisory_memory=True)
        admitted = False
        notified = None
        try:
            while not stop.is_set():
                if reclaim_decision:
                    self.models.evict_idle(only="decision", scope=job.work.scope)
                with self._changed:
                    active = tuple(self._reservations[ident] for ident in self._background)
                    yielding = any(work.request.yield_to_interactive for work, _ in self._background.values())
                    if not yielding and self.admission.allows(
                        profile, active, interactive=True, strict_memory=job.strict_memory,
                    ):
                        admitted = True
                        break
                if not yielding and self.models.evict_idle(only="decision", scope=job.work.scope):
                    continue
                status = self._memory_wait_status(profile, active, job.strict_memory)
                if status != notified:
                    waiting("Speech recognition · " + status)
                    notified = status
                with self._changed:
                    if not stop.is_set():
                        self._changed.wait(timeout=0.25)
            yield admitted and not stop.is_set()
        finally:
            with self._changed:
                self._recognition_loading = False
                self._changed.notify_all()

    @contextmanager
    def completion_memory(self, job, ram, stop, waiting):
        """Reserve host RAM once Automatic placement has selected this machine."""
        admitted = False
        notified = False
        while not stop.is_set():
            with self._changed:
                held = self._reservations[job.id]
                profile = replace(held, resident_bytes=held.resident_bytes or 0,
                                  extra_bytes=(held.extra_bytes or 0) + ram)
                active = tuple(reservation for ident, reservation in self._reservations.items() if ident != job.id)
                if self.admission.allows(profile, active, interactive=True, strict_memory=job.strict_memory):
                    self._reservations[job.id] = profile
                    admitted = True
                    break
            if self.models.evict_idle(only="decision", scope=job.work.scope):
                continue
            if not notified:
                waiting(self._memory_wait_status(profile, active, job.strict_memory))
                notified = True
            with self._changed:
                if not stop.is_set():
                    self._changed.wait(timeout=0.25)
        try:
            yield admitted and not stop.is_set()
        finally:
            if admitted:
                with self._changed:
                    self._reservations[job.id] = held
                    self._changed.notify_all()

    def cancel(self, job):
        with self._lock:
            if job is self._active:
                job.stop.set()
                self.telemetry.activity.stage(job.id, job.label, "Cancelling", job.work.scope, existing=True)
                self._changed.notify_all()

    @contextmanager
    def _profile(self, ident):
        with Profiler(self.state, ident) as profiler:
            with self._lock:
                self._profilers[ident] = profiler
            try:
                yield
            finally:
                with self._lock:
                    self._profilers.pop(ident, None)

    def watch_process(self, job, pid, *, warm=False, slot="worker"):
        self.watch_job_process(job.id, pid, warm=warm, slot=slot)

    def watch_job_process(self, ident, pid, *, warm=False, slot="worker"):
        with self._lock:
            profiler = self._profilers.get(ident)
        if profiler is not None:
            profiler.set_process(pid, warm=warm, slot=slot)

    def mark_ready(self, ident):
        with self._lock:
            profiler = self._profilers.get(ident)
        return profiler.ready() if profiler is not None else None

    def ready(self, job, *, cold_recognition_bytes=0):
        sample = self.mark_ready(job.id)
        if job.label == "Call":
            # Host available memory already excludes the live working sets. Keep room for
            # the call's transient allocations even on a first run with no calibration.
            with self._lock:
                held = self._reservations[job.id]
                measured = sample is not None and None not in (sample.host_bytes, sample.pocket_bytes)
                if measured and (held.memory is None or held.advisory_memory):
                    if job.recognition_on_demand:
                        expected = max(cold_recognition_bytes, job.profile.extra_bytes or 0)
                    else:
                        expected = (job.profile.memory or 0) - sample.host_bytes - sample.pocket_bytes
                    remaining = max(256 * 1024 ** 2, expected)
                    self._reservations[job.id] = replace(held, resident_bytes=0, extra_bytes=remaining)
                elif job.recognition_on_demand and held.memory is not None:
                    extra = max(held.extra_bytes, job.profile.extra_bytes or 0, cold_recognition_bytes)
                    self._reservations[job.id] = replace(held, extra_bytes=extra)
        return sample

    def _admit_desktop(self, job, waiting):
        waiting_with_other_work = None
        while not job.stop.is_set():
            profile = job.profile
            if job.recognition_on_demand and profile.advisory_memory and profile.memory is not None:
                # Calibrated ready samples precede lazy STT. Its peak demand is checked on wake.
                profile = replace(profile, extra_bytes=0)
            if profile.resident_bytes is not None:
                credit = self.models.credit(job.models)
                profile = replace(profile, resident_bytes=max(0, profile.resident_bytes - credit))
            with self._changed:
                if job.stop.is_set():
                    return False
                active = tuple(self._reservations.values())
                if self.admission.allows(profile, active, interactive=True, strict_memory=job.strict_memory):
                    if not self.queue.claim(job.work, "desktop", job.profile):
                        raise VoiceError("Could not claim the desktop job.")
                    self._admitted = True
                    self._reservations[job.id] = profile
                    return True
            if self.models.evict_idle(keep=job.models, scope=job.work.scope):
                continue
            if waiting_with_other_work != bool(active) and not job.stop.is_set():
                waiting_with_other_work = bool(active)
                waiting(self._memory_wait_status(profile, active, job.strict_memory))
            with self._changed:
                if not job.stop.is_set():
                    self._changed.wait(timeout=0.25)
        return False

    def _memory_wait_status(self, profile, active, strict_memory):
        if active:
            return "Waiting for memory while another job is running"
        available = self.admission.available()
        if available is not None and profile.memory is not None:
            mib = 1024 ** 2
            predicted = (profile.memory + mib - 1) // mib
            status = f"Waiting for memory · estimated {predicted} MiB, {available // mib} MiB available"
        else:
            status = "Waiting for available memory"
        if strict_memory and profile.advisory_memory:
            status += " · Stop to change SST settings"
        return status

    def execute(self, job, operation, *, waiting=lambda _text: None):
        with self._lock:
            if job is not self._active or self._running:
                raise VoiceError("This job is already owned or finished.")
            self._running = True
        status, terminal = f"{job.label} stopped.", "cancelled"
        try:
            if self._admit_desktop(job, waiting):
                self.events.publish(Event("job.claimed", job.work.scope))
                with self._profile(job.id), self.telemetry.observe(job.work.scope):
                    result = operation(job.stop) if not job.stop.is_set() else None
                    if isinstance(result, Outcome):
                        status = result.status
                    elif not job.stop.is_set():
                        status = result
                    terminal = "cancelled" if job.stop.is_set() else "completed"
        except VoiceError as exc:
            status, terminal = str(exc), "failed"
        except Exception:
            status = f"{job.label} failed. Check the local settings, runtime files and devices."
            terminal = "failed"
        finally:
            with self._lock:
                try:
                    if self._admitted:
                        terminal = self.queue.finish(job.work, "desktop", terminal) or terminal
                    else:
                        self.queue.cancel(job.id)
                    self.state.finish(job.id, status)
                except Exception:
                    terminal = "interrupted"
                    raise
                finally:
                    self.telemetry.activity.finish(job.id, terminal)
                    self._active = None
                    self._call_phases.clear()
                    self._running = False
                    self._admitted = False
                    self._reservations.pop(job.id, None)
                    self._changed.notify_all()
        self.events.publish(Event("job." + terminal, job.work.scope))
        return status

    def submit_work(self, request, *, workflow_id=None, turn_id=None, job_id=None):
        for grant in request.grants:
            self.catalog.describe(grant.ref)
        if request.for_next_turn and (not workflow_id or not turn_id):
            raise ValueError("A result for a later turn requires call and turn IDs.")
        work = self.queue.enqueue(request, workflow_id=workflow_id, turn_id=turn_id, job_id=job_id)
        self.events.publish(Event("job.queued", work.scope))
        return work

    def cancel_work(self, work):
        ident = work.scope.job_id
        with self._lock:
            try:
                changed = self.queue.cancel(ident)
            finally:
                if ident in self._background:
                    self._background[ident][1].set()
        if changed:
            status = self.queue.status(ident)
            self.events.publish(Event("job." + status, work.scope))

    def _claim_next(self, worker, accelerator_available, job_id):
        with self._lock:
            if self._active is not None and not self._admitted:
                return None, "waiting for foreground startup"
            if self._recognition_loading:
                return None, "waiting for speech recognition to load"
            if self._background:
                return None, "waiting for another background job"
            call_active = self._active is not None and self._active.label == "Call"
            reason = "waiting for a queued job"
            active = tuple(self._reservations.values())
            for work in self.queue.queued():
                if job_id is not None and work.scope.job_id != job_id:
                    continue
                request = work.request
                if request.targeted and job_id is None:
                    continue
                if request.capability not in worker.capabilities or request.cloud != worker.cloud:
                    continue
                profile = worker.estimate(work)
                if profile.accelerator_bytes and self._call_phases:
                    reason = ("waiting for dictation to finish" if "dictation" in self._call_phases
                              else "waiting for the current reply to finish")
                    continue
                blocker = self.admission.blocker(profile, active, interactive=False, call_active=call_active,
                                                 accelerator_available=accelerator_available)
                if blocker:
                    reason = blocker
                    continue
                if worker.cloud and not self.admission.allows_remote(profile):
                    reason = "waiting for remote budget"
                    continue
                if self.queue.claim(work, worker.id, profile):
                    if worker.cloud:
                        self.admission.charge_remote(profile)
                    ident = work.scope.job_id
                    token = StopToken()
                    self._reservations[ident] = profile
                    self._background[ident] = (work, token)
                    return (work, token), None
        return None, reason

    def run_next(self, worker, *, accelerator_available=None, waiting=lambda _text: None, job_id=None):
        """Claim and run one eligible job. Targeted requests require their exact job ID."""
        claim, reason = self._claim_next(worker, accelerator_available, job_id)
        if claim is None:
            waiting(reason)
            return None
        work, token = claim
        ident = work.scope.job_id
        self.events.publish(Event("job.claimed", work.scope))
        artifact, terminal = None, "interrupted"
        try:
            self.telemetry.activity.stage(ident, work.request.capability, "Executing", work.scope)
            with self._profile(ident), self.telemetry.observe(work.scope):
                if not token.is_set():
                    handler = worker.capabilities[work.request.capability]
                    artifact = handler(work, self.catalog.access(work), token)
                    if artifact and self.catalog.describe(artifact).producer != work.scope:
                        raise VoiceError("A job must publish its own output.")
                terminal = "cancelled" if token.is_set() else "completed"
        except Exception:
            artifact, terminal = None, "failed"
        finally:
            with self._lock:
                try:
                    retain = terminal == "completed" or (terminal == "cancelled" and work.request.retain_result_on_cancel)
                    terminal = self.queue.finish(work, worker.id, terminal,
                                                 artifact if retain else None) or terminal
                except Exception:
                    terminal = "interrupted"
                    raise
                finally:
                    self.telemetry.activity.finish(ident, terminal)
                    self._background.pop(ident, None)
                    self._reservations.pop(ident, None)
                    self._changed.notify_all()
        self.events.publish(Event("job." + terminal, work.scope))
        if artifact and terminal == "completed":
            self.events.publish(Event("artifact.ready", work.scope, artifact))
        return work

    def call_work(self, job, *, use_context=False, cloud=True):
        return CallWork(self, job, use_context, cloud)

    def call_activity(self, job, phase, active):
        with self._lock:
            profiler = self._profilers.get(job.id)
            if self._active is job:
                if active:
                    self._call_phases.add(phase)
                    self._yield_background(accelerator_only=True)
                else:
                    self._call_phases.discard(phase)
        if profiler is not None:
            profiler.set_activity(phase, active)

    def require_active_call(self, job):
        with self._lock:
            if job is not self._active or not self._admitted or job.stop.is_set():
                raise VoiceError("Call stopped before reply submission.")


@dataclass
class ReplyContext:
    refs: tuple[ArtifactRef, ...]
    read: Callable[[ArtifactRef], bytes]
    outcome: str | None = None


class CallWork:
    def __init__(self, harness, job, use_context, cloud):
        self.harness = harness
        self.job = job
        self.use_context = use_context
        self.cloud = cloud

    def activity(self, phase, active):
        self.harness.call_activity(self.job, phase, active)

    @property
    def telemetry(self):
        return self.harness.telemetry

    def observe_turn(self, turn_id, timing):
        scope = self.job.work.scope
        self.telemetry.add_turn(Lineage(scope.workflow_id, scope.job_id, turn_id), timing)

    @contextmanager
    def reply(self, turn_id):
        harness = self.harness
        harness.require_active_call(self.job)
        workflow_id = self.job.work.scope.workflow_id
        harness.events.publish(Event("turn.ready", Lineage(workflow_id, self.job.id, turn_id)))
        refs = harness.queue.context(workflow_id, turn_id) if self.use_context and not self.cloud else ()
        request = WorkRequest("reply.generate", grants=tuple(DataGrant(ref) for ref in refs), cloud=self.cloud)
        with self._turn_job(request, turn_id, "reply", "reply-connector", refs=refs) as context:
            yield context

    @contextmanager
    def playback(self, turn_id, stop):
        request = WorkRequest("reply.playback")
        with self._turn_job(request, turn_id, "playback", "reply-playback", stop=stop):
            yield

    @contextmanager
    def _turn_job(self, request, turn_id, phase, owner, *, stop=None, refs=()):
        harness = self.harness
        workflow_id = self.job.work.scope.workflow_id
        job = harness.queue.enqueue(request, workflow_id=workflow_id, turn_id=turn_id, foreground=True)
        harness.events.publish(Event("job.queued", job.scope))
        if not harness.queue.claim(job, owner, ResourceProfile(
                resident_bytes=0, extra_bytes=0, basis="Covered by the parent call reservation")):
            raise VoiceError("Could not claim the turn job.")
        harness.events.publish(Event("job.claimed", job.scope))
        terminal = "failed"
        result = ReplyContext(refs, harness.catalog.access(job).read)
        self.activity(phase, True)
        try:
            with harness.telemetry.observe(job.scope):
                yield result
            terminal = result.outcome or ("cancelled" if (stop or self.job.stop).is_set() else "completed")
        finally:
            self.activity(phase, False)
            harness.queue.finish(job, owner, terminal)
            harness.events.publish(Event("job." + terminal, job.scope))

    def consumed(self, refs):
        self.harness.queue.consume_context(self.job.work.scope.workflow_id, refs)
