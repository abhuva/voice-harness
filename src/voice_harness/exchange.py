"""One provider exchange shared by typed and dictated turns."""

from contextlib import nullcontext
from dataclasses import dataclass, field
from uuid import uuid4

from .contracts import Message, VoiceError
from .reply import receive_reply
from .telemetry import TurnTiming, online


@dataclass
class Exchange:
    id: str = field(default_factory=lambda: uuid4().hex)
    confirmed: bool = False
    delivery: str = "uncertain"
    timing: TurnTiming | None = None

    def claim(self, provider, state, *, session=None, continuing=False):
        try:
            if getattr(provider, "delivery_claim", True):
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

    def interrupted():
        return stop.is_set() or (interrupt is not None and interrupt.is_set())

    def delivery(value):
        sent.delivery = value
        if durable and value in ("confirmed", "not_sent"):
            state.clear_delivery(sent.id)
        if value == "confirmed":
            sent.confirmed = True
            if work:
                work.consumed(request.context)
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

    try:
        if bind is not None:
            bind(sent.id)
        with online(telemetry, f"{reply_label} connector"), record_reply(answer_id):
            receive_reply(speaker, lambda cancel: provider.send(request, cancel), stop, stage, reply_update,
                          interrupt=interrupt, delivery=delivery, complete_text=reply_complete,
                          timing=sent.timing, telemetry=telemetry, reply_label=reply_label,
                          interrupt_before_confirmation=not durable)
        if not sent.confirmed and not (stop.is_set() or (not durable and interrupted())):
            raise VoiceError(f"{reply_label} returned no reply. Check the conversation.")
    finally:
        if not sent.confirmed:
            if durable and sent.delivery == "uncertain":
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
