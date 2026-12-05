from contextlib import nullcontext
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from time import sleep
from types import SimpleNamespace
import unittest
from unittest.mock import ANY, Mock, patch

import numpy as np

from voice_harness.call import run_call
from voice_harness.contracts import CallInput, MicrophoneDropout, TurnRequest, VoiceError
from voice_harness.echo import FRAME_SAMPLES
from voice_harness.reply import receive_reply
from voice_harness.provider import KindroidClient, PostRejected, reply_events
from voice_harness.state import State
from voice_harness.speech_input import SpeechInput


class CallTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name)
        self.state = State(self.path)
        self.stop = Event()
        self.recognizer, self.microphone, self.speaker, self.provider = (Mock() for _ in range(4))
        self.microphone.open.return_value = nullcontext()
        self.messages, self.played, self.completed = [], [], []
        self.first_played = Event()
        self.speaker.speak.side_effect = self.play
        self.block = np.ones((1600, 1), dtype="int16")

    def play(self, take, token, _stage):
        while piece := take(token):
            self.played.append(piece)
            self.first_played.set()

    def run_call(self, speaker=True, *, hands_free=False):
        provider = SimpleNamespace(send=lambda request, stop: reply_events(self.provider.send(request.text, stop), stop))
        run_call(self.microphone, lambda *_: nullcontext(self.recognizer), self.speaker if speaker else None, provider,
                 self.state, CallInput(chunk=0.2, paragraph=0.4), self.stop, Mock(),
                 self.messages.append, Mock(), completed=self.completed.append, hands_free=hands_free)

    def capture_one(self, settings, stop, stage, accept, *, speech_started, reply_pending):
        self.assertEqual(settings.finish, 4.0)
        speech_started(reply_pending())
        for gap in (4, 2):
            accept(self.block, True)
            for _ in range(gap):
                accept(self.block * 0, False)
        return True

    def test_two_turns_use_replacement_workers_with_no_overlap_in_sends(self):
        captures = 0
        finished = [Event(), Event()]
        plays = 0

        def play(take, token, stage):
            nonlocal plays
            self.play(take, token, stage)
            finished[plays].set()
            plays += 1

        def capture(settings, stop, stage, accept, **hooks):
            nonlocal captures
            captures += 1
            if captures > 1:
                self.assertTrue(finished[captures - 2].wait(2))
            if captures == 3:
                self.stop.set()
                return False
            # This is a normal turn. Let the prior reply finish settling.
            if captures == 2:
                for _ in range(200):
                    if not hooks["reply_pending"]():
                        break
                    self.stop.wait(0.01)
                self.assertFalse(hooks["reply_pending"]())
            return self.capture_one(settings, stop, stage, accept, **hooks)

        self.speaker.speak.side_effect = play

        def stream(_text, _token):
            self.assertIsNotNone(self.state.pending_delivery())
            self.first_played.clear()
            yield "First sentence. "
            self.assertTrue(self.first_played.wait(2))
            yield "Next line\nLast fragment"

        self.microphone.capture.side_effect = capture
        self.recognizer.transcribe.side_effect = ["Hello", "First", "Hello", "Again"]
        self.provider.send.side_effect = stream
        self.run_call()
        self.assertEqual(self.played, ["First sentence.", "Next line", "Last fragment"] * 2)
        self.assertEqual([m.body for m in self.completed], [
            "Hello\n\nFirst", "First sentence. Next line\nLast fragment",
            "Hello\n\nAgain", "First sentence. Next line\nLast fragment",
        ])
        self.assertEqual([call.args[0] for call in self.provider.send.call_args_list],
                         ["Hello\n\nFirst", "Hello\n\nAgain"])
        self.recognizer.prepare.assert_not_called()
        self.recognizer.close.assert_not_called()
        self.speaker.prepare.assert_not_called()
        self.speaker.close.assert_not_called()
        self.assertIsNone(self.state.pending_delivery())

    def test_large_mic_gap_preserves_the_draft_and_sends_it_on_the_same_turn(self):
        device, processor = Mock(), Mock()
        device.open.return_value = nullcontext()
        processor.clean.side_effect = lambda samples, at: (samples, 1.0, False)
        microphone = SpeechInput(device, processor, Mock())
        draft_ready = Event()
        input_drained = Event()
        pattern = ([(4000, 0)] * 20 + [(0, 0)] * 10 +
                   [(6200, 65)] + [(6200, 0)] * 29 + [(0, 0)] * 90)
        frames = iter(enumerate(pattern))

        def read(stop):
            if self.stop.wait(0.001) or stop.is_set():
                return None
            item = next(frames, None)
            if item is None:
                # The next capture can drain the quiet tail while the reply is pending.
                input_drained.set()
                self.assertTrue(self.stop.wait(2), "The recovered turn did not finish")
                return None
            index, (amplitude, missing) = item
            if index == 30:
                self.assertTrue(draft_ready.wait(2))
            return np.full((FRAME_SAMPLES, 1), amplitude, dtype=np.int16), index / 100, missing

        def transcribe(samples):
            return {4000: "Keep these words", 6200: "and these too"}.get(samples.max(), "")

        def update(message):
            self.messages.append(message)
            if message.body == "Keep these words" and message.status == "Dictating":
                draft_ready.set()
            if message.body == "Reply to recovered turn." and message.status == "":
                self.stop.set()

        def respond(*_):
            self.assertTrue(input_drained.wait(2), "The microphone did not drain the quiet tail")
            yield "Reply to recovered turn."

        device.read.side_effect = read
        self.recognizer.transcribe.side_effect = transcribe
        self.provider.send.side_effect = respond
        provider = SimpleNamespace(send=lambda req, stop: reply_events(self.provider.send(req.text, stop), stop))
        run_call(microphone, lambda *_: nullcontext(self.recognizer), None, provider, self.state,
                 CallInput(chunk=0.1, finish=0.4), self.stop, Mock(), update, Mock(),
                 completed=self.completed.append, hands_free=True)

        recovered = "Keep these words [...] and these too"
        self.provider.send.assert_called_once_with(recovered, ANY)
        drafts = [m for m in self.messages if m.status == "Dictating"]
        self.assertIn("Keep these words [...]", [m.body for m in drafts])
        sent = next(m for m in self.messages if m.status == "Sent")
        self.assertEqual({m.id for m in drafts}, {sent.id})
        self.assertEqual([m.body for m in self.completed], [recovered, "Reply to recovered turn."])
        self.assertIsNone(self.state.pending_delivery())
        device.open.assert_called_once()

    def test_dropout_in_next_turn_preserves_the_earlier_delivery_check(self):
        first_post, discarded = Event(), Event()
        captures = 0

        def capture(settings, stop, stage, accept, **hooks):
            nonlocal captures
            captures += 1
            if captures == 1:
                return self.capture_one(settings, stop, stage, accept, **hooks)
            if captures == 2:
                self.assertTrue(first_post.wait(2))
                hooks["speech_started"](hooks["reply_pending"]())
                raise MicrophoneDropout("Fixture audio loss.")
            self.assertTrue(discarded.is_set())
            while not stop.is_set():
                self.stop.wait(0.01)
            return False

        def stream(text, token):
            original = self.state.pending_delivery()
            first_post.set()
            self.assertTrue(discarded.wait(2))
            self.assertEqual(self.state.pending_delivery(), original)
            self.assertFalse(token.is_set())
            yield "Acknowledged."

        class Messages(list):
            def append(messages, message):
                super().append(message)
                if message.status == "Not sent · microphone dropout":
                    discarded.set()
                if message.status == "Sent":
                    self.stop.set()

        self.messages = Messages()
        self.microphone.capture.side_effect = capture
        self.recognizer.transcribe.return_value = "First turn"
        self.provider.send.side_effect = stream
        self.run_call(speaker=False)
        self.provider.send.assert_called_once()
        self.assertIsNone(self.state.pending_delivery())

    def test_failed_send_leaves_one_durable_claim_and_preserves_message(self):
        self.microphone.capture.side_effect = self.capture_one
        self.recognizer.transcribe.return_value = "Hello"
        self.provider.send.side_effect = VoiceError("Delivery is uncertain.")
        with self.assertRaisesRegex(VoiceError, "uncertain"):
            self.run_call()
        self.provider.send.assert_called_once()
        checked = next(message for message in self.messages if message.status == "Check delivery")
        restarted = State(self.path)
        self.assertEqual(restarted.pending_delivery(), checked.id)
        with self.assertRaises(VoiceError):
            restarted.claim_delivery("second-turn")

    def test_kindroid_rate_limit_refuses_new_turn_without_post_during_cooldown(self):
        client = KindroidClient.__new__(KindroidClient)
        client.key, client.kin, client.manager, client.cooldown = "fixture-key", "fixture-kin", None, {}

        def limited():
            yield from ()
            rejection = PostRejected(429)
            rejection.retry_after = "30"
            raise rejection

        with patch("voice_harness.provider.stream_reply", return_value=limited()) as stream:
            first = list(client.send(TurnRequest("First"), self.stop))
            later = list(client.send(TurnRequest("A distinct later turn"), self.stop))
            stream.assert_called_once()
        self.assertEqual(first[0].delivery, "not_sent")
        self.assertEqual(later[0].delivery, "not_sent")
        self.assertIn("rate limited", later[0].message)

    def test_stop_in_capture_sends_nothing(self):
        def capture(settings, stop, stage, accept, **hooks):
            self.stop.set()
            return False

        self.microphone.capture.side_effect = capture
        self.run_call(speaker=False)
        self.provider.send.assert_not_called()
        self.assertIsNone(self.state.pending_delivery())
        self.speaker.prepare.assert_not_called()

    def test_idle_turn_requires_three_words_in_one_phrase_and_keeps_following_audio(self):
        device, processor = Mock(), Mock()
        device.open.return_value = nullcontext()
        processor.clean.side_effect = lambda samples, at: (samples, 1.0, False)
        microphone = SpeechInput(device, processor, Mock())
        # Two short phrases separated by a chunk pause, then a full finish pause.
        # The next attempt confirms at three words and keeps its one-word tail.
        opening = [700] * 20 + [0] * 50
        following = ([0] * 200 + [1000] * 20 + [0] * 30 + [2000] * 20 + [0] * 80
                     + [3000] * 20 + [0] * 30 + [4000] * 20 + [0] * 90)
        listening_again = Event()
        recognized = []

        def levels():
            yield from opening
            for _ in range(2000):
                if listening_again.is_set() or self.stop.wait(0.001):
                    break
                yield 0
            else:
                self.fail("The opening turn did not finish")
            yield from following
            for _ in range(2000):
                if self.stop.wait(0.001):
                    return
                yield 0
            self.fail("The confirmed turn did not finish")

        frames = enumerate(levels())

        def read(stop):
            if self.stop.wait(0.001) or stop.is_set():
                return None
            for index, level in frames:
                return np.full((FRAME_SAMPLES, 1), level, dtype=np.int16), index / 100, 0
            while not stop.is_set():
                self.stop.wait(0.01)
            return None

        transcripts = {700: "Starting our call", 1000: "Yeah…", 2000: "Oh, mhm.",
                       3000: "Hello from here", 4000: "Hannah"}

        def transcribe(samples):
            transcript = transcripts.pop(int(samples.max()), "")
            if transcript:
                recognized.append(transcript)
            return transcript

        def send(request, token):
            self.assertIsNotNone(self.state.pending_delivery())
            self.provider.send(request.text)
            reply = "Ready." if request.text == "Starting our call" else "I hear you."
            return reply_events((text for text in [reply]), token)

        def publish(message):
            self.messages.append(message)
            if message.body == "I hear you." and message.status == "":
                self.stop.set()

        device.read.side_effect = read
        self.recognizer.transcribe.side_effect = transcribe
        stages = []

        def stage(text):
            stages.append(text)
            if text == "Listening · waiting for speech" and any(m.body == "Ready." for m in self.messages):
                listening_again.set()

        run_call(microphone, lambda *_: nullcontext(self.recognizer), None, SimpleNamespace(send=send), self.state,
                 CallInput(chunk=0.2, finish=0.5), self.stop, stage, publish, Mock(), hands_free=True)

        self.assertEqual(recognized, ["Starting our call", "Yeah…", "Oh, mhm.", "Hello from here", "Hannah"])
        self.assertEqual([call.args[0] for call in self.provider.send.call_args_list],
                         ["Starting our call", "Hello from here Hannah"])
        self.assertEqual([m.body for m in self.messages if m.status == "Dictating"],
                         ["Starting our call", "Hello from here", "Hello from here Hannah"])
        self.assertIn("Listening · checking for 3 words in one phrase", stages)
        self.assertIsNone(self.state.pending_delivery())
        device.open.assert_called_once()

    def test_cancel_before_reply_has_no_retry_and_marks_delivery_uncertain(self):
        self.microphone.capture.side_effect = self.capture_one
        self.recognizer.transcribe.return_value = "Hello"

        def stream(_text, _token):
            self.stop.set()
            yield from ()

        self.provider.send.side_effect = stream
        self.run_call(speaker=False)
        self.provider.send.assert_called_once()
        self.assertIsNotNone(self.state.pending_delivery())

    def interrupt_fixture(self, trigger, *, overlap=None):
        captures = 0
        self.recognizer.transcribe.side_effect = ["First", "message", "New", "speech"]

        def capture(settings, cancel, stage, accept, **hooks):
            nonlocal captures
            captures += 1
            if captures == 2:
                self.assertTrue(trigger.wait(2))
                self.assertTrue(hooks["reply_pending"]())
                if overlap is not None:
                    return overlap.capture(replace(settings, finish=0.8), cancel, stage, accept, **hooks)
            if captures >= 3:
                while not cancel.is_set():
                    self.stop.wait(0.01)
                return False
            return self.capture_one(settings, cancel, stage, accept, **hooks)

        self.microphone.capture.side_effect = capture
        self.draft_ready = Event()

        class Messages(list):
            def append(messages, message):
                super().append(message)
                if message.body == "New\n\nspeech" and message.status == "Dictating":
                    self.draft_ready.set()
                if message.body == "Second answer." and message.status == "":
                    self.stop.set()

        self.messages = Messages()

    def test_interrupt_before_confirmation_captures_draft_and_waits_to_send(self):
        waiting = Event()
        first_closed = Event()
        self.interrupt_fixture(waiting)

        def send(text, token):
            if text.startswith("First"):
                try:
                    waiting.set()
                    self.assertTrue(self.draft_ready.wait(2))
                    self.assertFalse(token.is_set())
                    self.assertIsNotNone(self.state.pending_delivery())
                    self.assertEqual(self.provider.send.call_count, 1)
                    yield "First acknowledgment."
                    self.fail("Stream should close after confirming the interrupted send")
                finally:
                    first_closed.set()
            else:
                self.assertTrue(first_closed.is_set())
                yield "Second answer."

        self.provider.send.side_effect = send
        self.run_call()
        self.assertEqual(self.provider.send.call_count, 2)
        self.assertEqual(self.played, ["Second answer."])
        self.assertEqual([m.body for m in self.completed], ["First\n\nmessage", "New\n\nspeech", "Second answer."])
        self.assertTrue(any(message.status == "Interrupted" for message in self.messages))
        self.assertIsNone(self.state.pending_delivery())

    def test_interrupt_playback_cancels_audio_and_reopens_no_device(self):
        playing = Event()
        ended = Event()
        voice = np.full((FRAME_SAMPLES, 1), 4000, dtype=np.int16)
        quiet = np.zeros_like(voice)
        waveform = ([voice] * 25 + [quiet] * 35) * 5 + [voice] * 20 + [quiet] * 500
        device = Mock()
        frames = enumerate(waveform)

        def read(stop):
            if stop.is_set():
                return None
            item = next(frames, None)
            self.assertIsNotNone(item, "The interrupting turn did not finish")
            index, pcm = item
            if index % 10 == 0:
                sleep(0.001)
            return pcm, index / 100, int(index in (65, 125, 180, 240))

        device.read.side_effect = read
        processor = Mock()
        processor.clean.side_effect = lambda samples, at: (samples, 0.8, True)
        self.interrupt_fixture(playing, overlap=SpeechInput(device, processor, Mock()))
        phrases = {1: "First fixture message", 4000: "New\n\nspeech"}
        self.recognizer.transcribe.side_effect = lambda samples: phrases.pop(int(samples.max()), "")

        def play(take, token, stage):
            self.played.append(take(token))
            if self.played[-1] == "First audio.":
                playing.set()
                for _ in range(200):
                    if token.is_set():
                        ended.set()
                        return
                    self.stop.wait(0.01)
                self.fail("Playback did not stop")
            while take(token):
                pass

        def send(text, token):
            if text.startswith("First"):
                yield "First audio. "
                for _ in range(200):
                    if token.is_set():
                        return
                    self.stop.wait(0.01)
                self.fail("Reply did not stop")
            else:
                self.assertTrue(ended.is_set())
                yield "Second answer."

        self.speaker.speak.side_effect = play
        self.provider.send.side_effect = send
        self.run_call(hands_free=True)
        self.assertEqual(self.played, ["First audio.", "Second answer."])
        self.assertEqual(self.provider.send.call_count, 2)
        self.microphone.open.assert_called_once()

    def test_interrupted_draft_is_held_if_earlier_delivery_is_uncertain(self):
        waiting = Event()
        self.interrupt_fixture(waiting)

        def send(text, token):
            waiting.set()
            self.assertTrue(self.draft_ready.wait(2))
            self.assertFalse(token.is_set())
            raise VoiceError("Delivery is uncertain.")

        self.provider.send.side_effect = send
        with self.assertRaisesRegex(VoiceError, "uncertain"):
            self.run_call()
        self.provider.send.assert_called_once()
        self.assertEqual(self.messages[-1].status, "Held · check earlier delivery")
        self.assertEqual(self.messages[-1].body, "New\n\nspeech")
        self.assertIsNotNone(self.state.pending_delivery())

    def test_speaker_failure_closes_stream_and_preserves_partial_reply(self):
        self.speaker.speak.side_effect = VoiceError("Output device failed.")
        closed = Event()
        replies = []

        def stream(token):
            try:
                yield "First sentence. "
                for _ in range(100):
                    if token.is_set():
                        return
                    self.stop.wait(0.01)
                self.fail("Playback failure did not cancel the provider")
            finally:
                closed.set()

        with self.assertRaisesRegex(VoiceError, "Output"):
            receive_reply(self.speaker, lambda token: reply_events(stream(token), token),
                          self.stop, Mock(), lambda *args: replies.append(args))
        self.assertTrue(closed.is_set())
        self.assertEqual(replies[-1], ("First sentence. ", "Incomplete reply"))

    def test_speech_queue_bounds_segment_length(self):
        giant = "x" * 2100
        receive_reply(self.speaker, lambda token: reply_events((item for item in [giant]), token),
                      self.stop, Mock(), Mock())
        self.assertEqual("".join(self.played), giant)
        self.assertLessEqual(max(map(len, self.played)), 480)
