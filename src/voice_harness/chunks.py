"""Group 100 ms microphone blocks for bounded local decoding."""

from collections import deque

from .contracts import PRE_ROLL_SECONDS
from .echo import FRAME_SAMPLES


class PauseChunks:
    # 100 ms microphone blocks. Bound the work of one decode even without pauses.
    max_blocks = 80

    def __init__(self, pause_seconds, paragraph_seconds, submit, *, decode_interval=None):
        self.pause_blocks = round(pause_seconds * 10)
        self.paragraph_blocks = round(paragraph_seconds * 10)
        self.paragraph = 0
        self.phrase = 0
        self.submit = submit
        self.decode_interval = decode_interval
        self.preroll = deque(maxlen=PRE_ROLL_SECONDS * 10)
        self.frames = []
        self.quiet = 0
        self.position = 0
        self.onset = None
        self.chunk_start = 0
        self.last_active = 0

    def accept(self, block, active, repaired=()):
        if active:
            if self.quiet >= self.paragraph_blocks:
                self.flush()
                self.paragraph += 1
            if self.quiet >= self.pause_blocks:
                if self.decode_interval is not None:
                    self.flush()
                self.phrase += 1
            self.quiet = 0
        else:
            self.quiet += 1
        start = self.position
        # Repaired silence can help decoding but contributes no received audio time.
        self.position += len(block) // FRAME_SAMPLES - len(repaired)
        if active:
            if self.onset is None:
                self.onset = start
            self.last_active = self.position
        if not self.frames:
            if not active and (self.decode_interval is None or self.onset is None):
                self.preroll.append((block, repaired))
                return
            self.chunk_start = start
            self.frames.extend(self.preroll)
            self.preroll = deque(maxlen=3)
        self.frames.append((block, repaired))
        pause = self.quiet >= self.pause_blocks
        if self.decode_interval is not None:
            # Keep sending audio during a long pause, without decoding every quiet block.
            pause = self.quiet == self.pause_blocks or self.position - self.chunk_start >= self.decode_interval
        if pause or len(self.frames) >= self.max_blocks:
            self.flush()

    def break_phrase(self):
        self.flush()
        self.preroll.clear()
        self.quiet = 0
        self.phrase += 1

    def flush(self):
        import numpy as np

        if self.frames:
            # Keep the ends of words, but spare the decoder a long silence.
            trim = max(0, self.quiet - 2) if self.decode_interval is None else 0
            end = len(self.frames) - trim
            speech_at = self.last_active if self.last_active > self.chunk_start else self.position
            blocks = self.frames[:end]
            repair_offsets = []
            offset = 0
            for block, repaired in self.frames:
                repair_offsets.extend(offset + frame for frame in repaired)
                offset += len(block) // FRAME_SAMPLES
            audio_start = self.position - offset + len(repair_offsets)
            self.submit(np.concatenate([block for block, _ in blocks]), self.paragraph, self.phrase,
                        audio_start, tuple(repair_offsets), self.position, speech_at)
            self.preroll.extend(self.frames[end:])
            self.frames.clear()
