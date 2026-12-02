"""Transcribe bounded chunks while the microphone continues the turn."""

from collections import deque
from contextlib import ExitStack
from concurrent.futures import ThreadPoolExecutor
import re
from threading import Event

from .chunks import PauseChunks
from .contracts import VoiceError


WORDS = re.compile(r"[^\W_]+(?:['’-][^\W_]+)*")
AUDIO_GAP = "[...]"


def capture_turn(microphone, open_recognizer, settings, stop, stage, draft, *, capture_started, speech_started,
                 reply_pending, minimum_words=0, timing=None):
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

    def decode(samples, paragraph, phrase_id):
        nonlocal previous, chars, phrase, words, confirmed
        if stop.is_set() or abandoned.is_set():
            return
        recognizer = opening.result()
        if recognizer is None or stop.is_set() or abandoned.is_set():
            return
        text = recognizer.transcribe(samples).strip()
        if text and not stop.is_set() and not abandoned.is_set():
            if not confirmed:
                if phrase != phrase_id:
                    parts.clear()
                    previous, chars, words, phrase = None, 0, 0, phrase_id
                words += len(WORDS.findall(text))
            separator = ("\n\n" if previous != paragraph else " ") if parts else ""
            append_text(separator, text)
            previous = paragraph
            if not confirmed:
                if words < minimum_words:
                    return
                speech_started()
                confirmed = True
                stage("Finishing your transcript" if captured.is_set() else "Recording · pause to finish")
            draft("".join(parts))

    lease = ExitStack()
    with ThreadPoolExecutor(max_workers=1, thread_name_prefix="dictation") as decoder:
        def load():
            recognizer = lease.enter_context(open_recognizer(decode_stop, stage))
            if recognizer is not None and not stop.is_set() and not abandoned.is_set():
                if confirmed:
                    stage("Finishing your transcript" if captured.is_set() else "Recording · pause to finish")
                else:
                    stage(f"Listening · checking for {minimum_words} words in one phrase")
            return recognizer

        def begin(overlapped):
            nonlocal opening, confirmed
            confirmed = not minimum_words or overlapped
            capture_started()
            if confirmed:
                speech_started()
                stage("Recording · pause to finish")
            else:
                stage(f"Listening · checking for {minimum_words} words in one phrase")
            opening = decoder.submit(load)

        def enqueue(operation, *args):
            if len(pending) >= 32:
                raise VoiceError("Dictation fell behind. This turn was not sent.")
            pending.append(decoder.submit(operation, *args))

        def submit(samples, paragraph, phrase_id):
            enqueue(decode, samples, paragraph, phrase_id)

        chunks = PauseChunks(settings.chunk, settings.paragraph, submit)

        def accept(block, active):
            if opening is not None and opening.done():
                opening.result()
            while pending and pending[0].done():
                pending.popleft().result()
            if block is None:
                chunks.break_phrase()
                enqueue(mark_gap)
            else:
                chunks.accept(block, active)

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
                pending.popleft().result()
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
