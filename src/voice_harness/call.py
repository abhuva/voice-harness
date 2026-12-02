"""Own a call, including one incoming draft while the prior reply is active."""

from contextlib import nullcontext
from dataclasses import dataclass, field
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from uuid import uuid4

from .contracts import Message, MicrophoneDropout, TurnRequest, VoiceError
from .dictation import capture_turn
from .exchange import Exchange, receive_exchange
from .telemetry import TurnTiming, online
from .work_types import Lineage


@dataclass
class Turn(Exchange):
    started: Event = field(default_factory=Event)
    reply_done: Event = field(default_factory=Event)
    draft: str = ""
    submitted: bool = False
    waited_for_delivery: bool = False


def run_call(microphone, open_recognizer, speaker, provider, state, settings, stop, stage, publish, ready,
             *, work=None, completed=lambda _message: None, continue_after_failure=False,
             issue=lambda *_: None, record_reply=lambda _: nullcontext(), session=None, minimum_words=0):
    """Own devices and turn order and obtain a recognizer for each utterance."""
    if not stop.is_set():
        stage("Opening microphone")
        telemetry = work.harness.telemetry if work else None
        with microphone.open(), online(telemetry, "Call orchestrator", "Microphone / speech detection"):
            ready()
            _conversation(microphone, open_recognizer, speaker, provider, state, settings, stop, stage,
                          publish, work, completed, telemetry, continue_after_failure, issue, record_reply, session,
                          minimum_words)


def _conversation(microphone, open_recognizer, speaker, provider, state, settings, stop, stage,
                  publish, work, completed, telemetry, continue_after_failure, issue, record_reply, session,
                  minimum_words):
    closing = Event()
    capture_failed = Event()
    previous = None

    class CallStop:
        def is_set(self):
            return stop.is_set() or closing.is_set() or capture_failed.is_set()

    cancel = CallStop()

    def collect(turn):
        capturing = False

        def capture_stage(message):
            if not cancel.is_set() and (turn.started.is_set() or turn.reply_done.is_set()):
                stage(message)

        def capture_started():
            nonlocal capturing
            capturing = True
            if work:
                work.activity("dictation", True)

        def speech_started():
            turn.started.set()
            if work:
                scope = work.job.work.scope
                telemetry.add_turn(Lineage(scope.workflow_id, scope.job_id, turn.id), turn.timing)

        def draft(text):
            turn.draft = text
            publish(Message(turn.id, "Marc", text, "Dictating"))

        def recognize(stop_token, status):
            return open_recognizer(turn.id, stop_token, status)

        try:
            while not cancel.is_set():
                capturing = False
                turn.timing = TurnTiming() if telemetry is not None else None
                try:
                    text = capture_turn(microphone, recognize, settings, cancel, capture_stage, draft,
                                        capture_started=capture_started, speech_started=speech_started,
                                        reply_pending=lambda: not turn.reply_done.is_set(),
                                        minimum_words=minimum_words, timing=turn.timing)
                except MicrophoneDropout:
                    publish(Message(turn.id, "Marc", turn.draft, "Not sent · microphone dropout"))
                    turn.id, turn.draft = uuid4().hex, ""
                    continue
                finally:
                    if work and capturing:
                        work.activity("dictation", False)
                if text:
                    if not turn.reply_done.is_set():
                        turn.waited_for_delivery = True
                        stage("Draft ready · waiting for the earlier reply to settle")
                    return text
            return ""
        except Exception:
            capture_failed.set()
            raise

    pending = Turn()
    pending.reply_done.set()
    with ThreadPoolExecutor(max_workers=1, thread_name_prefix="call-mic") as microphone_worker:
        incoming = microphone_worker.submit(collect, pending)
        try:
            while not stop.is_set():
                text = incoming.result()
                if cancel.is_set():
                    break
                reply_label = getattr(provider, "label", "Kindroid")
                if session:
                    session.begin(pending.id, text, "voice")
                pending.claim(provider, state, session=session, continuing=continue_after_failure)
                if cancel.is_set():
                    pending.abandon(state, session, provider, "interrupted")
                    break

                previous = pending
                previous.submitted = True
                publish(Message(previous.id, "Marc", text, "Sending"))
                stage(f"Waiting for {reply_label}" + (" · speak to interrupt" if settings.interrupt else ""))
                if previous.waited_for_delivery:
                    microphone.discard_buffered()
                pending = Turn()
                incoming = microphone_worker.submit(collect, pending)
                interrupt = pending.started if settings.interrupt else None
                try:
                    attempted = False
                    try:
                        with (work.reply(previous.id) if work else nullcontext()) as context:
                            timing = previous.timing
                            request = TurnRequest(
                                text, context.refs if context else (), context.read if context else None,
                                on_submit=(lambda at: timing.mark("send", at)) if timing else None,
                                on_first_text=(lambda: timing.mark("first_text")) if timing else None,
                                turn_id=previous.id,
                            )
                            attempted = True
                            receive_exchange(provider, speaker, request, previous, state,
                                             cancel, stage, publish, interrupt=interrupt, work=work,
                                             completed=completed, telemetry=telemetry, record_reply=record_reply,
                                             continuing=continue_after_failure, session=session)
                            if work and getattr(provider, "delivery_claim", True) and not previous.confirmed:
                                raise VoiceError("Delivery was interrupted. Review the conversation.")
                    except Exception as exc:
                        if not attempted:
                            previous.abandon(state, session, provider)
                            publish(Message(previous.id, "Marc", text, "Not sent"))
                        if not cancel.is_set():
                            if not (continue_after_failure and attempted and isinstance(exc, VoiceError)):
                                raise
                            if previous.confirmed:
                                issue("Reply interrupted", "Your message was sent. The reply or its audio ended early.")
                            elif previous.delivery == "not_sent":
                                issue("Not sent", str(exc))
                            else:
                                issue("Delivery unconfirmed", f"Check {reply_label} for this turn when convenient.")
                finally:
                    pending.reply_done.set()
                if not cancel.is_set() and not pending.started.is_set():
                    stage("Listening · waiting for speech")
        finally:
            closing.set()
            # Join the mic and decoder before publishing their last visible draft status.
            # An exception surfaced from the exchange or incoming.result() stays the primary error.
            try:
                incoming.result()
            except Exception:
                pass
            if pending.draft and not pending.submitted:
                held = previous is not None and previous.delivery == "uncertain"
                status = "Held · check earlier delivery" if held else "Not sent"
                publish(Message(pending.id, "Marc", pending.draft, status))
