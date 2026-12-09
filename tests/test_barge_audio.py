from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import contextmanager, nullcontext
from threading import Event
from time import sleep
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import numpy as np
from sounddevice import CallbackStop

from voice_harness.contracts import CallInput, VoiceError
from voice_harness.dictation import capture_turn
from voice_harness.echo import EchoProcessor, FRAME_SAMPLES, FRAME_SECONDS, PlaybackReference
from voice_harness.microphone import WindowsMicrophone
from voice_harness.phone_audio import BrowserEchoControl, PhoneAudio
from voice_harness.render_device import ReferencedOutput
from voice_harness.speech_input import SpeechInput


class ImmediateDecoder(ThreadPoolExecutor):
    def submit(self, operation, *args):
        result = Future()
        result.set_result(operation(*args))
        return result


class BargeAudioTests(unittest.TestCase):
    def test_reference_spans_two_render_timestamps_and_expires(self):
        ref = PlaybackReference()
        ref.add(np.full(240, 0.25, dtype="<f4").tobytes(), 24_000, 1.0)
        ref.add(np.full(240, 0.75, dtype="<f4").tobytes(), 24_000, 1.01)
        aligned, recent = ref.at(1.005)
        np.testing.assert_array_equal(aligned[:80], np.full(80, 0.25))
        np.testing.assert_array_equal(aligned[80:], np.full(80, 0.75))
        self.assertTrue(recent)
        self.assertFalse(ref.at(1.5)[1])

    def test_cleaned_speech_uses_confirmation_and_preserves_onset(self):
        device = Mock()
        device.open.return_value = nullcontext()
        processor = Mock()
        onset, ended = Mock(), Mock()
        voiced = np.ones((FRAME_SAMPLES, 1), dtype=np.int16) * 4000
        early = np.ones_like(voiced) * 100
        silence = np.zeros_like(voiced)
        pattern = [(voiced, 0.1)] * 12 + [(early, 0.9)] * 2 + [(voiced, 0.9)] * 10 + [(silence, 0.1)] * 10
        device.read.side_effect = [(pcm, n / 100, False) for n, (pcm, _) in enumerate(pattern)]
        processor.clean.side_effect = [(pcm, score, True) for pcm, score in pattern]
        microphone = SpeechInput(device, processor, Mock())
        done = microphone.capture(CallInput(finish=0.1, barge_in=0.1), Event(), Mock(), ended,
                                  speech_started=onset, reply_pending=lambda: True)
        self.assertTrue(done)
        self.assertAlmostEqual(microphone.last_speech_at, 0.24)
        onset.assert_called_once_with(True)
        self.assertGreaterEqual(len(ended.call_args_list), 3)
        frames = np.concatenate([args[0][0] for args in ended.call_args_list])
        self.assertIn(100, frames)

    def test_cold_recognizer_keeps_recording_and_decodes_two_seconds_of_lead_in(self):
        def frame(level):
            return np.full((FRAME_SAMPLES, 1), level, dtype=np.int16)

        device = Mock()
        levels = [0] * 220 + [4000] * 35 + [0] * 10
        levels[45] = 95  # Quiet onset about 1.75 seconds before the trigger.
        device.read.side_effect = [(frame(level), i / 100, False) for i, level in enumerate(levels)]
        processor = Mock()
        processor.clean.side_effect = lambda samples, at: (samples, 1.0, False)
        microphone = SpeechInput(device, processor, Mock())
        loading, buffered, release = Event(), Event(), Event()
        decoded = []
        recognizer = Mock()
        recognizer.transcribe.side_effect = lambda samples: decoded.append(samples) or "Complete utterance"

        @contextmanager
        def open_recognizer(stop, stage):
            loading.set()
            self.assertTrue(release.wait(3))
            yield recognizer

        def stage(message):
            if message.startswith("Audio buffered"):
                buffered.set()

        with ThreadPoolExecutor(max_workers=1) as pool:
            result = pool.submit(capture_turn, microphone, open_recognizer, CallInput(finish=0.1),
                                 Event(), stage, Mock(), capture_started=Mock(),
                                 speech_started=Mock(), reply_pending=lambda: False)
            try:
                self.assertTrue(loading.wait(2))
                self.assertTrue(buffered.wait(2))
                self.assertEqual(device.read.call_count, len(levels))
                self.assertFalse(decoded)
            finally:
                release.set()
            self.assertEqual(result.result(3), "Complete utterance")

        self.assertIn(95, np.concatenate(decoded))
        self.assertIn(4000, np.concatenate(decoded))
        self.assertAlmostEqual(microphone.last_speech_at, 2.55)

    def test_barge_in_requires_three_seconds_and_keeps_all_speech(self):
        device = Mock()
        voiced = np.full((FRAME_SAMPLES, 1), 4000, dtype=np.int16)
        quiet = np.zeros_like(voiced)
        pattern = [voiced] * 180 + [quiet] * 20 + [voiced] * 120 + [quiet] * 40
        device.read.side_effect = [(pcm, i / 100, False) for i, pcm in enumerate(pattern)]
        processor = Mock()
        processor.clean.side_effect = lambda samples, at: (samples, 1.0, False)
        began, accepted = [], Mock()
        microphone = SpeechInput(device, processor, Mock())
        complete = microphone.capture(CallInput(finish=0.4), Event(), Mock(), accepted,
                                      speech_started=lambda _: began.append(device.read.call_count),
                                      reply_pending=lambda: True)
        self.assertTrue(complete)
        self.assertEqual(began, [300])
        self.assertEqual(sum(np.count_nonzero(args.args[0]) for args in accepted.call_args_list),
                         300 * FRAME_SAMPLES)

    def test_barge_in_keeps_weak_syllables_and_small_dropouts_during_the_speaking_window(self):
        voiced = np.full((FRAME_SAMPLES, 1), 4000, dtype=np.int16)
        weak = np.full_like(voiced, 60)
        pattern = [voiced] * 24 + [weak] * 36
        levels = pattern * 5 + [voiced] * 20 + [np.zeros_like(voiced)] * 150
        device, processor = Mock(), Mock()
        device.read.side_effect = [(pcm, i / 100, int(i in (65, 125, 180, 240)))
                                   for i, pcm in enumerate(levels)]
        processor.clean.side_effect = lambda samples, at: (samples, 0.75, True)
        began, accepted = [], Mock()
        microphone = SpeechInput(device, processor, Mock())
        self.assertTrue(microphone.capture(CallInput(finish=1.5), Event(), Mock(), accepted,
                                          speech_started=lambda _: began.append(device.read.call_count),
                                          reply_pending=lambda: True))
        self.assertEqual(began, [301])
        frames = np.concatenate([args.args[0] for args in accepted.call_args_list])
        self.assertEqual(np.count_nonzero(frames == 4000), 140 * FRAME_SAMPLES)
        self.assertIn(60, frames)

    def test_only_active_playback_requires_vad_to_confirm_interrupting_speech(self):
        signal = np.full((FRAME_SAMPLES, 1), 4000, dtype=np.int16)
        for playing in (False, True):
            with self.subTest(playing=playing):
                device, processor = Mock(), Mock()
                device.read.side_effect = [(signal, i / 100, 0) for i in range(350)] + [None]
                processor.clean.return_value = (signal, 0.2, playing)
                started = Mock()
                SpeechInput(device, processor, Mock()).capture(
                    CallInput(), Event(), Mock(), Mock(), speech_started=started, reply_pending=lambda: True,
                )
                self.assertEqual(started.call_count, 0 if playing else 1)

    def test_short_overlap_is_discarded_and_live_speech_can_continue_when_reply_ends(self):
        voiced = np.full((FRAME_SAMPLES, 1), 3500, dtype=np.int16)
        quiet = np.zeros_like(voiced)
        short_overlap = 95
        for reply_end, expected in ((140, []), (35, [(36, True)])):
            with self.subTest(reply_end=reply_end):
                device, processor = Mock(), Mock()
                pattern = [voiced] * short_overlap + [quiet] * 55
                device.read.side_effect = [(pcm, i / 100, False) for i, pcm in enumerate(pattern)] + [None]
                processor.clean.side_effect = lambda samples, at: (samples, 1.0, False)
                began, accepted = [], Mock()
                microphone = SpeechInput(device, processor, Mock())
                complete = microphone.capture(CallInput(finish=0.4), Event(), Mock(), accepted,
                                              speech_started=lambda overlap: began.append((device.read.call_count, overlap)),
                                              reply_pending=lambda: device.read.call_count <= reply_end)
                self.assertEqual(complete, bool(expected))
                self.assertEqual(began, expected)
                self.assertEqual(accepted.called, bool(expected))

    def test_disabling_barge_in_discards_audio_while_the_reply_is_pending(self):
        device = Mock()
        processor = Mock()
        voice = np.ones((FRAME_SAMPLES, 1), dtype=np.int16) * 4000
        device.read.side_effect = [(voice, i / 100, False) for i in range(20)] + [None]
        processor.clean.return_value = (voice, 1.0, False)
        started, accept = Mock(), Mock()
        microphone = SpeechInput(device, processor, Mock())
        self.assertFalse(microphone.capture(CallInput(interrupt=False), Event(), Mock(), accept,
                                           speech_started=started, reply_pending=lambda: True))
        started.assert_not_called()
        accept.assert_not_called()

    def test_device_counts_queue_losses_and_estimates_flagged_driver_overflows(self):
        microphone = WindowsMicrophone()
        audio = np.zeros((FRAME_SAMPLES, 1), dtype=np.int16)
        stop = Event()

        def enqueue(adc, overflow=False):
            microphone._capture(audio, FRAME_SAMPLES, SimpleNamespace(inputBufferAdcTime=adc, currentTime=adc),
                                SimpleNamespace(input_overflow=overflow))

        enqueue(1.00)
        self.assertEqual(microphone.read(stop)[2], 0)
        enqueue(1.04, overflow=True)
        self.assertEqual(microphone.read(stop)[2], 3)
        enqueue(1.05, overflow=True)
        self.assertEqual(microphone.read(stop)[2], 1)
        for i in range(microphone._frames.maxlen + 4):
            enqueue(1.06 + i / 100)
        self.assertEqual(microphone.read(stop)[2], 4)
        microphone.discard_buffered()
        enqueue(4.0)
        self.assertEqual(microphone.read(stop)[2], 0)
        microphone._finished()
        with self.assertRaisesRegex(VoiceError, "Windows microphone stopped"):
            microphone.read(stop)

    def test_small_dropout_keeps_the_valid_frame_and_requires_a_clean_finish_pause(self):
        device, processor = Mock(), Mock()
        voice = np.full((FRAME_SAMPLES, 1), 4000, dtype=np.int16)
        quiet = np.zeros_like(voice)
        recovered = np.full_like(voice, 6000)
        # The missing frames and the preceding quiet would cross the finish threshold.
        pattern = ([(voice, 0)] * 12 + [(quiet, 0)] * 9 + [(recovered, 2)] +
                   [(quiet, 0)] * 10)
        device.read.side_effect = [(pcm, index / 100, missing)
                                   for index, (pcm, missing) in enumerate(pattern)]
        processor.clean.side_effect = lambda samples, at: (samples, 1.0, False)
        accepted = Mock()
        microphone = SpeechInput(device, processor, Mock())
        self.assertTrue(microphone.capture(CallInput(finish=0.1), Event(), Mock(), accepted,
                                           speech_started=Mock(), reply_pending=lambda: False))
        self.assertEqual(device.read.call_count, len(pattern))
        self.assertIn(6000, np.concatenate([call.args[0] for call in accepted.call_args_list]))
        self.assertAlmostEqual(microphone.last_speech_at, 0.22)

    def test_partial_block_can_veto_acoustic_finish(self):
        voice = np.full((FRAME_SAMPLES, 1), 4000, dtype=np.int16)
        quiet = np.zeros_like(voice)
        pattern = [voice] * 12 + [quiet] * 10 + [voice] * 8 + [quiet] * 10
        device, processor = Mock(), Mock()
        device.read.side_effect = [(pcm, index * FRAME_SECONDS, 0) for index, pcm in enumerate(pattern)]
        processor.clean.side_effect = lambda samples, at: (samples, 1.0, False)
        accepted = Mock(side_effect=[None, None, False, None, None])
        microphone = SpeechInput(device, processor, Mock())

        self.assertTrue(microphone.capture(CallInput(finish=0.1), Event(), Mock(), accepted,
                                           speech_started=Mock(), reply_pending=lambda: False))
        self.assertEqual(device.read.call_count, len(pattern))
        self.assertEqual([len(call.args[0]) // FRAME_SAMPLES for call in accepted.call_args_list], [10, 10, 2, 10, 8])

    def test_hands_free_turns_match_through_windows_and_webrtc_capture(self):
        prefix = [(4000, 0)] * 30 + [(0, 0)] * 10
        cases = (
            # The first candidate has two words. A gap separates it from the confirmed phrase.
            ([(2000, 0)] * 30 + [(0, 0)] * 10 + [(4000, 65)] + prefix[1:] +
             [(5000, 65)] + [(5000, 0)] * 29 + [(300, 0)] * 120,
             "Keep these words [...] the rest too"),
            # A repaired block and time lost in a larger gap cannot complete the finish window.
            (prefix + [(0, 65)] + [(0, 0)] * 17 + [(0, 1)] + [(0, 0)] * 20, ""),
            (prefix + [(0, 65)] + [(0, 0)] * 80, "Keep these words [...]"),
        )
        for pattern, expected in cases:
            with self.subTest(expected=expected):
                windows = self.capture_hands_free_fixture(pattern, phone=False)
                handset = self.capture_hands_free_fixture(pattern, phone=True)
                self.assertEqual(windows, handset)
                self.assertEqual(windows[0], expected)
                self.assertTrue(all("Two words" not in text for text in windows[1]))
                if expected:
                    self.assertLess(windows[2], len(pattern))
                else:
                    self.assertIn("Keep these words [...]", windows[1])

    def capture_hands_free_fixture(self, pattern, *, phone, settings=None, recognizer=None):
        meter = Mock()
        if phone:
            device = PhoneAudio("rtc")
            microphone = device.microphone(meter)
            open_device = nullcontext()

            def feed(samples, at, missing):
                self.assertTrue(device.feed((samples.astype("<i2").tobytes(), at, missing)))
        else:
            device = WindowsMicrophone()
            microphone = SpeechInput(device, BrowserEchoControl(), meter)
            open_device = patch.object(device, "open", side_effect=nullcontext)

            def feed(samples, at, missing):
                timing = SimpleNamespace(inputBufferAdcTime=at, currentTime=at)
                device._capture(samples, FRAME_SAMPLES, timing, SimpleNamespace(input_overflow=bool(missing)))

        remaining = iter(pattern)
        read_frame = device.read
        at = received = 0

        def read(stop):
            nonlocal at, received
            item = next(remaining, None)
            if item is None:
                return None
            level, missing = item
            at += (1 + missing) * FRAME_SECONDS
            samples = np.full((FRAME_SAMPLES, 1), level, dtype=np.int16) if np.isscalar(level) else level
            feed(samples, at, missing)
            received += 1
            return read_frame(stop)

        drafts = []
        phrases = {2000: "Two words", 4000: "Keep these words", 5000: "the rest too"}
        recognizer = recognizer or SimpleNamespace(transcribe=lambda pcm: phrases.get(int(pcm.max()), ""))
        with (open_device, microphone.open(), patch.object(device, "read", side_effect=read),
              patch("voice_harness.dictation.ThreadPoolExecutor", ImmediateDecoder)):
            text = capture_turn(microphone, lambda *_: nullcontext(recognizer),
                                settings or CallInput(chunk=0.1, finish=0.4), Event(), Mock(), drafts.append,
                                capture_started=Mock(), speech_started=Mock(), reply_pending=lambda: False,
                                hands_free=True)
        return text, drafts, received

    def test_recognized_words_finish_desktop_dictation_under_constant_noise(self):
        for finish, extra, expected, endpoint in (
            (4.0, False, "Starting our call and also", 70),
            (4.0, True, "Starting our call and also this", 77),
            (3.0, False, "Starting our call and also", 60),
        ):
            with self.subTest(finish=finish, extra=extra):
                levels = ([4000] * 5 + [0] * 24 + [4500] + [0] * 6 +
                          [5000 if extra else 0] + [0] * 3 + [300] * 70)
                # The shorter finish uses continuous noise immediately after the two-word tail.
                if finish == 3.0:
                    levels[33:] = [300] * 70
                mic, device = self.finish_input(levels)
                recognized = {
                    4000: "Starting our call", 4500: "and also", 5000: "this", 300: "", 0: "",
                }
                recognizer = Mock()
                recognizer.transcribe.side_effect = lambda samples: recognized[int(samples.max())]
                with patch("voice_harness.dictation.ThreadPoolExecutor", ImmediateDecoder):
                    result = capture_turn(mic, lambda *_: nullcontext(recognizer),
                                          CallInput(chunk=0.3, paragraph=10.0, finish=finish), Event(), Mock(),
                                          Mock(), capture_started=Mock(), speech_started=Mock(),
                                          reply_pending=lambda: False, hands_free=True)
                self.assertEqual(result, expected)
                self.assertGreaterEqual(device.read.call_count, endpoint * 10)
                self.assertLessEqual(device.read.call_count, (endpoint + 3) * 10)

    def test_unrecognized_hum_keeps_an_established_turn_open_in_steady_noise(self):
        rng = np.random.default_rng(42)
        fan = rng.integers(-450, 450, (FRAME_SAMPLES, 1), dtype=np.int16)
        tone = (850 * np.sin(2 * np.pi * 180 * np.arange(24 * FRAME_SAMPLES) / 16000)).astype(np.int16)
        hum = tone.reshape(-1, FRAME_SAMPLES, 1) + fan
        # A hesitation at 3.36 s carries the turn past its original 4.5 s
        # deadline, even when the recognizer returns no text for it.
        levels = [4000] * 50 + [fan] * 286 + list(hum) + [fan] * 190 + [5000] * 40 + [fan] * 460
        for phone in (False, True):
            with self.subTest(phone=phone):
                result, _, received = self.capture_hands_free_fixture(
                    [(level, 0) for level in levels], phone=phone, settings=CallInput())
                self.assertEqual(result, "Keep these words the rest too")
                self.assertTrue(990 <= received <= 1020, received)

    def test_steady_noise_with_hallucinated_words_only_gets_one_brief_grace(self):
        class NoisyRecognizer:
            def transcribe_timed(self, pcm):
                if pcm.max() == 4000:
                    return "Starting our call", (0.18, 0.31, 0.44)
                return "mhhh okay", (0.1, len(pcm) / 16000)

        levels = [4000] * 50 + [300] * 620
        for phone in (False, True):
            with self.subTest(phone=phone):
                text, _, received = self.capture_hands_free_fixture(
                    [(level, 0) for level in levels], phone=phone,
                    settings=CallInput(), recognizer=NoisyRecognizer())
                self.assertTrue(text.startswith("Starting our call"))
                self.assertTrue(494 <= received <= 524, received)

    def test_word_timestamps_keep_the_finish_window_independent_of_loud_tail_noise(self):
        class TimestampedRecognizer:
            def transcribe_timed(self, samples):
                return ("Starting our call", word_ends) if samples.max() == 4000 else ("", ())

        endings = []
        for noise, gap_at, word_ends in ((0, None, (0.18, 0.31, 0.44)),
                                         (300, None, (0.18, 0.31, 0.44)),
                                         (300, 5, (0.28, 0.41, 0.54)),
                                         (300, 48, (0.18, 0.31, 0.44))):
            mic, device = self.finish_input([4000] * 5 + [noise] * 70, gap_at=gap_at)
            with patch("voice_harness.dictation.ThreadPoolExecutor", ImmediateDecoder):
                result = capture_turn(mic, lambda *_: nullcontext(TimestampedRecognizer()),
                                      CallInput(chunk=0.3, paragraph=10.0), Event(), Mock(), Mock(),
                                      capture_started=Mock(), speech_started=Mock(),
                                      reply_pending=lambda: False, hands_free=True)
            self.assertEqual(result, "Starting our call")
            endings.append(device.read.call_count)
        self.assertEqual(endings, [endings[0]] * 4)
        self.assertTrue(444 <= endings[0] <= 474, endings)

    def test_speech_buffered_after_the_deadline_can_extend_the_desktop_turn(self):
        deadline_result = Future()
        deadline_decode = None

        class DelayedDecoder(ImmediateDecoder):
            def submit(self, operation, *args):
                nonlocal deadline_decode
                if operation.__name__ == "decode" and args[-2] == 450:
                    deadline_decode = (operation, args)
                    return deadline_result
                return super().submit(operation, *args)

        def finish_old_decode(index):
            if index == 500:
                operation, args = deadline_decode
                deadline_result.set_result(operation(*args))

        levels = [4000] * 5 + [0] * 40 + [5000] * 4 + [0] * 60
        mic, device = self.finish_input(levels, finish_old_decode)
        recognizer = Mock()
        phrases = {4000: "Starting our call", 5000: "I am still speaking"}
        recognizer.transcribe.side_effect = lambda samples: phrases.get(int(samples.max()), "")
        with patch("voice_harness.dictation.ThreadPoolExecutor", DelayedDecoder):
            result = capture_turn(mic, lambda *_: nullcontext(recognizer),
                                  CallInput(chunk=0.3, paragraph=10.0), Event(), Mock(), Mock(),
                                  capture_started=Mock(), speech_started=Mock(), reply_pending=lambda: False,
                                  hands_free=True)
        self.assertEqual(result, "Starting our call I am still speaking")
        self.assertGreaterEqual(device.read.call_count, 890)
        self.assertLessEqual(device.read.call_count, 910)

    def test_follow_up_during_final_check_gets_its_own_finish_pause(self):
        release_at = {500: 510, 520: 560}
        delayed = {}

        class DelayedDecoder(ImmediateDecoder):
            def submit(self, operation, *args):
                if operation.__name__ == "decode" and args[-2] in release_at:
                    future = Future()
                    delayed[release_at[args[-2]]] = (future, operation, args)
                    return future
                return super().submit(operation, *args)

        def finish_old_decode(index):
            if index in release_at.values():
                future, operation, args = delayed.pop(index)
                future.set_result(operation(*args))

        # A burst at 4.1 s has used the brief grace. New speech starts at
        # 5.2 s, just after the final check submits its buffered audio.
        levels = [4000] * 5 + [0] * 36 + [350] + [0] * 10 + [5000] * 4 + [0] * 4 + [6000] * 4 + [0] * 60
        mic, device = self.finish_input(levels, finish_old_decode)
        phrases = {4000: "Starting our call", 5000: "still speaking", 6000: "and this too"}
        recognizer = SimpleNamespace(transcribe=lambda pcm: phrases.get(int(pcm.max()), ""))
        with patch("voice_harness.dictation.ThreadPoolExecutor", DelayedDecoder):
            result = capture_turn(mic, lambda *_: nullcontext(recognizer),
                                  CallInput(chunk=0.3, paragraph=10.0), Event(), Mock(), Mock(),
                                  capture_started=Mock(), speech_started=Mock(), reply_pending=lambda: False,
                                  hands_free=True)
        self.assertEqual(result, "Starting our call still speaking and this too")
        self.assertTrue(1040 <= device.read.call_count <= 1070, device.read.call_count)

    def test_pending_recognition_can_extend_the_desktop_turn(self):
        checking, release, recorded_past_deadline = Event(), Event(), Event()
        levels = [4000] * 5 + [0] * 24 + [5000] + [0] * 3 + [300] * 70

        def pace_frame(index):
            if index % 10 == 0:
                sleep(0.001)
            if index == 490:
                recorded_past_deadline.set()
                self.assertTrue(release.wait(2))

        def transcribe(samples):
            peak = samples.max()
            if peak == 5000:
                checking.set()
                self.assertTrue(release.wait(2))
                return "please keep listening"
            return "Starting our call" if peak == 4000 else ""

        mic, device = self.finish_input(levels, pace_frame)
        recognizer = Mock()
        recognizer.transcribe.side_effect = transcribe
        with ThreadPoolExecutor(max_workers=1) as pool:
            result = pool.submit(capture_turn, mic, lambda *_: nullcontext(recognizer),
                                 CallInput(chunk=0.3, paragraph=10.0), Event(), Mock(), Mock(),
                                 capture_started=Mock(), speech_started=Mock(), reply_pending=lambda: False,
                                 hands_free=True)
            try:
                self.assertTrue(checking.wait(2))
                self.assertTrue(recorded_past_deadline.wait(2))
                self.assertFalse(result.done())
            finally:
                release.set()
            self.assertEqual(result.result(3), "Starting our call please keep listening")
        self.assertGreaterEqual(device.read.call_count, 700)
        self.assertLess(device.read.call_count, len(levels) * 10)

    def finish_input(self, levels, before_read=lambda _: None, *, gap_at=None):
        frames = iter(enumerate(level for level in levels for _ in range(10)))
        device, processor = Mock(), Mock()

        def read(_):
            for index, level in frames:
                before_read(index)
                missing = 10 if index == gap_at else 0
                elapsed = (index + (10 if gap_at is not None and index >= gap_at else 0)) / 100
                return np.full((FRAME_SAMPLES, 1), level, dtype=np.int16), elapsed, missing
            return None

        device.read.side_effect = read
        processor.clean.side_effect = lambda pcm, at: (pcm, 1.0, False)
        return SpeechInput(device, processor, Mock()), device

    def test_playback_fades_last_sample_and_discards_queued_audio(self):
        token = Event()
        reference = Mock()
        timing = SimpleNamespace(currentTime=2.0, outputBufferDacTime=2.02)
        buffer = bytearray(240 * 4)
        heard = Mock()
        with patch("sounddevice.RawOutputStream"), patch("voice_harness.render_device.time.monotonic", return_value=30):
            device = ReferencedOutput(24_000, reference, token, first_audio=heard)
            device._render(buffer, 240, timing, None)
            heard.assert_not_called()
            first = np.full(240, 0.5, dtype="<f4").tobytes()
            second = np.full(240, 0.9, dtype="<f4").tobytes()
            device.write(first + second)
            device._render(buffer, 240, timing, None)
            self.assertEqual(bytes(buffer), first)
            self.assertAlmostEqual(heard.call_args.args[0], 30.02)
            token.set()
            with self.assertRaises(CallbackStop):
                device._render(buffer, 240, timing, None)
        heard.assert_called_once()
        fade = np.frombuffer(buffer, dtype="<f4")
        self.assertAlmostEqual(fade[0], 0.5)
        self.assertEqual(fade[-1], 0.0)
        self.assertTrue(np.all(np.diff(fade) <= 0))
        self.assertEqual(reference.add.call_args.args[0], bytes(buffer))

    def test_installed_webrtc_suppresses_a_delayed_synthetic_echo(self):
        ref = PlaybackReference()
        echo = EchoProcessor(ref)
        if echo.processor is None:
            self.skipTest("requires the local WebRTC audio package")
        rng = np.random.default_rng(6)
        signal = rng.uniform(-0.22, 0.22, size=(202, FRAME_SAMPLES)).astype("<f4")
        clean_power = []
        raw_power = []
        for i in range(2, len(signal)):
            when = i / 100
            ref.add(signal[i].tobytes(), 16_000, when)
            mic = (signal[i - 2] * 14000).astype(np.int16).reshape(-1, 1)
            clean, _, _ = echo.clean(mic, when)
            if i >= 150:
                clean_power.append(np.mean(clean.astype(np.float32) ** 2))
                raw_power.append(np.mean(mic.astype(np.float32) ** 2))
        self.assertLess(np.mean(clean_power), np.mean(raw_power) * 0.5)
