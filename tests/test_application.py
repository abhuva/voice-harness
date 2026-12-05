from contextlib import nullcontext
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from voice_harness.application import Application
from voice_harness.contracts import DeliveryConfirmed, Message, ReplyCompleted, ReplyText, VoiceError
from voice_harness.completion_work import LABEL as COMPLETION_LABEL
from voice_harness.harness import Harness
from voice_harness.phone_audio import OUTPUT_BYTES, PhoneAudio, PushToTalk
from voice_harness.presets import OutputSettings
from voice_harness.receiver import PlaybackReceiver
from voice_harness.settings import Settings
from voice_harness.state import State


class ApplicationTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        self.settings = Settings(root, root / "bundle")
        self.settings.save_output(OutputSettings(muted=True))
        self.state = State(self.settings.local)
        self.events = []
        self.finished = Event()
        self.application = Application(self.settings, Harness(self.state), notify=self.record)
        self.addCleanup(self.close)

    def record(self, kind, *values):
        self.events.append((kind, values))
        if kind == "finished":
            self.finished.set()

    def close(self):
        self.application.close()
        deadline = monotonic() + 3
        while not self.application.stopped and monotonic() < deadline:
            Event().wait(0.01)
        self.assertTrue(self.application.stopped)
        self.application.release_models()

    def test_phone_session_view_identifies_the_latest_saved_reply(self):
        app = self.application
        session = app.sessions.get()
        self.assertIsNone(app.phone_session_view(session.id)["reply_id"])
        app.sessions.begin(session, "fixture-turn", "Fixture prompt", "typed")
        app.sessions.settle("fixture-turn", "complete", Message("fixture-reply", "Hannah", "Fixture reply"))
        app.sessions.begin(session, "next-turn", "Next fixture prompt", "typed")
        next_reply = Message("next-reply", "Hannah", "Next fixture reply")
        latest = app.sessions._latest_reply

        def finish_between_reads(*args):
            app.sessions.settle("next-turn", "complete", next_reply)
            return latest(*args)

        with patch.object(app.sessions, "_latest_reply", side_effect=finish_between_reads):
            view = app.phone_session_view(session.id)
        self.assertEqual(view["reply_id"], "fixture-reply")
        self.assertNotIn(next_reply.id, [row["id"] for row in view["page"]["messages"]])
        latest_view = app.phone_session_view(session.id)
        self.assertEqual(latest_view["reply_id"], next_reply.id)
        self.assertEqual(latest_view["page"]["messages"][-1]["id"], next_reply.id)

    def test_operator_catalog_pages_and_rejects_an_outdated_revision(self):
        app = self.application
        model = app.sessions.get().config.model_id
        for index in range(35):
            app.configure_session(title=f"Fixture session {index}", model_id=model)
        revision = app.catalog_revision
        first = app.operator_catalog_page("sessions", 0, revision)
        second = app.operator_catalog_page("sessions", first["next"], revision)
        self.assertEqual((len(first["items"]), len(second["items"]), second["next"]), (32, 4, None))
        self.assertEqual(len({row["id"] for row in first["items"] + second["items"]}), 36)
        app.configure_session(title="New fixture session", model_id=model)
        with self.assertRaisesRegex(VoiceError, "catalog changed"):
            app.operator_catalog_page("sessions", 32, revision)

    def test_completion_stop_rejects_a_replaced_job(self):
        app = self.application
        job = SimpleNamespace(id="new", label=COMPLETION_LABEL, stop=Event())
        with (patch.object(app, "active", SimpleNamespace(job=job)),
              patch.object(app.harness, "cancel", side_effect=lambda run: run.stop.set())):
            self.assertFalse(app.stop_completion(expected_job="old"))
            self.assertFalse(job.stop.is_set())
            self.assertTrue(app.stop_completion(expected_job="new"))
            self.assertTrue(job.stop.is_set())

    def test_desktop_and_phone_run_headless_with_one_slot_and_matching_disconnect(self):
        app = self.application
        desktop = Mock()
        desktop.open.return_value = nullcontext()
        receiver = PlaybackReceiver("65860c36-3982-4c35-b7f9-02e0b0051938", "Fixture speaker", None)
        app.save_phone_output(f"receiver:{receiver.ident}")
        app.attach_phone(SimpleNamespace(receiver=lambda key: receiver if key == receiver.ident else None))
        seen_inputs = set()
        empty = Event()

        def capture(microphone, _recognize, _settings, stop, _stage, draft, *,
                    capture_started, speech_started, minimum_words, finish_words, **_):
            self.assertEqual(minimum_words, 0 if isinstance(microphone, PushToTalk) else 3)
            self.assertEqual(finish_words, 3 if microphone is desktop else 0)
            if microphone not in seen_inputs:
                seen_inputs.add(microphone)
                capture_started()
                speech_started()
                draft("Synthetic dictation")
                return "Synthetic dictation"
            deadline = monotonic() + 3
            while not stop.is_set() and monotonic() < deadline:
                empty.wait(0.01)
            return ""

        def reply(request, _stop):
            self.assertIsNotNone(self.state.pending_delivery())
            sent.append(request.text)
            yield DeliveryConfirmed()
            yield ReplyText("Synthetic reply.")
            yield ReplyCompleted()

        ready = Event()
        sent = []
        observed = []

        def observe(workflow, message):
            observed.append((workflow, message))
            if message.body == "Synthetic reply.":
                ready.set()

        app.decisions.configure(replace(app.decisions.settings, enabled=True))
        provider = SimpleNamespace(label="Fixture", send=reply)
        retain_reply = Mock()
        phone = PhoneAudio("ptt", retain_reply=retain_reply)
        # The completion event includes the durable session write on the call worker.
        event_timeout = 10
        with (patch("voice_harness.call.capture_turn", side_effect=capture),
              patch("voice_harness.call_runtime.SpeechInput", return_value=desktop),
              patch("voice_harness.session_runtime.KindroidClient", return_value=provider),
              patch.object(self.settings, "credentials", return_value=("fixture", "fixture")),
              patch.object(app.decisions, "observe", side_effect=observe)):
            self.assertTrue(app.start_call())
            self.assertTrue(ready.wait(event_timeout), self.events)
            refused = PhoneAudio("ptt")
            self.assertFalse(app.start_call(refused))
            self.assertIn("busy", refused.events[-1]["text"])
            app.stop()
            self.assertTrue(self.finished.wait(event_timeout), self.events)
            self.finished.clear()
            ready.clear()
            self.assertTrue(app.start_call(PhoneAudio("rtc")))
            self.assertTrue(ready.wait(event_timeout), self.events)
            app.stop()
            self.assertTrue(self.finished.wait(event_timeout), self.events)
            self.finished.clear()
            ready.clear()
            self.assertTrue(app.start_call(phone))
            self.assertTrue(ready.wait(event_timeout), self.events)
            clip = bytes(OUTPUT_BYTES)
            phone.save_replay("fixture-reply", clip)
            retain_reply.assert_called_once_with(app.sessions.get().id, "fixture-reply", clip)
            self.assertFalse(app.start_call())
            app.stop(refused)
            self.assertTrue(app.controls().can_stop)
            receiver.disconnect()
            self.assertTrue(self.finished.wait(event_timeout), self.events)
        self.assertEqual(sent, ["Synthetic dictation"] * 3)
        self.assertIn("Fixture speaker playback disconnected", phone.events[-1]["text"])
        self.assertEqual([msg.body for _, msg in observed], ["Synthetic dictation", "Synthetic reply."] * 3)
        self.assertEqual(len({workflow for workflow, _ in observed}), 3)
        self.assertIsNone(self.state.pending_delivery())

    def test_phone_starts_with_unresolved_delivery_after_restart(self):
        self.state.claim_delivery("uncertain-fixture")
        app = Application(self.settings, Harness(State(self.settings.local)))
        self.addCleanup(app.close)
        with patch("voice_harness.application.CallOperation") as operation:
            operation.return_value.return_value = "Fixture ended."
            self.assertFalse(app.start_call())
            phone = PhoneAudio("ptt")
            self.assertTrue(app.start_call(phone))
            self.assertEqual(phone.events[0]["label"], "Earlier delivery unconfirmed")
            operation.assert_called_once()
            self.assertTrue(phone.finished.wait(2))
        self.assertEqual(app.harness.state.pending_delivery(), "uncertain-fixture")
        self.assertFalse(app.controls().can_call)
        app.acknowledge_delivery()
        self.assertTrue(app.controls().can_call)

    def test_startup_loads_local_session_without_reading_provider_history(self):
        self.settings.env_file.touch()
        with patch("voice_harness.session_runtime.KindroidClient") as provider:
            app = Application(self.settings, Harness(State(self.settings.local)))
            self.addCleanup(app.close)
            self.assertEqual(app.sessions.get().config.model.name, "Kindroid")
            provider.assert_not_called()

    def test_presentation_failure_does_not_interrupt_work(self):
        def notify(kind, *values):
            if kind in ("started", "stage"):
                raise RuntimeError("Fixture presenter disconnected")
            self.record(kind, *values)

        def operation(context, _stop):
            context.report("stage", "Fixture stage")
            return "Fixture finished."

        self.application.notify = notify
        with patch("voice_harness.application.CallOperation", return_value=operation):
            self.assertTrue(self.application.start_call())
            self.assertTrue(self.finished.wait(2))
        self.assertEqual(self.state.last_status(), "Fixture finished.")
        self.assertTrue(self.application.controls().can_call)
