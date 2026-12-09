"""Render speech ahead of the PCM sink with bounded buffering."""

from collections import deque
from concurrent.futures import ThreadPoolExecutor
from threading import Condition, Event

from .playback import AudioPlayback
from .synthesis import PocketSynthesizer


REPLY_PREFILL_SECONDS = 0.8
REPLY_REFILL_SECONDS = 0.5
MAX_QUEUED_SECONDS = 3.0
MAX_QUEUED_SEGMENTS = 8
BUFFER_POLL_SECONDS = 0.04


class _SpeechBuffer:
    def __init__(self, stop, speed, *, buffered_reply):
        self.stop, self.speed = stop, speed
        self.buffered_reply = buffered_reply
        self.target = REPLY_PREFILL_SECONDS if buffered_reply else 0.0
        self.clips = deque()
        self.finished = False
        self.changed = Condition()

    def seconds(self):
        return sum(len(clip.data) / (4 * clip.rate) for clip in self.clips)

    def full(self):
        if self.buffered_reply:
            return len(self.clips) >= MAX_QUEUED_SEGMENTS or self.seconds() >= MAX_QUEUED_SECONDS
        return bool(self.clips)

    def wait_for_space(self):
        with self.changed:
            while not self.stop.is_set() and self.full():
                self.changed.wait(BUFFER_POLL_SECONDS)
            return not self.stop.is_set()

    def append(self, clip):
        with self.changed:
            self.clips.append(clip)
            self.changed.notify_all()

    def finish(self):
        with self.changed:
            self.finished = True
            self.changed.notify_all()

    def take(self, stage):
        with self.changed:
            refill = self.buffered_reply and not (self.target or self.clips or self.finished or self.stop.is_set())
            if refill:
                self.target = REPLY_REFILL_SECONDS
        if refill:
            stage("Refilling reply audio")
        with self.changed:
            while not self.stop.is_set():
                # If very short clips fill every slot, let the consumer free space.
                if self.clips and (self.finished or not self.target or self.full()
                                   or self.seconds() >= self.target * self.speed()):
                    self.target = 0.0
                    clip = self.clips.popleft()
                    self.changed.notify_all()
                    return clip
                if self.finished:
                    return None
                self.changed.wait(BUFFER_POLL_SECONDS)
        return None


class SynthesizedSpeech:
    def __init__(self, synthesis, sink, *, buffered_reply=False):
        self.synthesis = synthesis
        self.sink = sink
        self.buffered_reply = buffered_reply

    def prepare(self, stop):
        self.synthesis.prepare(stop)

    def close(self):
        self.synthesis.close()

    def set_turn(self, turn_id):
        bind = getattr(self.synthesis, "set_turn", None)
        if bind is not None:
            bind(turn_id)

    def speak(self, next_segment, stop, stage, *, played=None, first_audio=None):
        abandoned = Event()

        class PlaybackCancellation:
            def is_set(self):
                return stop.is_set() or abandoned.is_set()

        token = PlaybackCancellation()
        buffer = _SpeechBuffer(token, lambda: self.sink.settings.speed, buffered_reply=self.buffered_reply)

        def render():
            try:
                while buffer.wait_for_space():
                    segment = next_segment(token)
                    if segment is None or token.is_set():
                        return
                    clip = self.synthesis.render(segment, token)
                    if clip is None or token.is_set():
                        return
                    buffer.append(clip)
            finally:
                buffer.finish()

        with ThreadPoolExecutor(max_workers=1, thread_name_prefix="speech-render") as producer:
            pending = producer.submit(render)

            def next_pcm():
                clip = buffer.take(stage)
                if clip is None and not token.is_set():
                    pending.result()
                return clip

            try:
                if self.buffered_reply:
                    stage("Buffering reply audio")
                hooks = {"first_audio": first_audio} if first_audio is not None else {}
                self.sink.play(next_pcm, token, stage, played=played, **hooks)
            finally:
                abandoned.set()
                buffer.finish()


class PocketSpeaker(SynthesizedSpeech):
    def __init__(self, directory, settings, meter, *, reference=None, process_started=None):
        super().__init__(PocketSynthesizer(directory, settings, process_started=process_started),
                         AudioPlayback(settings, meter, reference=reference))

    @property
    def playback(self):
        return self.sink.settings

    @playback.setter
    def playback(self, settings):
        self.sink.settings = settings
