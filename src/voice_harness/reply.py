"""Join the remote reply stream with bounded sentence-ahead playback."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, closing, nullcontext
from contextvars import copy_context
from queue import Empty, Full, Queue
from threading import Event
import time

from .contracts import DeliveryConfirmed, ReplyCompleted, ReplyFailed, ReplyText, VoiceError
from .segments import SentenceSegments
from .telemetry import online


def receive_reply(speaker, open_stream, stop, stage, update, *, interrupt=None,
                  delivery=lambda _status: None, complete_text=lambda _text: None, timing=None,
                  telemetry=None, reply_label="Kindroid", interrupt_before_confirmation=False,
                  connect=None, playback_job=lambda _stop: nullcontext()):
    speech = Queue(maxsize=8)
    failed = Event()
    input_done = Event()
    confirmed = Event()
    prompt = " · speak to interrupt" if interrupt is not None else ""
    interrupt = interrupt if interrupt is not None else Event()

    class ProviderStop:
        def is_set(self):
            return (stop.is_set() or failed.is_set()
                    or (interrupt.is_set() and (interrupt_before_confirmation or confirmed.is_set())))

    class PlaybackStop:
        def is_set(self):
            return failed.is_set() or stop.is_set() or interrupt.is_set()

    token = PlaybackStop()

    @contextmanager
    def default_connection(cancel):
        with closing(open_stream(cancel)) as stream:
            yield stream, lambda _outcome: None

    def reply_stage(message):
        if not token.is_set():
            stage(message)

    def take_segment(cancel):
        while not cancel.is_set():
            try:
                return speech.get(timeout=0.075)
            except Empty:
                if input_done.is_set():
                    return None

    def play():
        try:
            with playback_job(token), online(telemetry, "Speech synthesis", "Audio playback"):
                hooks = {"first_audio": lambda at: timing.mark("first_audio", at)} if timing else {}
                speaker.speak(take_segment, token, reply_stage, **hooks)
                if not input_done.is_set() and not token.is_set():
                    raise VoiceError("Playback ended before the reply was complete.")
        except Exception:
            failed.set()
            raise

    reply = ""
    segments = SentenceSegments()
    last_update = 0.0
    playing = None
    complete = False
    with ThreadPoolExecutor(max_workers=1, thread_name_prefix="reply-playback") as player:
        def enqueue(piece):
            nonlocal playing
            if not piece or token.is_set():
                return
            if playing is None:
                reply_stage("Generating first reply audio" + prompt)
                playing = player.submit(copy_context().run, play)
            while not token.is_set():
                try:
                    speech.put(piece, timeout=0.075)
                    return
                except Full:
                    continue

        try:
            provider_stop = ProviderStop()
            with (connect or default_connection)(provider_stop) as (stream, settle):
                for event in stream:
                    if (stop.is_set() or failed.is_set()) and not isinstance(event, (DeliveryConfirmed, ReplyCompleted)):
                        break
                    if isinstance(event, DeliveryConfirmed):
                        if not confirmed.is_set():
                            delivery("confirmed")
                            confirmed.set()
                        continue
                    if isinstance(event, ReplyFailed):
                        if not confirmed.is_set():
                            delivery(event.delivery)
                        raise VoiceError(event.message)
                    if isinstance(event, ReplyCompleted):
                        if not confirmed.is_set() or not reply.strip():
                            raise VoiceError("The reply connector completed without reply text.")
                        complete_text(reply)
                        complete = True
                        break
                    if not isinstance(event, ReplyText) or not confirmed.is_set():
                        raise VoiceError("The reply connector violated its delivery protocol.")
                    delta = event.text
                    if not delta:
                        continue
                    if not reply:
                        if timing is not None:
                            timing.mark("first_text")
                        reply_stage(f"Receiving {reply_label} reply" + prompt)
                    reply += delta
                    if len(reply) > 512 * 1024:
                        raise VoiceError(f"{reply_label} reply exceeded the display limit.")
                    now = time.monotonic()
                    if now - last_update >= 0.05:
                        update(reply, "Interrupted" if interrupt.is_set() else "Receiving")
                        last_update = now
                    if interrupt.is_set():
                        break
                    if speaker is not None:
                        for segment in segments.feed(delta):
                            if token.is_set():
                                break
                            enqueue(segment)
                if not complete and not provider_stop.is_set():
                    raise VoiceError("The connector ended without a terminal reply outcome.")
                settle("completed" if complete else "cancelled")
            if speaker is not None:
                enqueue(segments.finish())
            input_done.set()
            if playing is not None:
                reply_stage("Finishing reply playback" + prompt)
                playing.result()
            if reply:
                status = "Stopped" if stop.is_set() else "Interrupted" if interrupt.is_set() else ""
                update(reply, status)
        except Exception:
            failed.set()
            if reply:
                update(reply, "Playback failed" if complete else "Incomplete reply")
            raise
        finally:
            input_done.set()
