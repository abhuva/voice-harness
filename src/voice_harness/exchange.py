"""One provider exchange shared by typed and dictated turns."""

from contextlib import closing, contextmanager, nullcontext
from dataclasses import dataclass, field, replace
from uuid import uuid4

from .contracts import Message, VoiceError
from .reply import receive_reply
from .telemetry import TurnTiming, online


@dataclass
class Exchange:
    id: str = field(default_factory=lambda: uuid4().hex)
    confirmed: bool = False
    attempted: bool = False
    delivery: str = "uncertain"
    timing: TurnTiming | None = None

    def claim(self, provider, state, *, session=None, continuing=False):
        try:
            if getattr(provider, "delivery_claim", True):
                if session:
                    session.delivery_destination(self.id, getattr(provider, "destination_ref", None))
                state.claim_delivery(self.id, destination=getattr(provider, "label", "Kindroid"),
                                     allow_unresolved=continuing)
        except Exception:
            if session:
                session.settle(self.id, "not_sent")
            raise

    def abandon(self, state, session, provider, status="not_sent"):
        if getattr(provider, "delivery_claim", True):
            state.clear_delivery(self.id)
        self.delivery = "not_sent"
        if session:
            session.settle(self.id, status)


def receive_exchange(provider, speaker, request, sent, state, stop, stage, publish, *,
                     interrupt=None, work=None, completed=lambda _: None, telemetry=None,
                     record_reply=lambda _: nullcontext(), continuing=False, session=None):
    bind = getattr(speaker, "set_turn", None)
    answer_id = uuid4().hex
    reply_label = getattr(provider, "label", "Kindroid")
    reply_speaker = getattr(provider, "speaker", "Hannah")
    durable = getattr(provider, "delivery_claim", True)
    status = "failed"
    refs = request.context

    def interrupted():
        return stop.is_set() or (interrupt is not None and interrupt.is_set())

    def delivery(value):
        if value == "confirmed" and durable and session:
            session.confirm_delivery(sent.id)
        sent.delivery = value
        sent.confirmed = value == "confirmed"
        if durable and value in ("confirmed", "not_sent"):
            state.clear_delivery(sent.id)
        if value == "confirmed":
            if work:
                work.consumed(refs)
            message = Message(sent.id, "Marc", request.text, "Sent")
            publish(message)
            completed(message)

    def reply_update(body, value):
        publish(Message(answer_id, reply_speaker, body, value))

    def reply_complete(body):
        nonlocal status
        message = Message(answer_id, reply_speaker, body)
        if session:
            session.settle(sent.id, "complete", message)
        status = "complete"
        completed(message)

    @contextmanager
    def connect(cancel):
        nonlocal refs
        with (work.reply(sent.id) if work else nullcontext()) as context, online(telemetry, f"{reply_label} connector"):
            scoped = request
            if context is not None:
                refs = context.refs
                scoped = replace(request, context=refs, read_context=context.read)

            def settle(outcome):
                if context is not None:
                    context.outcome = outcome

            sent.attempted = True
            with closing(provider.send(scoped, cancel)) as stream:
                yield stream, settle

    try:
        if bind is not None:
            bind(sent.id)
        with record_reply(answer_id):
            receive_reply(speaker, None, stop, stage, reply_update,
                          interrupt=interrupt, delivery=delivery, complete_text=reply_complete,
                          timing=sent.timing, telemetry=telemetry, reply_label=reply_label,
                          interrupt_before_confirmation=not durable, connect=connect,
                          playback_job=(lambda cancel: work.playback(sent.id, cancel)) if work else
                          (lambda _cancel: nullcontext()))
        if not sent.confirmed and not (stop.is_set() or (not durable and interrupted())):
            raise VoiceError(f"{reply_label} returned no reply. Check the conversation.")
    finally:
        if not sent.confirmed:
            if not sent.attempted:
                sent.abandon(state, session, provider)
                status, label = "not_sent", "Not sent"
            elif durable and sent.delivery == "uncertain":
                state.mark_delivery_uncertain(sent.id)
                status = "uncertain"
                label = "Delivery unconfirmed" if continuing else "Check delivery"
            else:
                status = "interrupted" if interrupted() else "not_sent"
                label = "Interrupted" if interrupted() else "Not sent"
            publish(Message(sent.id, "Marc", request.text, label))
        elif status != "complete" and interrupted():
            status = "interrupted"
        if session and status != "complete":
            session.settle(sent.id, status)
