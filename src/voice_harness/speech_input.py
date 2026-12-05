"""Detect speech on cleaned mic frames and feed pause-based dictation."""

from collections import deque
import math

import numpy as np

from .contracts import MicrophoneDropout, PRE_ROLL_SECONDS
from .echo import FRAME_SECONDS, FRAME_SAMPLES


PRE_ROLL_FRAMES = round(PRE_ROLL_SECONDS / FRAME_SECONDS)
BARGE_GAP_FRAMES = round(1.2 / FRAME_SECONDS)
BARGE_MIN_VOICE_FRACTION = 1 / 3
MAX_MISSING_FRAMES = round(0.1 / FRAME_SECONDS)


class SpeechInput:
    def __init__(self, device, enhancement, meter, *, loss_window_seconds=None):
        self.device = device
        self.enhancement = enhancement
        self.meter = meter
        self.loss_window_frames = (round(loss_window_seconds / FRAME_SECONDS)
                                   if loss_window_seconds is not None else None)
        self.last_speech_at = None
        self._recovering = False

    def open(self):
        return self.device.open()

    def discard_buffered(self):
        self.device.discard_buffered()

    def capture(self, settings, stop, stage, accept, *, speech_started, reply_pending):
        self.last_speech_at = None
        recent = deque(maxlen=PRE_ROLL_FRAMES)
        activity = deque(maxlen=15)
        threshold = 10 ** (settings.threshold / 20)
        finish_frames = round(settings.finish / FRAME_SECONDS)
        barge_frames = round(settings.barge_in / FRAME_SECONDS)
        candidate_gap = min(finish_frames, BARGE_GAP_FRAMES)
        candidate = None
        candidate_overlapped = False
        candidate_voiced = 0
        candidate_age = 0
        recording = False
        quiet = 0
        blocks = []
        block_active = False
        finish_decision = None
        last_active = None
        meter_frame = 0
        missing_frames = 0
        frame_index = 0
        recent_losses = deque()
        stage("Microphone dropout · pause, then speak again" if self._recovering
              else "Listening · waiting for speech")

        def append(samples, active):
            nonlocal block_active, finish_decision
            blocks.append(samples)
            block_active |= active
            if len(blocks) == 10:
                finish_decision = accept(np.concatenate(blocks), block_active)
                blocks.clear()
                block_active = False

        def flush_block():
            if blocks:
                silence = np.zeros_like(blocks[0])
                for _ in range(10 - len(blocks)):
                    append(silence, False)

        def reset_candidate():
            nonlocal candidate, quiet, missing_frames
            candidate = None
            quiet = 0
            missing_frames = 0
            recent_losses.clear()
            activity.clear()
            recent.clear()

        while (frame := self.device.read(stop)) is not None:
            samples, at, missing = frame
            frame_index += 1 + missing
            malformed = len(samples) != FRAME_SAMPLES
            if missing or malformed:
                missing += int(malformed)
                if self.loss_window_frames is None or missing > MAX_MISSING_FRAMES:
                    quiet = 0
                if recording or candidate is not None:
                    if self.loss_window_frames is not None:
                        # Use the media timeline so delayed batches do not look like bursts of loss.
                        while recent_losses and recent_losses[0][0] <= frame_index - self.loss_window_frames:
                            missing_frames -= recent_losses.popleft()[1]
                        recent_losses.append((frame_index, missing))
                    missing_frames += missing
                    if missing_frames > MAX_MISSING_FRAMES:
                        if recording:
                            if self.loss_window_frames is None:
                                self._recovering = True
                                stage("Microphone dropout · clearing the draft")
                                raise MicrophoneDropout("Microphone audio lost during dictation.")
                            flush_block()
                            accept(None, False)
                            quiet = 0
                            missing_frames = 0
                            recent_losses.clear()
                        else:
                            reset_candidate()
                            if self.loss_window_frames is None:
                                continue
                    else:
                        silence = np.zeros((FRAME_SAMPLES, 1), dtype=np.int16)
                        for _ in range(missing):
                            if recording:
                                append(silence, False)
                            else:
                                candidate.append((silence, False))
                else:
                    reset_candidate()
                    if self.loss_window_frames is None:
                        continue
                if malformed:
                    continue
            samples, probability, speaker_recent = self.enhancement.clean(samples, at)
            values = samples.astype("float32")
            rms = math.sqrt(np.mean(values ** 2)) / 32768
            meter_frame += 1
            if meter_frame % 10 == 0:
                self.meter(20 * math.log10(max(rms, 1e-5)),
                           20 * math.log10(max(np.max(np.abs(values)) / 32768, 1e-5)))
            block_reply = reply_pending()
            if block_reply and not settings.interrupt:
                reset_candidate()
                continue

            active = rms >= threshold
            if speaker_recent:
                active &= probability >= 0.55 if probability is not None else not speaker_recent
            if active:
                last_active = at + FRAME_SECONDS
            quiet = 0 if active else quiet + 1

            if self._recovering:
                if quiet >= finish_frames:
                    self._recovering = False
                    stage("Listening · waiting for speech")
                continue

            if not recording:
                if candidate is None:
                    recent.append((samples, active))
                    activity.append(active)
                    needed = 10 if block_reply or speaker_recent else 3
                    if not active or sum(activity) < needed:
                        continue
                    candidate = list(recent)
                    candidate_overlapped = block_reply
                    candidate_voiced = sum(activity)
                    candidate_age = len(activity) - activity.index(True)
                else:
                    candidate.append((samples, active))
                    candidate_voiced += active
                    candidate_age += 1

                # Measure the speaking window, with a sustained voice requirement.
                # Natural syllable pauses and repaired frames cannot count as voice.
                sustained = (candidate_age >= barge_frames
                             and candidate_voiced >= candidate_age * BARGE_MIN_VOICE_FRACTION)
                if not active or (block_reply and not sustained):
                    if quiet >= candidate_gap or candidate_age >= 2 * barge_frames:
                        reset_candidate()
                    continue

                recording = True
                self.last_speech_at = last_active
                speech_started(candidate_overlapped)
                for cached, voiced in candidate:
                    append(cached, voiced)
                candidate = None
                recent.clear()
                continue

            self.last_speech_at = last_active
            append(samples, active)
            if finish_decision is True or (finish_decision is not False and quiet >= finish_frames):
                flush_block()
                return True
        return False
