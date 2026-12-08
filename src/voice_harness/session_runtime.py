"""Adapt stored conversation state to speech and model operations."""

from dataclasses import dataclass, replace
from hashlib import sha256
from time import monotonic
from types import SimpleNamespace
from typing import Callable

from .completion import CompletionRequest
from .completion_work import CompletionOperation
from .contracts import DeliveryConfirmed, Message, ReplyCompleted, ReplyFailed, ReplyText, TurnRequest, VoiceError
from .exchange import Exchange, receive_exchange
from .llm import ChatClient
from .provider import KindroidClient
from .session_profiles import DEFAULT_KINDROID
from .work_types import Lineage


@dataclass(frozen=True)
class SessionConversation:
    store: object
    session: object
    settings: object
    placement: object
    completion: object
    target: str
    cooldown: dict
    begin_turn: Callable

    @property
    def cloud(self):
        return self.session.config.model.provider != "local"

    def begin(self, ident, text, mode, *, submission=None):
        self.begin_turn(self.session, ident, text, mode, submission=submission)

    def delivery_destination(self, ident, reference):
        self.store.delivery_destination(ident, reference)

    def confirm_delivery(self, ident):
        self.store.confirm_delivery(ident)

    def settle(self, ident, status, reply=None):
        self.store.settle(ident, status, reply)

    def kindroid_client(self):
        references = self.session.config.model.settings
        if references == DEFAULT_KINDROID.settings:
            key, ai_id = self.settings.credentials()
        else:
            key, ai_id = (self.settings.reply_key(references[field]) for field in ("key", "ai_id"))
        identity = sha256(ai_id.encode("utf-8")).hexdigest()
        self.store.bind_provider(self.session.id, references["ai_id"], identity)
        return KindroidClient(key, ai_id, cooldown=self.cooldown), "kindroid:" + identity

    def provider(self, context):
        config = self.session.config
        model = config.model
        if model.provider == "local":
            return LocalSessionProvider(self, context)
        if model.provider == "kindroid":
            client, destination = self.kindroid_client()
            return SimpleNamespace(label=model.name, speaker="Hannah", send=client.send,
                                   destination_ref=destination)
        profile = model.api(config.prompt)
        client = ChatClient(profile, self.settings.reply_key(profile.credential))

        def send(request, stop):
            history = self.store.history(self.session.id)
            return client.send(request, stop, history_pairs=history)

        identity = sha256(f"{profile.endpoint}\0{profile.model}\0{profile.credential}".encode()).hexdigest()
        return SimpleNamespace(label=model.name, speaker=client.speaker, send=send,
                               destination_ref="chat_api:" + identity)


class LocalSessionProvider:
    delivery_claim = False

    def __init__(self, conversation, context):
        self.conversation, self.context = conversation, context
        self.label = conversation.session.config.model.name
        self.speaker = f"LLM · {self.label}"

    def send(self, request, stop):
        conversation = self.conversation
        session = conversation.session
        offer, settings = session.config.model.local()
        try:
            payload = CompletionRequest(request.text, session.config.prompt, settings,
                                        conversation.store.history(session.id))
            scope = Lineage(session.id, self.context.job.id, request.turn_id)
            operation = CompletionOperation(conversation.placement, conversation.completion,
                                            conversation.target, offer, payload, scope=scope)

            def report(kind, value):
                if kind in ("completion_stage", "completion_budget"):
                    self.context.report("stage", value)
                elif kind == "completion_destination":
                    self.context.report("route", value)

            if request.on_submit is not None:
                request.on_submit(monotonic())
            operation(replace(self.context, report=report), stop)
        except VoiceError as exc:
            yield ReplyFailed(str(exc), "not_sent")
            return
        if operation.result is not None and not stop.is_set():
            yield DeliveryConfirmed()
            yield ReplyText(operation.result.text)
            yield ReplyCompleted()


@dataclass(frozen=True)
class TypedTurn:
    conversation: SessionConversation
    text: str
    ident: str

    def __call__(self, context, stop):
        session = self.conversation
        exchange = Exchange(id=self.ident)
        state = context.harness.state
        if stop.is_set():
            session.settle(exchange.id, "interrupted")
            return "Session reply stopped."
        try:
            provider = session.provider(context)
        except VoiceError:
            session.settle(exchange.id, "not_sent")
            raise
        exchange.claim(provider, state, session=session)
        if stop.is_set():
            exchange.abandon(state, session, provider, "interrupted")
            return "Session reply stopped."
        publish = lambda message: context.report("message", message)
        publish(Message(exchange.id, "Marc", self.text, "Sending"))
        receive_exchange(provider, None, TurnRequest(self.text, turn_id=exchange.id), exchange, state, stop,
                         lambda text: context.report("stage", text), publish, session=session,
                         completed=lambda message: context.report("completed_message", message),
                         telemetry=context.harness.telemetry)
        return "Session reply stopped." if stop.is_set() else "Session reply complete."
