from concurrent.futures import ThreadPoolExecutor
from itertools import count
from threading import Event
from types import SimpleNamespace
import unittest

from voice_harness.contracts import PCM, VoiceError
from voice_harness.speaker import SynthesizedSpeech


def clip(milliseconds):
    return PCM(1000, bytes(4 * milliseconds))


class FixtureSink:
    def __init__(self, *, speed=1.0, on_clip=lambda: None):
        self.settings = SimpleNamespace(speed=speed)
        self.on_clip = on_clip
        self.received = []

    def play(self, next_pcm, stop, stage, *, played=None):
        while (pcm := next_pcm()) is not None:
            self.received.append(pcm)
            self.on_clip()


class SpeakerBufferTests(unittest.TestCase):
    def test_prefill_counts_playable_seconds_at_the_current_speed(self):
        stop, rendering_third, release, playing = (Event() for _ in range(4))

        def render(segment, _stop):
            if segment == "third":
                rendering_third.set()
                self.assertTrue(release.wait(2))
                return clip(120)
            if segment == "fourth":
                self.assertTrue(playing.wait(2))
            return clip(450)

        sink = FixtureSink(speed=1.2, on_clip=playing.set)
        speaker = SynthesizedSpeech(SimpleNamespace(render=render), sink, buffered_reply=True)
        segments = iter(("first", "second", "third", "fourth"))
        with ThreadPoolExecutor(max_workers=1) as pool:
            playback = pool.submit(speaker.speak, lambda _: next(segments, None), stop, lambda _: None)
            try:
                # The first two clips have 0.90 s of PCM, or 0.75 s at 1.2x.
                self.assertTrue(rendering_third.wait(2))
                self.assertFalse(playing.wait(0.1))
                release.set()
                playback.result(2)
            finally:
                stop.set()
                release.set()
        self.assertEqual(sink.received, [clip(450), clip(450), clip(120), clip(450)])

    def test_after_a_gap_waits_for_a_refill_before_resuming(self):
        stop, refilling, rendering_third, release = (Event() for _ in range(4))
        played = Event()

        def render(segment, _stop):
            if segment == "first":
                return clip(900)
            if segment == "second":
                self.assertTrue(refilling.wait(2))
            elif segment == "third":
                rendering_third.set()
                self.assertTrue(release.wait(2))
            else:
                self.assertTrue(played.wait(2))
            return clip(300)

        def stage(text):
            if text == "Refilling reply audio":
                refilling.set()

        def on_clip():
            if len(sink.received) > 1:
                played.set()

        sink = FixtureSink(on_clip=on_clip)
        speaker = SynthesizedSpeech(SimpleNamespace(render=render), sink, buffered_reply=True)
        segments = iter(("first", "second", "third", "fourth"))
        with ThreadPoolExecutor(max_workers=1) as pool:
            playback = pool.submit(speaker.speak, lambda _: next(segments, None), stop, stage)
            try:
                self.assertTrue(rendering_third.wait(2))
                self.assertFalse(played.wait(0.1))
                release.set()
                playback.result(2)
            finally:
                stop.set()
                refilling.set()
                release.set()
        self.assertEqual(sink.received, [clip(900), clip(300), clip(300), clip(300)])

    def test_full_buffer_can_start_and_remains_interruptible(self):
        for duration, render_limit in ((10, 9), (1000, 4)):
            with self.subTest(duration=duration):
                stop, playing, full = Event(), Event(), Event()
                rendered = []

                def render(segment, _stop):
                    rendered.append(segment)
                    if len(rendered) == render_limit:
                        full.set()
                    return clip(duration)

                def on_clip():
                    playing.set()
                    self.assertTrue(stop.wait(2))

                sink = FixtureSink(on_clip=on_clip)
                speaker = SynthesizedSpeech(SimpleNamespace(render=render), sink, buffered_reply=True)
                segments = count()
                with ThreadPoolExecutor(max_workers=1) as pool:
                    playback = pool.submit(speaker.speak, lambda _: next(segments), stop, lambda _: None)
                    try:
                        self.assertTrue(playing.wait(2))
                        self.assertTrue(full.wait(2))
                    finally:
                        stop.set()
                    playback.result(2)
                self.assertEqual(rendered, list(range(render_limit)))
                self.assertEqual(sink.received, [clip(duration)])

    def test_short_reply_drains_and_a_later_render_error_is_reported(self):
        for failed in (False, True):
            with self.subTest(failed=failed):
                def render(segment, _stop):
                    if segment == "error":
                        raise VoiceError("Fixture synthesis failed.")
                    return clip(200)

                sink = FixtureSink()
                speaker = SynthesizedSpeech(SimpleNamespace(render=render), sink, buffered_reply=True)
                segments = iter(("short", "error") if failed else ("short",))
                if failed:
                    with self.assertRaisesRegex(VoiceError, "Fixture synthesis failed"):
                        speaker.speak(lambda _: next(segments, None), Event(), lambda _: None)
                else:
                    speaker.speak(lambda _: next(segments, None), Event(), lambda _: None)
                self.assertEqual(sink.received, [clip(200)])
