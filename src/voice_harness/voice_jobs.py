"""Offline operations submitted through the same foreground gate as calls."""

from contextlib import ExitStack
from socket import gethostname

from .cloning import clone_voice
from .contracts import VoiceError
from .encoder import PocketEncoder
from .harness import Outcome
from .node_adapters import RemoteSynthesis
from .recordings import import_recording
from .playback import AudioPlayback
from .segments import paragraph_segments
from .speaker import SynthesizedSpeech


def import_clips(library, sources, context, stop):
    imported = []
    total = len(sources)
    context.report("progress", 0, total, "recordings imported")
    try:
        for source in sources:
            name = import_recording(library.samples, source, stop)
            if name is None:
                break
            imported.append(name)
            context.report("progress", len(imported), total, "recordings imported")
    except VoiceError as exc:
        return Outcome(f"Import failed · {len(imported)} of {total} recordings imported. {exc}")
    finally:
        if imported:
            context.report("imported", tuple(imported))
    prefix = "Import stopped · " if len(imported) < total else ""
    return Outcome(f"{prefix}{len(imported)} of {total} recordings imported.")


def build_preset(library, recipe, context, stop):
    encoder = PocketEncoder(library.root,
                            process_started=lambda pid: context.harness.watch_process(context.job, pid))
    ident = clone_voice(library, encoder, recipe, stop,
                        lambda text: context.report("stage", text),
                        lambda *values: context.report("progress", *values))
    if ident is not None:
        context.report("cloned", ident)
        return Outcome("Voice preset saved.")
    return Outcome("Voice cloning stopped.")


def preview_voice(factory, settings, text, context, stop, *, placement=None, target="local", preference=None,
                  playback_factory=AudioPlayback):
    segments = paragraph_segments(text)
    if not segments:
        raise VoiceError("Enter text to preview.")
    harness, job = context.harness, context.job

    def create():
        return factory.create(settings, process_started=lambda pid: harness.watch_process(job, pid))

    def stage(message):
        context.report("stage", message)

    with ExitStack() as stack:
        location = None
        if placement is not None:
            stage("Checking speech synthesis placement")
            location, offer, voice = placement.choose_tts(target, settings.synthesis, preference, stop)
            settings = settings.output.apply_to(voice)
            if location is not None:
                context.report("route", f"TTS · {location.name}")
        else:
            context.report("route", f"TTS · {gethostname()}")
        if stop.is_set():
            return "Voice preview stopped."
        if location is not None and location.client is not None:
            model = RemoteSynthesis(location.client, offer, settings.temperature, job.work.scope, stage)
        else:
            model = stack.enter_context(harness.models.borrow(factory.key(settings), create, stop, stage, job.work.scope))
            if model is None:
                return "Voice preview stopped."
            harness.watch_process(job, model.process_id, warm=True)
        harness.ready(job)
        speaker = SynthesizedSpeech(model, playback_factory(
            settings, lambda *values: context.report("speaker_level", *values)))
        total = len(segments)
        context.report("progress", 0, total, "preview segments queued for playback")
        remaining = iter(segments)
        speaker.speak(lambda _cancel: next(remaining, None), stop, stage,
                      played=lambda done: context.report("progress", done, total, "preview segments queued for playback"))
    return "Voice preview finished."
