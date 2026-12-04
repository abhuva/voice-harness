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
from voice_harness.contracts import DeliveryConfirmed, Message, ReplyCompleted, ReplyText
from voice_harness.harness import Harness
from voice_harness.phone_audio import PhoneAudio, PushToTalk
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

    def test_phone_last_reply_uses_the_handset_playback_sink(self):
        app = self.application
        app.save_output(OutputSettings(muted=False))
        session = app.sessions.get()
        app.sessions.begin(session, "fixture-turn", "Fixture prompt", "typed")
        app.sessions.settle("fixture-turn", "complete", Message("fixture-reply", "Hannah", "Fixture reply"))
        phone = PhoneAudio("playback")
        with patch("voice_harness.application.preview_voice", return_value="Voice preview finished.") as preview:
            self.assertTrue(app.play_session_reply(session.id, phone=phone))
            self.assertTrue(self.finished.wait(3), self.events)
        self.assertEqual(preview.call_args.args[2], "Fixture reply")
        self.assertEqual(preview.call_args.kwargs["playback_factory"], phone.playback)
        self.assertEqual(phone.events[-1], {"type": "ended", "text": "Voice preview finished."})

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
                    capture_started, speech_started, minimum_words, **_):
            self.assertEqual(minimum_words, 0 if isinstance(microphone, PushToTalk) else 3)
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
        phone = PhoneAudio("ptt")
        with (patch("voice_harness.call.capture_turn", side_effect=capture),
              patch("voice_harness.call_runtime.SpeechInput", return_value=desktop),
              patch("voice_harness.session_runtime.KindroidClient", return_value=provider),
              patch.object(self.settings, "credentials", return_value=("fixture", "fixture")),
              patch.object(app.decisions, "observe", side_effect=observe)):
            self.assertTrue(app.start_call())
            self.assertTrue(ready.wait(2), self.events)
            refused = PhoneAudio("ptt")
            self.assertFalse(app.start_call(refused))
            self.assertIn("busy", refused.events[-1]["text"])
            app.stop()
            self.assertTrue(self.finished.wait(2))
            self.finished.clear()
            ready.clear()
            self.assertTrue(app.start_call(PhoneAudio("rtc")))
            self.assertTrue(ready.wait(2), self.events)
            app.stop()
            self.assertTrue(self.finished.wait(2))
            self.finished.clear()
            ready.clear()
            self.assertTrue(app.start_call(phone))
            self.assertTrue(ready.wait(2), self.events)
            self.assertFalse(app.start_call())
            app.stop(refused)
            self.assertTrue(app.controls().can_stop)
            receiver.disconnect()
            self.assertTrue(self.finished.wait(2))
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
