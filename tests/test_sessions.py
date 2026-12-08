from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from time import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from voice_harness.application import Application
from voice_harness.completion import CompletionResult, GenerationSettings
from voice_harness.contracts import DeliveryConfirmed, Message, ReplyCompleted, ReplyFailed, ReplyText, VoiceError
from voice_harness.harness import Harness
from voice_harness.llm import ChatClient, LlmProfile
from voice_harness.monitor_operator import OperatorService
from voice_harness.node_protocol import Offer
from voice_harness.phone_audio import PhoneAudio
from voice_harness.presets import OutputSettings
from voice_harness.provider import HistoryMessage, HistoryPage
from voice_harness.session_profiles import ModelProfile
from voice_harness.session_store import PromptProfile, SessionStore
from voice_harness.settings import Settings
from voice_harness.state import State


class SessionStoreTests(unittest.TestCase):
    def test_upgraded_turns_keep_their_order_and_match_only_nearby_history(self):
        with TemporaryDirectory() as scratch:
            path = Path(scratch)
            store = SessionStore(path)
            session = store.get()
            destination = "kindroid:fixture"
            for ident, text in (("earlier", "Earlier saved turn"), ("latest", "ok")):
                store.begin(session, ident, text, "typed")
                store.delivery_destination(ident, destination)
                store.confirm_delivery(ident)
                store.settle(ident, "complete", Message(ident + "-reply", "Hannah", "Reply to " + ident))
            timestamp = int(store.get().updated_at * 1000)
            with store.connect() as db:
                # Recreate the previous schema while keeping the legacy rows.
                db.execute("DROP INDEX session_transcript_time")
                db.execute("ALTER TABLE turn DROP COLUMN transcript_time")
                db.execute("DROP TABLE kindroid_history")
                db.execute("DROP TABLE kindroid_history_cursor")
                db.execute("PRAGMA user_version = 2")
            upgraded = SessionStore(path)
            history = HistoryPage((
                HistoryMessage("unrelated-ok", timestamp - 600_000, "Marc", "API", "ok"),
                HistoryMessage("saved-ok", timestamp + 10, "Marc", "API", "ok"),
            ), timestamp + 10)
            self.assertEqual(upgraded.save_kindroid_history(session, destination, history), 1)
            messages, _ = upgraded.transcript(session.id)
            self.assertEqual([message.body for message in messages],
                             ["ok", "Earlier saved turn", "Reply to earlier", "ok", "Reply to latest"])
            self.assertEqual([message.origin for message in messages if message.body == "ok"], ["Kindroid API", "API"])

    def test_import_snapshots_switching_and_pagination(self):
        legacy = LlmProfile(name="Existing profile", system_prompt="Original system")
        with TemporaryDirectory() as scratch:
            path = Path(scratch)
            store = SessionStore(path, lambda: ({legacy.name: legacy}, legacy.name))
            session = store.get()
            self.assertEqual(session.config.prompt, "Original system")
            self.assertEqual(session.config.model.api().model, legacy.model)
            prompt_id, prompt = next(iter(store.prompts().items()))
            self.assertEqual((session.config.model_id, session.config.prompt_id), (prompt.model_id, prompt_id))
            revised = ModelProfile.with_api(replace(legacy, temperature=0.2))
            store.save_model(revised, prompt.model_id)
            store.save_prompt(replace(prompt, prompt="Revised system"), prompt_id)
            self.assertEqual(store.get(session.id).config, session.config)
            store.begin(session, "first", "Spoken input", "voice")
            store.settle("first", "complete", Message("answer", "Fixture", "First reply"))
            newer = store.switch(session.id, prompt_id=prompt_id)
            self.assertEqual(newer.config.model.api().temperature, 0.2)
            self.assertEqual(newer.config.prompt, "Revised system")
            store.begin(newer, "second", "Typed input", "typed")
            store.settle("second", "complete", Message("answer-2", "Fixture", "Second reply"))
            reopened = SessionStore(path)
            page, before = reopened.transcript(session.id, limit=1)
            self.assertIn("Profile changed to Existing profile", page[0].status)
            earlier, end = reopened.transcript(session.id, limit=1, before=before)
            self.assertEqual([message.body for message in earlier], ["Spoken input", "First reply"])
            self.assertIsNone(end)
            current = reopened.get()
            self.assertEqual((current.id, current.config), (newer.id, newer.config))
            self.assertEqual(current.created_at, session.created_at)
            self.assertGreaterEqual(current.updated_at, session.created_at)
            self.assertEqual(len(reopened.prompts()), 1)

    def test_restart_distinguishes_interruption_from_uncertain_delivery(self):
        with TemporaryDirectory() as scratch:
            path = Path(scratch)
            store = SessionStore(path)
            session = store.get()
            store.begin(session, "uncertain", "Could have been sent", "typed")
            reopened = SessionStore(path, unresolved=("uncertain",))
            reopened.begin(session, "interrupted", "Never sent", "voice")
            reopened = SessionStore(path, unresolved=("uncertain",))
            messages, _ = reopened.transcript(session.id)
            self.assertIn("Delivery unconfirmed", messages[0].status)
            self.assertIn("Interrupted", messages[1].status)
            self.assertEqual(reopened.history(session.id), ())
            reopened.resolve_delivery("uncertain")
            self.assertIn("Delivery checked", reopened.transcript(session.id)[0][0].status)

    def test_kindroid_persona_binding_and_prompt_validation(self):
        with TemporaryDirectory() as scratch:
            store = SessionStore(Path(scratch))
            ident = store.get().id
            model = next(iter(store.models()))
            with self.assertRaisesRegex(VoiceError, "Leave the system prompt empty"):
                store.save_prompt(PromptProfile("Invalid Kindroid prompt", model, "Extra prompt"))
            store.bind_provider(ident, "FIXTURE_ID", "opaque-one")
            store.bind_provider(ident, "FIXTURE_ID", "opaque-one")
            with self.assertRaisesRegex(VoiceError, "identity changed"):
                store.bind_provider(ident, "FIXTURE_ID", "opaque-two")


class SessionWorkflowTests(unittest.TestCase):
    def setUp(self):
        scratch = TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        root = Path(scratch.name)
        self.settings = Settings(root, root / "bundle")
        self.settings.save_output(OutputSettings(muted=True))
        self.finished = Event()
        self.events = []
        self.app = self.open()

    def open(self):
        def notify(kind, *values):
            self.events.append((kind, values))
            if kind == "finished":
                self.finished.set()

        app = Application(self.settings, Harness(State(self.settings.local)), notify=notify)
        self.addCleanup(self.close_app, app)
        return app

    @staticmethod
    def close_app(app):
        app.close()
        app.release_models()

    def test_restart_recovers_provider_confirmation_before_claim_cleanup(self):
        app = self.app
        session = app.sessions.get()
        app.sessions.begin(session, "confirmed-turn", "Fixture text", "typed")
        app.sessions.delivery_destination("confirmed-turn", "kindroid:fixture-destination")
        app.harness.state.claim_delivery("confirmed-turn", destination="Fixture")
        app.sessions.confirm_delivery("confirmed-turn")
        self.close_app(app)

        reopened = self.open()
        self.assertIsNone(reopened.harness.state.pending_delivery())
        messages = reopened.transcript_page(session.id)["messages"]
        self.assertIn("Sent · reply interrupted", messages[0]["status"])
        with reopened.sessions.connect() as db:
            self.assertEqual(db.execute("SELECT destination_ref FROM turn").fetchone()[0],
                             "kindroid:fixture-destination")

    def test_kindroid_history_refresh_merges_pages_and_survives_restart(self):
        app = self.app
        session = app.sessions.get()
        operator = OperatorService(app, None)
        now = int(time() * 1000)
        started, release = Event(), Event()
        read = Mock()
        with (patch.object(self.settings, "credentials", return_value=("fixture", "fixture")),
              patch("voice_harness.session_runtime.KindroidClient", return_value=read)):
            _, destination = app._session_conversation(session).kindroid_client()
            app.sessions.begin(session, "local-turn", "Typed here", "typed")
            app.sessions.delivery_destination("local-turn", destination)
            app.sessions.confirm_delivery("local-turn")
            app.sessions.settle("local-turn", "complete", Message("local-reply", "Hannah", "Replied here"))
            app.sessions.begin(session, "uncertain-turn", "Uncertain draft", "typed")
            app.sessions.settle("uncertain-turn", "uncertain")
            app.harness.state.claim_delivery("uncertain-turn", destination="Fixture")
            app.harness.state.mark_delivery_uncertain("uncertain-turn")
            first = HistoryMessage("provider-1", now - 1000, "Codex", "TK", "[CODEX]: Fixture")
            overlap = HistoryMessage("provider-2", now + 40, "Marc", "API", "Typed here")
            answer = HistoryMessage("provider-3", now + 80, "Hannah", "API", "Replied here")
            latest = HistoryMessage("provider-4", now + 10000, "Hannah", "VK", "<b>A voice reply</b>")

            def blocked_read(*_args, **_kwargs):
                started.set()
                release.wait(3)
                return HistoryPage((first, overlap, answer, latest), latest.timestamp, more=True)

            read.history.side_effect = blocked_read
            operator.dispatch("session_refresh_history", session.id)
            try:
                self.assertTrue(started.wait(3))
                self.assertEqual(app.operator_session()["operation"]["stage"], "Loading Kindroid history")
                with self.assertRaisesRegex(VoiceError, "current operation"):
                    operator.dispatch("session_refresh_history", session.id)
            finally:
                release.set()
            self.assertTrue(self.finished.wait(3))
            self.assertIn("2 new messages", app.operation_status["stage"])
            self.assertIn("More available", app.operation_status["stage"])
            self.finished.clear()
            read.history.side_effect = None
            read.history.return_value = HistoryPage((latest,), latest.timestamp)
            operator.dispatch("session_refresh_history", session.id)
            self.assertTrue(self.finished.wait(3))
            self.assertEqual(read.history.call_args.kwargs["after"], latest.timestamp)
            self.assertIn("0 new messages", app.operation_status["stage"])
            read.send.assert_not_called()
        self.assertTrue(app.harness.state.pending_delivery())
        self.close_app(app)
        resumed = self.open()
        messages = resumed.operator_session()["page"]["messages"]
        self.assertEqual([m["body"] for m in messages],
                         [first.body, overlap.body, answer.body, "Uncertain draft", latest.body])
        self.assertEqual((messages[0]["speaker"], messages[-1]["origin"]), ("Codex", "Kindroid voice"))
        _, before = resumed.sessions.transcript(session.id, limit=1)
        self.assertLess(before, 0)
        earlier = resumed.transcript_page(session.id, before)["messages"]
        self.assertEqual(earlier, messages[:-1])
        self.assertEqual(resumed.sessions.history(session.id), ((overlap.body, answer.body),))

    def test_kindroid_history_stop_discards_the_in_flight_page(self):
        session = self.app.sessions.get()
        started = Event()
        message = HistoryMessage("late", int(time() * 1000), "Hannah", "TK", "Late result")

        def finish_after_stop(_guard, stop, *, after):
            started.set()
            stop.wait(3)
            return HistoryPage((message,), message.timestamp)

        reader = SimpleNamespace(history=finish_after_stop)
        with (patch.object(self.settings, "credentials", return_value=("fixture", "fixture")),
              patch("voice_harness.session_runtime.KindroidClient", return_value=reader)):
            self.app.refresh_session_history(session.id)
            try:
                self.assertTrue(started.wait(3))
            finally:
                self.app.stop()
            self.assertTrue(self.finished.wait(3))
            _, destination = self.app._session_conversation(session).kindroid_client()
            self.assertIsNone(self.app.sessions.kindroid_history_cursor(session.id, destination))
        self.assertIn("stopped", self.app.operation_status["stage"])
        self.assertEqual(self.app.operator_session()["page"]["messages"], [])

    def test_phone_submission_retry_and_receipt_survive_restart(self):
        session = self.app.sessions.get()
        ID = "f" * 32
        login = "fixture@example.invalid"
        sent = []

        def replies(request, _stop):
            sent.append(request.text)
            yield DeliveryConfirmed()
            yield ReplyText("Synthetic reply.")
            yield ReplyCompleted()

        provider = SimpleNamespace(send=replies)
        with (patch.object(self.settings, "credentials", return_value=("fixture", "fixture")),
              patch("voice_harness.session_runtime.KindroidClient", return_value=provider)):
            accepted = self.app.send_session_text(session.id, "Fixture", phone_submission=(login, ID))
            self.assertTrue(self.finished.wait(3))
        self.close_app(self.app)

        reopened = self.open()
        receipt = reopened.send_session_text(session.id, "Fixture", phone_submission=(login, ID))
        self.assertEqual((receipt["turn"], receipt["status"], receipt["confirmed"]),
                         (accepted["turn"], "complete", True))
        self.assertEqual(reopened.phone_submission(login, session.id, ID), receipt)
        self.assertIsNone(reopened.phone_submission("other@example.invalid", session.id, ID))
        with self.assertRaisesRegex(VoiceError, "different saved message"):
            reopened.send_session_text(session.id, "Different", phone_submission=(login, ID))
        self.assertEqual(sent, ["Fixture"])

    def test_local_typed_turn_resumes_by_phone_voice_using_same_history(self):
        offer = Offer("completion", "fixture-session-model", "cpu")
        model = self.app.save_model_profile(ModelProfile.with_local("Local fixture", offer, GenerationSettings()))
        prompt = self.app.save_prompt_profile(PromptProfile("Fixture prompt", model, "Answer briefly"))
        session = self.app.configure_session(title="Shared conversation", prompt_id=prompt)
        requests = []

        def generate(selected, request, stop, report):
            self.assertEqual(selected, offer)
            requests.append(request)
            return CompletionResult(f"Synthetic answer {len(requests)}", 0.01)

        local = SimpleNamespace(name="Fixture node", client=None)
        with (patch.object(self.app.placement, "choose", return_value=local),
              patch.object(self.app.completion, "resources", return_value=(0, 0)),
              patch.object(self.app.completion, "generate", side_effect=generate)):
            job = self.app.send_session_text(session.id, "Typed first")
            self.assertTrue(self.finished.wait(3), self.events)
        view = self.app.phone_session_view(session.id)
        self.assertEqual(view["job"], job)
        self.assertFalse(view["busy"])
        self.assertTrue(view["page"]["has_reply"])
        self.assertEqual([row["body"] for row in view["page"]["messages"]], ["Typed first", "Synthetic answer 1"])
        self.assertEqual(self.app.sessions.history(session.id), (("Typed first", "Synthetic answer 1"),))
        self.close_app(self.app)
        self.finished.clear()
        resumed = self.open()
        self.assertEqual(resumed.sessions.get().id, session.id)
        phone = PhoneAudio("ptt")
        completed = Event()
        captures = []

        def capture(_microphone, _recognizer, _settings, stop, _stage, draft, *, speech_started, **_):
            if not captures:
                captures.append(True)
                speech_started()
                draft("Voice next")
                return "Voice next"
            while not stop.is_set():
                completed.wait(0.02)
            return ""

        original_settle = resumed.sessions.settle

        def settle(*args):
            original_settle(*args)
            if args[1] == "complete":
                completed.set()

        with (patch.object(resumed.placement, "choose", return_value=local),
              patch.object(resumed.completion, "generate", side_effect=generate),
              patch("voice_harness.call.capture_turn", side_effect=capture),
              patch.object(resumed.sessions, "settle", side_effect=settle)):
            self.assertTrue(resumed.start_call(phone, session_id=session.id))
            try:
                self.assertTrue(completed.wait(3), self.events)
            finally:
                resumed.stop(phone)
            self.assertTrue(self.finished.wait(3), self.events)
        self.assertEqual(requests[1].history, (("Typed first", "Synthetic answer 1"),))
        self.assertEqual(requests[1].system, "Answer briefly")
        self.assertEqual(resumed.sessions.history(session.id)[-1], ("Voice next", "Synthetic answer 2"))
        self.assertIsNone(resumed.harness.state.pending_delivery())
        self.assertIn("Typed first", [event.get("body") for event in phone.events])

    def test_kindroid_typed_turn_keeps_uncertain_claim_and_uses_references(self):
        model = self.app.save_model_profile(ModelProfile("Fixture persona", "kindroid",
                                                        {"key": "FIXTURE_KEY", "ai_id": "FIXTURE_ID"}))
        session = self.app.configure_session(title="Cloud conversation", model_id=model)
        provider = Mock()

        def reject(request, _stop):
            self.assertEqual(self.app.harness.state.pending_delivery(), request.turn_id)
            self.assertEqual(self.app.sessions.transcript(session.id)[0][0].body, "Synthetic send")
            yield ReplyFailed("Unconfirmed fixture.", "uncertain")

        provider.send.side_effect = reject
        key = {"FIXTURE_KEY": "synthetic-key", "FIXTURE_ID": "synthetic-id"}
        with (patch.object(self.settings, "reply_key", side_effect=key.__getitem__),
              patch("voice_harness.session_runtime.KindroidClient", return_value=provider) as factory):
            self.app.send_session_text(session.id, "Synthetic send")
            self.assertTrue(self.finished.wait(3), self.events)
            self.assertEqual(factory.call_args.args, ("synthetic-key", "synthetic-id"))
        self.assertIsNotNone(self.app.harness.state.pending_delivery())
        self.assertIn("Delivery unconfirmed", self.app.sessions.transcript(session.id)[0][0].status)
        view = self.app.phone_session_view(session.id)
        self.assertTrue(view["can_call"])
        self.assertFalse(view["can_send"])
        self.assertIn("unresolved", view["delivery_review"])
        with self.assertRaisesRegex(VoiceError, "unresolved delivery"):
            self.app.send_session_text(session.id, "Second send")
        self.app.acknowledge_delivery()
        self.assertIsNone(self.app.harness.state.pending_delivery())
        self.assertNotIn("synthetic-id", self.app.sessions.path.read_bytes().decode("utf-8", "ignore"))

    def test_compatible_api_receives_session_context_and_pinned_configuration(self):
        old = LlmProfile(name="Fixture API", stream=False, temperature=0.2)
        model = self.app.save_model_profile(ModelProfile.with_api(old))
        prompt = self.app.save_prompt_profile(PromptProfile("Fixture system", model, "Answer briefly"))
        session = self.app.configure_session(title="Scoped context", prompt_id=prompt)
        self.app.sessions.begin(session, "previous-voice", "Spoken previously", "voice")
        self.app.sessions.settle("previous-voice", "complete", Message("answer", "Fixture", "First reply"))
        self.app.save_model_profile(ModelProfile.with_api(replace(old, temperature=1.2)), model)
        messages = []

        def post(_manager, endpoint, key, payload, stop, **_):
            self.assertEqual(endpoint, old.endpoint)
            self.assertEqual(key, "synthetic-key")
            self.assertEqual(payload["temperature"], 0.2)
            messages.extend(payload["messages"])
            yield b'{"choices":[{"message":{"content":"Second reply."}}]}'

        def connector(profile, key):
            return ChatClient(profile, key, manager=object(), post=post)

        with (patch.object(self.settings, "reply_key", return_value="synthetic-key"),
              patch("voice_harness.session_runtime.ChatClient", side_effect=connector)):
            self.app.send_session_text(session.id, "Typed next")
            self.assertTrue(self.finished.wait(3), self.events)
        self.assertEqual(messages, [
            {"role": "system", "content": "Answer briefly"},
            {"role": "user", "content": "Spoken previously"},
            {"role": "assistant", "content": "First reply"},
            {"role": "user", "content": "Typed next"},
        ])
        self.assertEqual(self.app.sessions.history(session.id)[-1], ("Typed next", "Second reply."))
