"""Application commands and operation lifecycle shared by desktop and phone."""

from dataclasses import asdict, dataclass, replace
from functools import partial
from sqlite3 import Error as StateError
from threading import RLock, Thread
from typing import Callable
from uuid import uuid4

from .call_runtime import CallOperation, call_profile
from .completion import CompletionRequest
from .completion_runtime import CompletionRuntime
from .completion_work import LABEL as COMPLETION_LABEL, CompletionConversation, CompletionOperation, CompletionPreferences
from .contracts import CallInput, VoiceError
from .decisions import Decisions, read_settings, save_settings, validate_settings
from .display_text import bounded_text
from .harness import Harness, Job, Outcome
from .llm import MAX_REPLY, parse_profiles
from .monitor import Monitor
from .node_inventory import decision_offer, stt_offer
from .node_protocol import LABELS, MODEL_SETTINGS, ModelChoice, ModelDefaults, Offer, TtsChoice, TtsDefaults
from .placement import AUTO, LOCAL, Placement
from .presets import OutputSettings, SynthesisSettings, VoiceLibrary
from .recognizer import recognition_key
from .session_runtime import SessionConversation, TypedTurn
from .session_store import SessionStore
from .session_paging import session_page
from .settings import WORKER_DEFAULT
from .tailnet import TailnetPresence
from .voice_jobs import build_preset, import_clips, preview_voice
from .work_types import ResourceProfile


@dataclass(frozen=True)
class Controls:
    busy: bool
    can_call: bool
    can_stop: bool
    delivery_review: str = ""
    error: str = ""


@dataclass(frozen=True)
class RoutedTts:
    target: str
    name: str
    voices: tuple
    saved: TtsChoice | str | None
    defaults: TtsDefaults | None
    editable: bool
    reachable: bool
    notice: str = ""


@dataclass(frozen=True)
class RoutedModel:
    target: str
    name: str
    offers: tuple[Offer, ...]
    saved: ModelChoice | str
    defaults: ModelDefaults | None
    editable: bool
    reachable: bool

    def supports(self, choice):
        if choice == WORKER_DEFAULT:
            return self.defaults is not None and self.defaults.choice.offer in self.offers
        return isinstance(choice, ModelChoice) and choice.offer in self.offers


@dataclass(frozen=True)
class DecisionStatus:
    enabled: bool
    stopped: bool
    status: str
    busy: bool
    questions: tuple
    tick: int | None
    rows: list | None
    error: str = ""


@dataclass(frozen=True)
class OperationContext:
    harness: Harness
    job: Job
    report: Callable


@dataclass(frozen=True)
class RunningOperation:
    job: Job
    operation: Callable
    phone: object = None
    receiver: object = None
    muted: bool = False
    session_id: str | None = None


class Application:
    """Accept commands from any client and report text-free lifecycle and scoped UI events."""

    def __init__(self, settings, harness, *, notify=None):
        self.settings = settings
        self.harness = harness
        self.notify = notify or (lambda *_args: None)
        self._lock = RLock()
        self.active = None
        self.closing = False
        self.operation_status = {}
        self.operation_session = None
        self.worker_voice_defaults = {}
        self.session_live = {}
        self.catalog_revision = uuid4().hex
        self.completion_live = {}
        self.completion_recent = ()
        self.mic_levels = self.speaker_levels = (None, None)
        self.kindroid_cooldown = {}
        self.gateway = None
        self.library = VoiceLibrary(settings.pocket)
        self.monitor = Monitor(harness)
        self.tailnet = TailnetPresence()
        self.decision_path = settings.local / "jevos.json"
        decision_settings = read_settings(self.decision_path, settings.assets)
        self.completion = CompletionRuntime(settings.local)
        self.completion_preferences = CompletionPreferences(settings.local / "completion-settings.json")
        self.completion_conversation = CompletionConversation()
        self.placement = Placement(settings, decision_settings.directory, models=harness.models,
                                   legacy_office=decision_settings.route == "office", completion=self.completion)
        self.decisions = Decisions(harness, decision_settings, placement=self.placement)
        self.placement.refresh()
        errors = []

        def load(read, default):
            try:
                return read()
            except VoiceError as exc:
                errors.append(str(exc))
                return default

        self.call_input, self.strict_memory = load(settings.load_sst, (CallInput(), False))
        self.routed_sst = load(settings.load_routed_sst, {})
        self.voice = load(settings.load_tts, SynthesisSettings())
        self.output = load(settings.load_output, OutputSettings())
        unresolved = harness.state.unresolved_deliveries()
        self.sessions = SessionStore(settings.local, lambda: load(settings.load_llm, parse_profiles(None)),
                                     unresolved=unresolved)
        if unresolved:
            for turn in self.sessions.settled_deliveries(unresolved):
                harness.state.clear_delivery(turn)
        self.startup_error = " ".join(dict.fromkeys(errors))
        self.decision_session = None
        try:
            self.phone_output = settings.load_phone_output()
            self.phone_output_error = ""
        except VoiceError as exc:
            self.phone_output, self.phone_output_error = "phone", str(exc)

    def _publish(self, kind, *values):
        if kind == "started":
            job, stage = values
            self.operation_status = {"id": job.id, "label": job.label, "stage": stage, "busy": True}
            self.operation_session = self.active.session_id
            self.session_live = {}
            self.mic_levels = self.speaker_levels = (None, None)
            if job.label == COMPLETION_LABEL:
                self.completion_live = {"id": job.id, "prompt": self.active.operation.request.prompt,
                                        "model": self.active.operation.offer.model, "status": stage}
        elif kind == "stage":
            self.operation_status = {**self.operation_status, "stage": values[0], "progress": None}
        elif kind == "stopping":
            self.operation_status = {**self.operation_status, "stage": values[0]}
        elif kind == "progress":
            self.operation_status = {**self.operation_status, "progress": values}
        elif kind in ("imported", "cloned"):
            self.operation_status = {**self.operation_status, kind: values[0]}
        elif kind == "worker_tts_settings":
            target, defaults = values
            self.worker_voice_defaults = {**self.worker_voice_defaults, ("tts", target): defaults}
        elif kind == "worker_model_settings" and values[0] in ("stt", "decision"):
            model, target, defaults = values
            self.worker_voice_defaults = {**self.worker_voice_defaults, (model, target): defaults}
        elif kind == "session_message":
            ident, message = values
            self.session_live = {**self.session_live, message.id: (ident, message)}
            if len(self.session_live) > 12:
                self.session_live = dict(list(self.session_live.items())[-12:])
        elif kind == "mic_level":
            self.mic_levels = values
        elif kind == "speaker_level":
            self.speaker_levels = values
        elif kind == "route":
            self.operation_status = {**self.operation_status, "route": values[0]}
        elif kind == "completion_finished" and self.completion_live:
            _, status, result = values
            self.completion_live = {**self.completion_live, "status": status, "complete": True,
                                    "text": result.text if result is not None else self.completion_live.get("text", "")}
            entry = {key: self.completion_live.get(key, "") for key in ("id", "model", "prompt", "text", "status")}
            entry["prompt"] = entry["prompt"][-16000:]
            entry["text"] = entry["text"][-16000:]
            self.completion_recent = (*self.completion_recent[-7:], entry)
        elif kind.startswith("completion_") and self.completion_live:
            field = kind.removeprefix("completion_")
            value = values[0]
            if field in ("text", "thinking"):
                value = (self.completion_live.get(field, "") + value)[-512 * 1024:]
            self.completion_live = {**self.completion_live, field: value}
        elif kind == "finished":
            self.operation_status = {**self.operation_status, "stage": values[0], "busy": False}
        elif kind == "status" and self.active is None:
            self.operation_status = {"stage": values[0], "busy": False}
            self.operation_session = None
        try:
            self.notify(kind, *values)
        except Exception:
            # A presentation client can disappear while an operation is running.
            pass

    def controls(self, *, phone=False):
        with self._lock:
            busy = self.active is not None
            can_stop = busy and not self.active.job.stop.is_set()
            try:
                pending = self.harness.state.delivery_record()
            except StateError:
                return Controls(busy, False, can_stop, error="Could not read the local delivery state.")
            review = f"Review the unresolved {pending[1] or 'reply provider'} delivery." if pending else ""
            return Controls(busy, not (busy or (pending and not phone) or self.closing),
                            can_stop, review)

    def previous_status(self):
        return self.harness.state.last_status()

    def attach_phone(self, gateway):
        with self._lock:
            self.gateway = gateway

    def phone_destinations(self):
        with self._lock:
            gateway = self.gateway
        receivers = gateway.receivers() if gateway is not None else ()
        return tuple(sorted(receivers, key=lambda node: (node.name.casefold(), node.ident)))

    def phone_sessions(self):
        try:
            return self.sessions.summaries(limit=100)
        except StateError:
            raise VoiceError("Could not read sessions from the laptop.") from None

    def phone_session_view(self, ident, before=None):
        with self._lock:
            session = self.sessions.get(ident)
            controls = self.controls(phone=True)
            operation = self.operation_status if self.operation_session == session.id else {}
            page, reply_id = session_page(self, session.id, before)
            return {
                "page": page,
                "label": session.config.label,
                "busy": controls.busy,
                "can_call": controls.can_call,
                "can_send": self._idle() and not controls.error and
                            (session.config.model.provider == "local" or not controls.delivery_review),
                "delivery_review": controls.delivery_review,
                "error": controls.error,
                "job": operation.get("id"),
                "reply_id": reply_id,
                "stage": operation.get("stage", ""),
            }

    def start_call(self, phone=None, *, session_id=None):
        with self._lock:
            if phone is not None and phone.closed.is_set():
                return False
            controls = self.controls(phone=phone is not None)
            if not controls.can_call:
                if self.closing:
                    message = "Voice Harness is closing."
                elif controls.busy:
                    message = "The laptop is busy. Wait for the current operation to end."
                else:
                    message = controls.error or "Review the unresolved reply request on the laptop."
                if phone is not None:
                    phone.finish(message)
                    return False
                return self._refuse(message)

            targets = self.placement.routes.copy()
            try:
                session = self.sessions.get(session_id)
                preference = (self.settings.load_routed_tts(targets["tts"])
                              if targets["tts"] not in (LOCAL, self.placement.identity.ident)
                              and not self.output.muted else None)
            except (VoiceError, StateError) as exc:
                return self._refuse(str(exc) if isinstance(exc, VoiceError) else
                                    "Could not read the local session database.", phone)
            voice = preference.synthesis if isinstance(preference, TtsChoice) else self.voice
            call_input, playback = self.call_input, self.output.apply_to(voice)
            sst_preference = self.routed_sst.get(targets["stt"])
            if isinstance(sst_preference, ModelChoice):
                call_input = replace(call_input, model=sst_preference.offer.model, threads=sst_preference.threads,
                                     stt_backend=sst_preference.offer.backend)
            desktop_output = phone is not None and self.phone_output == "desktop"
            receiver = None
            if phone is not None and isinstance(self.phone_output, str) and self.phone_output.startswith("receiver:"):
                receiver_id = self.phone_output.removeprefix("receiver:")
                receiver = self.gateway.receiver(receiver_id) if self.gateway is not None else None
                if receiver is None or receiver.closed.is_set():
                    return self._refuse(
                        "Playback receiver disconnected. Choose another output in the host’s Phone tab.", phone)
            if (desktop_output or receiver is not None) and phone.mode == "rtc" and playback.speed:
                call_input = replace(call_input, interrupt=False)
            recognition_local = targets["stt"] in (LOCAL, AUTO, self.placement.identity.ident)
            synthesis_local = targets["tts"] in (LOCAL, AUTO, self.placement.identity.ident)
            operation = CallOperation(self.settings, call_input, playback, placement=self.placement, targets=targets,
                                      phone=phone, session=self._session_conversation(session),
                                      desktop_phone_output=desktop_output, receiver=receiver,
                                      tts_preference=preference, sst_preference=sst_preference)
            keys = []
            if recognition_local:
                keys.append(recognition_key(self.settings.dictate, call_input, vulkan_directory=self.settings.fluid_vulkan))
            if playback.speed and synthesis_local:
                keys.append(self.settings.synthesis.key(playback))
            stage = "Preparing phone call" if phone is not None else "Preparing call"
            if phone is not None and controls.delivery_review:
                phone.event("issue", label="Earlier delivery unconfirmed", text=controls.delivery_review)
            if phone is not None:
                # Keep the initial paired WebSocket payload bounded independently of the transcript.
                try:
                    messages, _ = self.sessions.transcript(session.id, limit=25)
                except StateError:
                    return self._refuse("Could not read the local session transcript.", phone)
                remaining = 128 * 1024
                initial = []
                for message in reversed(messages):
                    size = len(message.body.encode("utf-8"))
                    if size > remaining:
                        break
                    remaining -= size
                    initial.append(message)
                for message in reversed(initial):
                    phone.message(message)
            self._scope_decisions(session.id)
            return self._start("Call", operation, stage, models=keys, phone=phone, receiver=receiver,
                               profile=call_profile(call_input, playback, self.settings.synthesis,
                                                    recognition_local=recognition_local, synthesis_local=synthesis_local),
                               recognition_on_demand=recognition_local and call_input.stt_on_demand,
                               muted=self.output.muted, session_id=session.id)

    def _session_conversation(self, session):
        return SessionConversation(self.sessions, session, self.settings, self.placement, self.completion,
                                   self.placement.routes["completion"], self.kindroid_cooldown,
                                   self._begin_session_turn)

    def _begin_session_turn(self, session, ident, text, mode, *, submission=None):
        with self._lock:
            self.sessions.begin(session, ident, text, mode, submission=submission)
            self.catalog_revision = uuid4().hex

    def _scope_decisions(self, ident):
        if self.decision_session != ident:
            self.decisions.clear_context()
            self.decision_session = ident

    def operator_session(self):
        with self._lock:
            current = self.sessions.get()
            return {"id": current.id, "title": current.title, "label": current.config.label,
                    "provider": current.config.model.provider, "model_id": current.config.model_id,
                    "prompt_id": current.config.prompt_id, "page": self.transcript_page(current.id),
                    "operation": self.operation_status, "controls": asdict(self.controls()),
                    "startup_error": self.startup_error, "mic": self.mic_levels, "speaker": self.speaker_levels}

    def transcript_page(self, ident, before=None):
        with self._lock:
            return session_page(self, ident, before)[0]

    def model_profiles(self):
        return self.sessions.models()

    def operator_catalog_page(self, kind, offset, revision):
        if type(offset) is not int or not 0 <= offset < 2**31:
            raise ValueError
        limit = 32
        with self._lock:
            if revision != self.catalog_revision:
                raise VoiceError("The session catalog changed. Reload its entries.")
            if kind == "sessions":
                items = self.sessions.summaries(limit=limit + 1, offset=offset)
            elif kind in ("models", "prompts"):
                read = self.sessions.models if kind == "models" else self.sessions.prompts
                items = [(ident, asdict(profile)) for ident, profile in read(limit=limit + 1, offset=offset).items()]
            else:
                raise ValueError
            return {"items": items[:limit], "next": offset + limit if len(items) > limit else None}

    def save_model_profile(self, profile, editing=None):
        with self._lock:
            self._require_session_idle()
            ident = self.sessions.save_model(profile, editing)
            self.catalog_revision = uuid4().hex
            self._publish("profiles")
            return ident

    def save_prompt_profile(self, profile, editing=None):
        with self._lock:
            self._require_session_idle()
            ident = self.sessions.save_prompt(profile, editing)
            self.catalog_revision = uuid4().hex
            self._publish("profiles")
            return ident

    def select_session(self, ident):
        with self._lock:
            self._require_session_idle()
            return self.sessions.select(ident)

    def configure_session(self, *, title=None, ident=None, model_id=None, prompt_id=None):
        with self._lock:
            self._require_session_idle()
            if ident is None:
                result = self.sessions.create(title, model_id=model_id, prompt_id=prompt_id)
                self.catalog_revision = uuid4().hex
                return result
            result = self.sessions.switch(ident, model_id=model_id, prompt_id=prompt_id)
            self.catalog_revision = uuid4().hex
            self.decisions.clear_context()
            return result

    def _require_session_idle(self):
        if not self._idle():
            raise VoiceError("Finish the current operation before changing session settings.")

    def phone_submission(self, login, ident, request_id):
        with self._lock:
            row = self.sessions.phone_submission(login, ident, request_id)
            return self._phone_receipt(row) if row is not None else None

    def _phone_receipt(self, row):
        run = self.active
        job = run.job if run is not None and run.job.work.scope.turn_id == row["id"] else None
        return {"turn": row["id"], "status": row["status"], "confirmed": bool(row["delivery_confirmed"]),
                "job": job.id if job else None}

    def send_session_text(self, ident, text, *, phone_submission=None):
        with self._lock:
            if phone_submission is not None:
                login, request_id = phone_submission
                existing = self.sessions.phone_submission(login, ident, request_id)
                if existing is not None:
                    if not isinstance(text, str) or existing["text"] != text.strip():
                        raise VoiceError("This request already has a different saved message.")
                    return self._phone_receipt(existing)
            self._require_session_idle()
            conversation = self._session_conversation(self.sessions.get(ident))
            model = conversation.session.config.model
            limit = model.local()[1].prompt_limit if model.provider == "local" else 32768
            if not isinstance(text, str) or not (1 <= len(text.strip()) <= limit):
                raise VoiceError(f"Enter a message of 1 to {limit:,} characters.")
            if conversation.cloud and self.harness.state.pending_delivery():
                raise VoiceError("Review the unresolved delivery before sending another cloud message.")
            turn = uuid4().hex
            text = text.strip()
            operation = TypedTurn(conversation, text, turn)
            profile = None if conversation.cloud else self._completion_profile(conversation.target, model.local()[0])
            self._scope_decisions(ident)
            conversation.begin(turn, text, "typed", submission=phone_submission)
            if not self._start("Session reply", operation, "Preparing session reply", session_id=ident, turn_id=turn,
                               profile=profile):
                conversation.settle(turn, "not_sent")
                if phone_submission is not None:
                    return self.phone_submission(login, ident, request_id)
                raise VoiceError("Could not start the session reply.")
            if phone_submission is not None:
                return self.phone_submission(login, ident, request_id)
            return self.active.job.id

    def play_session_reply(self, ident):
        with self._lock:
            text = self.sessions.latest_reply(self.sessions.get(ident).id)
            if not text:
                return self._refuse("This session has no completed reply to play.")
            target = self.placement.routes["tts"]
            preference = (self.settings.load_routed_tts(target)
                          if target not in (LOCAL, self.placement.identity.ident) else None)
            return self.start_preview(preference or self.voice, text, limit=MAX_REPLY)

    def refresh_session_history(self, ident):
        with self._lock:
            if not self._idle():
                raise VoiceError("Finish the current operation before refreshing Kindroid history.")
            if not isinstance(ident, str) or not ident:
                raise ValueError
            session = self.sessions.get(ident)
            if session.config.model.provider != "kindroid":
                raise VoiceError("Choose a session with a Kindroid profile to refresh its history.")
            conversation = self._session_conversation(session)
            if not self._start("Kindroid history", partial(self._refresh_kindroid_history, conversation),
                               "Loading Kindroid history", session_id=ident):
                raise VoiceError(self.operation_status["stage"])

    def _refresh_kindroid_history(self, conversation, context, stop):
        try:
            client, destination = conversation.kindroid_client()
            session = conversation.session
            after = self.sessions.kindroid_history_cursor(session.id, destination)
            page = client.history(self.settings.history_guard, stop, after=after)
            with self._lock:
                if stop.is_set() or page is None:
                    return "Kindroid history stopped."
                context.report("stage", f"Saving Kindroid history · {len(page.messages)} messages read")
                added = self.sessions.save_kindroid_history(session, destination, page)
        except StateError:
            raise VoiceError("Could not save Kindroid history to the local session database.") from None
        count = "1 new message" if added == 1 else f"{added} new messages"
        status = f"Kindroid history refreshed · {count}"
        return Outcome(status + (" · More available. Refresh again after 15 seconds." if page.more else "."))

    def start_import(self, paths):
        with self._lock:
            paths = tuple(paths)
            if paths and self._idle():
                return self._start("Recording import", partial(import_clips, self.library, paths),
                                   "Importing recordings")
            return False

    def start_clone(self, recipe):
        with self._lock:
            if not self._idle():
                return False
            try:
                recipe.validate()
            except VoiceError as exc:
                return self._refuse(str(exc))
            return self._start("Voice cloning", partial(build_preset, self.library, recipe),
                               "Preparing reference clips")

    def start_preview(self, voice, text, *, limit=4000):
        with self._lock:
            if not self._idle():
                return False
            preference = voice if isinstance(voice, TtsChoice) or voice == WORKER_DEFAULT else None
            voice = voice.synthesis if isinstance(voice, TtsChoice) else self.voice if preference else voice
            playback = self.output.apply_to(voice)
            if not playback.speed:
                return self._refuse("Expand Playback in Sessions and unmute to hear the reply.")
            text = text.strip()
            if not 1 <= len(text) <= limit:
                return self._refuse(f"Enter 1 to {limit:,} characters to play.")
            factory = self.settings.synthesis
            target = self.placement.routes["tts"]
            local = target in (LOCAL, self.placement.identity.ident)
            operation = (partial(preview_voice, factory, playback, text) if local else
                         partial(preview_voice, factory, playback, text, placement=self.placement,
                                 target=target, preference=preference))
            keys = (factory.key(playback),) if local or target == AUTO else ()
            return self._start("Voice preview", operation, "Preparing voice preview", models=keys)

    def _idle(self):
        return self.active is None and not self.closing

    def completion_routes(self):
        return self.placement.route_options("completion")

    def completion_destination(self):
        return self.placement.routes["completion"]

    def completion_catalog(self):
        target = self.completion_destination()
        offers, notice = self.completion_models(target)
        name = LOCAL if target == self.placement.identity.ident else target
        return (target, dict(self.completion_routes()).get(name, "Saved destination unavailable"),
                offers, self.completion_preferences.last.get(target), notice or self.completion_preferences.error)

    def completion_generation(self, target, offer):
        return self.completion_preferences.for_model(target, offer)

    def completion_output(self):
        def display(entry, limit):
            return {key: bounded_text(value, limit) if key in ("text", "thinking", "prompt") else value
                    for key, value in entry.items()}

        with self._lock:
            return (display(self.completion_live, 640 * 1024),
                    tuple(display(entry, 64 * 1024) for entry in self.completion_recent))

    def completion_models(self, target):
        offers, status = self.placement.model_snapshot(target, "completion")
        if status is not None and status.completion_stale:
            return offers, "Could not refresh the completion inventory. Retrying discovery."
        if offers:
            return offers, ""
        if target in (LOCAL, self.placement.identity.ident) and self.completion.error:
            return (), self.completion.error
        rows = self.placement.snapshot()
        if target in (LOCAL, AUTO, self.placement.identity.ident):
            return (), "No completion model advertised." if rows else "Checking completion models…"
        peer = self.placement.peers.get(target)
        if peer is None or "completion" not in peer.capabilities:
            return (), "The saved worker is not approved for text completion. See Routing."
        if status is not None:
            return (), f"{peer.name} advertises no text completion models."
        row = rows.get(target)
        if row is None:
            return (), f"Checking {peer.name} for text completion models…"
        return (), f"{peer.name} · {row.probe_error or 'worker unreachable'}"

    def save_completion_route(self, target):
        with self._lock:
            self.save_placement({**self.placement.routes, "completion": target})

    def save_completion_settings(self, target, offer, generation):
        with self._lock:
            if not self._idle():
                raise VoiceError("Stop the current operation before saving completion settings.")
            if offer not in self.completion_models(target)[0]:
                raise VoiceError("Choose an available completion model first.")
            self.completion_preferences.save(target, offer, generation)

    def start_completion(self, target, offer, request, *, include_history=False):
        with self._lock:
            if not self._idle():
                raise VoiceError("Finish the current operation before sending a prompt.")
            if not isinstance(request, CompletionRequest) or offer not in self.completion_models(target)[0]:
                raise VoiceError("Choose an available completion model and enter a prompt.")
            request = self.completion_conversation.prepare((target, offer), request, include_history)
            profile = self._completion_profile(target, offer)
            operation = CompletionOperation(self.placement, self.completion, target, offer, request,
                                            history_revision=self.completion_conversation.revision)
            if not self._start(COMPLETION_LABEL, operation, "Resolving completion route", profile=profile):
                raise VoiceError("Could not start text completion.")
            return self.active.job

    def _completion_profile(self, target, offer):
        ram = self.completion.resources(offer)[0] if target in (LOCAL, self.placement.identity.ident) else 0
        return ResourceProfile(resident_bytes=0, extra_bytes=ram, cpu_threads=1, advisory_memory=True,
                               basis="Estimated local completion RAM" if ram else "Routed completion dispatch")

    def stop_completion(self, *, expected_job=None):
        with self._lock:
            if self.active is not None and self.active.job.label == COMPLETION_LABEL:
                return self.stop(expected_job=expected_job)
            return False

    def clear_completion(self, *, expected_job=None):
        with self._lock:
            if expected_job is not None and expected_job != self.completion_live.get("id", ""):
                raise VoiceError("The completion changed. Review the current chat.")
            self.completion_conversation.clear()
            self.completion_live = {}
            self.completion_recent = ()
            self.stop_completion()

    def _refuse(self, message, phone=None):
        if phone is not None:
            phone.finish(message)
        self._publish("status", message)
        return False

    def _start(self, label, operation, stage, *, models=(), profile=None, recognition_on_demand=False,
               phone=None, receiver=None, muted=False, session_id=None, turn_id=None):
        try:
            job = self.harness.submit(label, profile=profile, models=models, strict_memory=self.strict_memory,
                                      recognition_on_demand=recognition_on_demand, workflow_id=session_id,
                                      turn_id=turn_id)
        except VoiceError as exc:
            return self._refuse(str(exc), phone)
        except (OSError, StateError):
            return self._refuse("Could not start the operation. Check the local state folder.", phone)
        run = RunningOperation(job, operation, phone, receiver, muted, session_id)
        self.active = run
        self.harness.telemetry.activity.stage(job.id, job.label, stage, job.work.scope)
        if receiver is not None:
            receiver.bind_call(job.stop)
        if phone is not None:
            phone.bind_call(job.stop, session_id=session_id)
            phone.say(stage)
        self._publish("started", job, stage)
        try:
            Thread(target=self._execute, args=(run,), name="voice-operation", daemon=False).start()
        except RuntimeError:
            self.harness.cancel(job)
            self._execute(run)
            return False
        return True

    def _execute(self, run):
        def report(kind, *values):
            self._report(run, kind, *values)

        context = OperationContext(self.harness, run.job, report)
        try:
            text = self.harness.execute(run.job, lambda stop: run.operation(context, stop),
                                        waiting=lambda message: report("stage", message))
        except Exception:
            text = "Could not record the operation result. Check the local state folder."
            self.harness.telemetry.activity.finish(run.job.id, "interrupted")
        with self._lock:
            if isinstance(run.operation, TypedTurn):
                try:
                    run.operation.conversation.settle(run.operation.ident, "interrupted")
                except StateError:
                    text = "Could not record the turn outcome. Check the local session database."
            if run.receiver is not None:
                run.receiver.release_call()
                if text == "Call stopped." and run.receiver.closed.is_set():
                    text = f"{run.receiver.name} playback disconnected. Choose an output before calling again."
            if run.phone is not None:
                run.phone.finish(text)
            if isinstance(run.operation, CompletionOperation):
                completion = run.operation.result
                if completion is not None and not run.job.stop.is_set() and text == completion.status():
                    operation = run.operation
                    if not self.completion_conversation.remember((operation.target, operation.offer),
                                                                 operation.history_revision,
                                                                 operation.request.prompt, completion):
                        completion = None
                else:
                    completion = None
                self._publish("completion_finished", run.job.id, text, completion)
            self.active = None
            if run.session_id is not None:
                self._publish("session_saved", run.session_id)
            self._publish("finished", text)

    def _report(self, run, kind, *values):
        with self._lock:
            if self.active is not run:
                return
            if kind == "completed_message":
                if not self.closing and self.decisions.settings.enabled:
                    self.decisions.observe(run.job.id, values[0])
                    self._publish("decision")
                return
            if (kind in ("stage", "progress") or kind.startswith("completion_")) and run.job.stop.is_set():
                return
            if kind == "stage":
                self.harness.telemetry.activity.stage(run.job.id, run.job.label, values[0], run.job.work.scope,
                                                      existing=True)
            if run.phone is not None:
                if kind == "stage":
                    run.phone.say(values[0])
                elif kind == "message":
                    run.phone.message(values[0])
                elif kind == "call_issue":
                    run.phone.event("issue", label=values[0], text=values[1])
            if kind == "call_issue":
                return
            if kind == "message" and run.session_id is not None:
                self._publish("session_message", run.session_id, *values)
                return
            self._publish(kind, *values)

    def stop(self, phone=None, *, expected_job=None):
        with self._lock:
            if (self.active is not None and (phone is None or self.active.phone is phone)
                    and (expected_job is None or self.active.job.id == expected_job)):
                self.harness.cancel(self.active.job)
                self._publish("stopping", "Stopping · waiting for the current operation")
                return True
            return False

    def close(self):
        with self._lock:
            if not self.closing:
                self.closing = True
                self.decisions.close()
                self.monitor.close()
                self.tailnet.close()
                self.placement.close()
                self.stop()

    @property
    def stopped(self):
        with self._lock:
            return self.active is None and self.decisions.stopped

    def release_models(self):
        self.harness.models.evict_idle()

    def tune_output(self, output):
        with self._lock:
            self.output = output.validate()
            run = self.active
            if run is not None and run.job.label == "Call":
                run.operation.tune(replace(output, muted=run.muted))

    def save_sst(self, call_input, strict_memory, choice=None):
        with self._lock:
            if not self._idle():
                raise VoiceError("Stop the current operation before saving SST settings.")
            view = self.routed_model("stt")
            routed = self.routed_sst
            if view is not None:
                original = self.call_input
                call_input = replace(call_input, model=original.model, stt_backend=original.stt_backend,
                                     threads=original.threads)
                if choice is not None:
                    if not view.supports(choice):
                        raise VoiceError("Choose an SST model and device currently available on this route.")
                    routed = {**routed, view.target: choice}
            self.settings.save_sst(call_input, strict_memory=strict_memory, routed=routed)
            self.routed_sst = routed
            self.call_input, self.strict_memory = call_input, strict_memory
            self.harness.models.set_recognition_idle(call_input.stt_idle if call_input.stt_on_demand else None)

    def routed_model(self, kind):
        if kind not in MODEL_SETTINGS:
            return None
        target = self.placement.routes[kind]
        if target in (LOCAL, self.placement.identity.ident):
            return None
        peer = self.placement.peers.get(target)
        name = "Automatic" if target == AUTO else peer.name if peer else "Saved worker"
        offers, status = self.placement.model_snapshot(target, kind)
        if kind == "stt":
            saved = self.routed_sst.get(target, ModelChoice(stt_offer(self.call_input), self.call_input.threads))
        else:
            settings = self.decisions.settings
            saved = settings.routed.get(target, ModelChoice(decision_offer(settings.backend)))
        return RoutedModel(target, name, offers, saved, status.model_defaults.get(kind) if status else None,
                           bool(status and kind in status.model_editable), bool(status) or target == AUTO)

    def worker_model_settings(self, kind, target, revision=None, choice=None):
        with self._lock:
            view = self.routed_model(kind)
            if (not self._idle() or view is None or view.target != target or not view.reachable
                    or view.defaults is None or (choice is not None and (
                        not view.editable or not isinstance(choice, ModelChoice) or not view.supports(choice)))):
                return self._refuse("The worker settings are unavailable for this request.")
            label = LABELS[kind]
            stage = f"Reading {label} defaults from {view.name}" if choice is None else f"Saving {label} defaults to {view.name}"
            operation = partial(self._worker_model_settings, kind, view, revision, choice)
            return self._start(f"Worker {label} settings", operation, stage)

    def _worker_model_settings(self, kind, view, revision, choice, context, stop):
        client = self.placement.peers[view.target].client
        label = LABELS[kind]
        if choice is None:
            defaults = client.status().model_defaults.get(kind)
            if defaults is None:
                raise VoiceError(f"This worker has no {label} defaults.")
            if not stop.is_set():
                context.report("worker_model_settings", kind, view.target, defaults)
            return f"{label} defaults read from {view.name}."
        if stop.is_set():
            return "Save stopped."
        try:
            defaults = client.save_model_defaults(kind, revision, choice)
        except VoiceError as exc:
            raise VoiceError(f"{exc} Reload worker settings to check the current defaults.") from None
        context.report("worker_model_settings", kind, view.target, defaults)
        return Outcome(f"{label} defaults saved to {view.name}.")

    def save_tts(self, voice):
        with self._lock:
            if not self._idle():
                raise VoiceError("Stop the current operation before saving TTS settings.")
            target = self.placement.routes["tts"]
            if target in (LOCAL, self.placement.identity.ident):
                self.settings.save_tts(voice)
                self.voice = voice
            else:
                view = self.routed_tts()
                if voice == WORKER_DEFAULT:
                    valid = view.defaults and any(item.choice.offer == view.defaults.choice.offer for item in view.voices)
                else:
                    valid = isinstance(voice, TtsChoice) and any(item.choice.offer == voice.offer for item in view.voices)
                if not valid:
                    raise VoiceError("Choose a TTS voice currently available on this route.")
                self.settings.save_routed_tts(target, voice)

    def routed_tts(self):
        target = self.placement.routes["tts"]
        if target in (LOCAL, self.placement.identity.ident):
            return None
        peer = self.placement.peers.get(target)
        name = "Automatic" if target == AUTO else peer.name if peer else "Saved worker"
        voices, status = self.placement.tts_snapshot(target)
        notice = ""
        try:
            saved = self.settings.load_routed_tts(target)
        except VoiceError as exc:
            notice, saved = str(exc), None
        if saved is None and voices:
            legacy = self.placement.displayed_legacy_tts(self.voice)
            if legacy is not None and any(item.choice.offer == legacy.offer for item in voices):
                saved = legacy
        return RoutedTts(target, name, voices, saved, status.tts_defaults if status else None,
                         bool(status and status.tts_editable), bool(status) or target == AUTO, notice)

    def save_worker_tts(self, target, revision, choice):
        with self._lock:
            view = self.routed_tts()
            if not self._idle() or view is None or view.target != target or not view.editable:
                return self._refuse("The selected worker is unavailable for editing.")
            return self._start("Worker TTS settings", partial(self._write_worker_tts, view, revision, choice),
                               f"Saving TTS defaults to {view.name}")

    def reload_worker_tts(self, target):
        with self._lock:
            view = self.routed_tts()
            if not self._idle() or view is None or view.target != target or view.defaults is None:
                return self._refuse("The selected worker is unavailable.")
            return self._start("Worker TTS settings", partial(self._read_worker_tts, view),
                               f"Reading TTS defaults from {view.name}")

    def _read_worker_tts(self, view, context, stop):
        defaults = self.placement.peers[view.target].client.status().tts_defaults
        if defaults is None:
            raise VoiceError("This worker has no saved TTS defaults.")
        if not stop.is_set():
            context.report("worker_tts_settings", view.target, defaults)
        return f"TTS defaults read from {view.name}."

    def _write_worker_tts(self, view, revision, choice, context, stop):
        if stop.is_set():
            return "Save stopped."
        client = self.placement.peers[view.target].client
        try:
            defaults = client.save_tts_defaults(revision, choice)
        except VoiceError as exc:
            raise VoiceError(f"{exc} Reload worker settings to check the current defaults.") from None
        context.report("worker_tts_settings", view.target, defaults)
        return Outcome(f"TTS defaults saved to {view.name}.")

    def save_output(self, output):
        with self._lock:
            if not self._idle():
                raise VoiceError("Stop the current operation before saving playback settings.")
            self.settings.save_output(output)
            self.output = output

    def save_phone_output(self, destination):
        with self._lock:
            self.settings.save_phone_output(destination)
            self.phone_output = destination

    def save_placement(self, routes):
        with self._lock:
            if not self._idle():
                raise VoiceError("Stop the current operation before changing placement.")
            before = self.placement.routes["decision"]
            self.placement.save(routes)
            if before != routes["decision"]:
                self.decisions.clear_context()
            self._publish("routing_saved")

    def acknowledge_delivery(self):
        with self._lock:
            if self._idle():
                try:
                    turn = self.harness.state.pending_delivery()
                    if turn:
                        self.sessions.resolve_delivery(turn)
                        self.harness.state.clear_delivery(turn)
                        self._publish("session_saved", self.sessions.get().id)
                        self._publish("status", "Delivery check recorded." if self.harness.state.pending_delivery()
                                      else "Delivery check recorded. A new call can be started.")
                except StateError:
                    self._publish("status", "Could not record the delivery check.")

    def save_decisions(self, enabled, directory, questions, backend, choice=None):
        with self._lock:
            current = self.decisions.settings
            view = self.routed_model("decision")
            routed = current.routed
            if view is not None:
                backend, directory = current.backend, current.directory
                if choice is not None:
                    if view.supports(choice):
                        routed = {**routed, view.target: choice}
                    elif enabled:
                        raise VoiceError("Choose a Jevos model and device currently available on this route.")
            if enabled:
                saved = validate_settings(True, directory, questions, backend=backend,
                                          vulkan_directory=self.decisions.vulkan_directory,
                                          check_install=self.placement.routes["decision"] in (
                                              LOCAL, self.placement.identity.ident))
                saved = replace(saved, route=current.route, office_url=current.office_url, routed=routed)
            else:
                saved = replace(current, enabled=False, backend=backend, routed=routed)
            save_settings(self.decision_path, saved)
            self.placement.directory = saved.directory
            self.decisions.configure(saved)
            return saved

    def decision_status(self, tick=None):
        settings = self.decisions.settings
        status, busy = self.decisions.status
        rows, error = None, ""
        if settings.enabled:
            try:
                tick, rows = self.decisions.history.latest(tick)
            except StateError:
                error = "Could not read the local score history."
        return DecisionStatus(settings.enabled, self.decisions.stopped, status, busy, settings.questions, tick, rows, error)
