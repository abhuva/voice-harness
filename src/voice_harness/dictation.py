"""Transcribe bounded chunks while the microphone continues the turn."""

from bisect import bisect_left
from collections import deque
from contextlib import ExitStack
from concurrent.futures import ThreadPoolExecutor
import re
from threading import Event

from .chunks import PauseChunks
from .contracts import DICTATION_BLOCK_FRAMES, VoiceError
from .echo import FRAME_SECONDS
from .speech_activity import SpeechActivity


WORDS = re.compile(r"[^\W_]+(?:['’-][^\W_]+)*")
AUDIO_GAP = "[...]"
TURN_WORDS = 3
WORD_SUPPORT_TOLERANCE = round(0.2 / FRAME_SECONDS)


class SpeechFinish:
    def __init__(self, seconds, threshold):
        self.window = round(seconds / FRAME_SECONDS)
        self.grace = min(self.window, round(0.5 / FRAME_SECONDS))
        self.activity = SpeechActivity(threshold)
        self.support = deque()
        self.restart_at = 0
        self.through = 0
        self.last_speech = 0
        self.last_uncertain = 0
        self.checked_deadline = 0

    def break_at(self, position):
        self.restart_at = position
        self.through = position
        self.support.clear()
        self.activity.reset()
        self.last_speech = self.last_uncertain = 0

    def observe(self, block, start, repaired):
        activity = self.activity.observe(block, start, repaired)
        if activity is not None:
            first, last, supports_word, voiced = activity
            if supports_word:
                self.support.append((first, last))
            if voiced:
                self.last_speech = max(self.last_speech, last)
            else:
                self.last_uncertain = max(self.last_uncertain, last)

    def decoded(self, through, start, word_positions, timed, confirmed_here):
        if through <= self.restart_at:
            return
        self.through = through
        if word_positions:
            # Match words to a local change in the audio. Text-only results
            # can use supporting sound anywhere in their chunk.
            support = [(first, last) for first, last in self.support if last > start and first < through]
            latest = word_positions[-1]
            if timed:
                supported = next((word for word in reversed(word_positions)
                                  if any(first - WORD_SUPPORT_TOLERANCE <= word <= last + WORD_SUPPORT_TOLERANCE
                                         for first, last in support)), 0)
            else:
                supported = support[-1][1] if support else 0
                if supported and 0 <= latest - supported <= WORD_SUPPORT_TOLERANCE:
                    supported = latest
            if confirmed_here and (timed or not supported):
                supported = latest
            self.last_speech = max(self.last_speech, supported)
            if not supported or (timed and supported < latest):
                self.last_uncertain = max(self.last_uncertain, latest)
        while self.support and self.support[0][1] <= through:
            self.support.popleft()

    def deadline(self, onset, confirmed):
        anchor = max(onset, self.restart_at, self.last_speech if confirmed else 0)
        deadline = anchor + self.window
        if confirmed and self.last_uncertain > anchor and self.last_uncertain >= deadline - self.grace:
            deadline += self.grace
        return deadline


def capture_turn(microphone, open_recognizer, settings, stop, stage, draft, *, capture_started, speech_started,
                 reply_pending, hands_free=False, timing=None):
    parts = []
    previous = None
    phrase = None
    words = 0
    confirmed = True
    pending = deque()
    abandoned = Event()
    captured = Event()
    opening = None
    chars = 0
    finish = SpeechFinish(settings.finish, settings.threshold) if hands_free else None

    class DecodeCancellation:
        def is_set(self):
            return stop.is_set() or abandoned.is_set()

    decode_stop = DecodeCancellation()

    def append_text(separator, text):
        nonlocal chars
        chars += len(separator) + len(text)
        if chars > 16_384:
            raise VoiceError("The turn exceeded the transcript limit and was not sent.")
        parts.extend((separator, text))

    def mark_gap():
        if confirmed and parts and parts[-1] != AUDIO_GAP and not decode_stop.is_set():
            append_text(" ", AUDIO_GAP)
            draft("".join(parts))

    def decode(samples, paragraph, phrase_id, audio_start, repaired, through, speech_at):
        nonlocal previous, chars, phrase, words, confirmed
        if stop.is_set() or abandoned.is_set():
            return
        recognizer = opening.result()
        if recognizer is None or stop.is_set() or abandoned.is_set():
            return
        timed = getattr(type(recognizer), "transcribe_timed", None) if finish is not None else None
        text, word_ends = timed(recognizer, samples) if timed else (recognizer.transcribe(samples), ())
        text = text.strip()
        count = len(WORDS.findall(text)) if finish is not None or not confirmed else 0
        has_times = bool(word_ends) and len(word_ends) == count
        if has_times:
            offsets = (round(end / FRAME_SECONDS) for end in word_ends)
            positions = tuple(min(through, audio_start + offset - bisect_left(repaired, offset)) for offset in offsets)
        else:
            positions = (speech_at,) if count else ()
        confirmed_here = False
        if text and not stop.is_set() and not abandoned.is_set():
            if not confirmed:
                if phrase != phrase_id:
                    parts.clear()
                    previous, chars, words, phrase = None, 0, 0, phrase_id
                words += count
            separator = ("\n\n" if previous != paragraph else " ") if parts else ""
            append_text(separator, text)
            previous = paragraph
            if not confirmed and words >= TURN_WORDS:
                speech_started()
                confirmed = True
                confirmed_here = True
                stage("Finishing your transcript" if captured.is_set() else "Recording · pause to finish")
            if confirmed:
                draft("".join(parts))
        return through, audio_start, positions, has_times, confirmed_here

    lease = ExitStack()
    with ThreadPoolExecutor(max_workers=1, thread_name_prefix="dictation") as decoder:
        def load():
            recognizer = lease.enter_context(open_recognizer(decode_stop, stage))
            if recognizer is not None and not stop.is_set() and not abandoned.is_set():
                if confirmed:
                    stage("Finishing your transcript" if captured.is_set() else "Recording · pause to finish")
                else:
                    stage(f"Listening · checking for {TURN_WORDS} words in one phrase")
            return recognizer

        def begin(overlapped):
            nonlocal opening, confirmed
            confirmed = not hands_free or overlapped
            capture_started()
            if confirmed:
                speech_started()
                stage("Recording · pause to finish")
            else:
                stage(f"Listening · checking for {TURN_WORDS} words in one phrase")
            opening = decoder.submit(load)

        def enqueue(operation, *args):
            if len(pending) >= 32:
                raise VoiceError("Dictation fell behind. This turn was not sent.")
            pending.append(decoder.submit(operation, *args))

        def submit(samples, paragraph, phrase_id, audio_start, repaired, through, speech_at):
            enqueue(decode, samples, paragraph, phrase_id, audio_start, repaired, through, speech_at)

        # Limit the wait for evidence under sustained input while giving the recognizer usable chunks.
        interval = (min(20 * DICTATION_BLOCK_FRAMES, max(DICTATION_BLOCK_FRAMES, finish.window))
                    if finish is not None else None)
        chunks = PauseChunks(settings.chunk, settings.paragraph, submit, decode_interval=interval)

        def settle_decode():
            result = pending.popleft().result()
            if finish is not None and result is not None:
                finish.decoded(*result)

        def accept(block, active, *, repaired=()):
            if opening is not None and opening.done():
                opening.result()
            while pending and pending[0].done():
                settle_decode()
            if block is None:
                chunks.break_phrase()
                if finish is not None:
                    finish.break_at(chunks.position)
                enqueue(mark_gap)
                return False
            before = chunks.position
            chunks.accept(block, active, repaired)
            if finish is None:
                return None
            finish.observe(block, before, repaired)
            if chunks.onset is None:
                return False
            deadline = finish.deadline(chunks.onset, confirmed)
            # With a very short pause setting, allow a usable first decode.
            if before < deadline <= chunks.position and (
                    finish.through or finish.window >= 10 * DICTATION_BLOCK_FRAMES):
                chunks.flush()
            if pending or finish.through < deadline:
                return False
            if chunks.position > finish.through and (finish.checked_deadline != deadline or finish.support):
                # Check the buffered tail once, then check again if fresh audio could support a word.
                finish.checked_deadline = deadline
                chunks.flush()
            return not pending

        try:
            ended = microphone.capture(settings, stop, stage, accept,
                                       speech_started=begin, reply_pending=reply_pending)
            if not ended or stop.is_set() or opening is None:
                return ""
            if timing is not None:
                at = getattr(microphone, "last_speech_at", None)
                if isinstance(at, (float, int)):
                    timing.mark("voice_end", at)
            captured.set()
            if confirmed:
                stage("Finishing your transcript" if opening.done() else "Audio buffered · preparing speech recognition")
            chunks.flush()
            opening.result()
            while pending:
                settle_decode()
        finally:
            abandoned.set()
            if opening is not None:
                opening.cancel()
            for job in pending:
                job.cancel()
            # A native decode or load can still be settling after Stop.
            decoder.submit(lease.close).result()

    if stop.is_set() or not confirmed or not parts:
        return ""
    if timing is not None:
        timing.mark("transcript_ready")
    return "".join(parts)
