"""Find short changes in voice-band audio on the received-frame timeline."""

from collections import deque

import numpy as np

from .contracts import DICTATION_BLOCK_FRAMES
from .echo import FRAME_SAMPLES, RATE


class SpeechActivity:
    def __init__(self, threshold):
        # An established turn can include quieter sounds than its opening.
        self.minimum = 0.5 * 32768 * 10 ** (threshold / 20)
        self.levels = deque(maxlen=4)
        self.previous = np.empty((0, FRAME_SAMPLES), dtype=np.float32)
        self.previous_raised = np.empty(0, dtype=bool)

    def reset(self):
        self.levels.clear()
        self.previous = self.previous[:0]
        self.previous_raised = self.previous_raised[:0]

    def observe(self, block, start, repaired):
        frames = np.asarray(block, dtype=np.float32).reshape(-1, FRAME_SAMPLES)
        if repaired:
            frames = np.delete(frames, repaired, axis=0)
        if not len(frames):
            return None

        levels = np.sqrt(np.mean(frames ** 2, axis=1))
        floor = min(self.levels) if len(self.levels) == self.levels.maxlen else 0.0
        self.levels.append(float(np.median(levels)))
        raised = levels >= max(self.minimum, floor * 1.5)
        previous, previous_raised = self.previous, self.previous_raised
        self.previous, self.previous_raised = frames, raised
        indices = np.flatnonzero(raised)
        if not len(indices):
            return None

        first, last = int(indices[0]), int(indices[-1]) + 1
        # Look across block boundaries so a short sound can qualify at any alignment.
        recent_raised = np.concatenate((previous_raised, raised[:last]))[-DICTATION_BLOCK_FRAMES:]
        raised_count = np.count_nonzero(recent_raised)
        periodic = raised_count >= 7 and _voiced(
            np.concatenate((previous, frames[:last]))[-DICTATION_BLOCK_FRAMES:])
        return start + first, start + last, raised_count >= 4, periodic


def _voiced(frames):
    # A short periodic waveform is a cue for vocalization, including a hum
    # without recognizable words. The recent level floor limits steady tones.
    pcm = frames.reshape(-1)[::4].copy()
    pcm -= pcm.mean()
    correlation = np.correlate(pcm, pcm, mode="full")[len(pcm) - 1:]
    low, high = RATE // (4 * 400), RATE // (4 * 70) + 1
    peaks = correlation[low:high]
    return bool(np.any((peaks > 0.65 * correlation[0]) &
                       (peaks > correlation[low - 1:high - 1]) &
                       (peaks >= correlation[low + 1:high + 1])))
