"""Compose the native and network adapters for a call operation."""

from contextlib import ExitStack, contextmanager, nullcontext
from dataclasses import replace
from threading import Lock
from time import monotonic

from .call import run_call
from .contracts import Message
from .echo import EchoProcessor, PlaybackReference
from .fluid_vulkan import COLD_HOST_BYTES, FluidVulkan
from .llm import ChatClient
from .microphone import WindowsMicrophone
from .node_adapters import RemoteRecognizer, RemoteSynthesis
from .node_inventory import stt_offer
from .node_protocol import ModelChoice
from .placement import LOCAL
from .provider import KindroidClient
from .playback import AudioPlayback
from .recognizer import DictateRecognizer, recognition_key
from .speaker import SynthesizedSpeech
from .speech_input import SpeechInput
from .work_types import Lineage, ResourceProfile


def call_profile(call_input, playback, synthesis, *, recognition_local=True, synthesis_local=True):
    voice, threads = synthesis.resources(playback)
    recognition = "on-demand STT" if call_input.stt_on_demand else "resident STT"
    if call_input.stt_backend == "vulkan":
        recognition += " · Vulkan"
    if not recognition_local:
        recognition = "remote STT"
    if playback.speed and not synthesis_local:
        voice = "remote " + voice
    return ResourceProfile(
        cpu_threads=(call_input.threads if recognition_local else 0) + (threads if synthesis_local else 0),
        basis=f"{call_input.model}/{call_input.threads} threads · TTS {voice} · {recognition}",
    )


class CallOperation:
    def __init__(self, settings, call_input, playback, *, reply_profile=None, phone=None,
                 desktop_phone_output=False, receiver=None, placement=None, targets=None, tts_preference=None,
                 sst_preference=None, kindroid_cooldown=None):
        self.settings = settings
        self.call_input = call_input
        self.playback = playback
        self.reply_profile = reply_profile
        self.kindroid_cooldown = kindroid_cooldown
        self.phone = phone
        self.desktop_phone_output = desktop_phone_output
        self.receiver = receiver
        self.placement = placement
        self.targets = targets or {"stt": LOCAL, "tts": LOCAL}
        self.tts_preference = tts_preference
        self.sst_preference = sst_preference
        self.speaker = None
        self._playback_lock = Lock()

    def tune(self, output):
        with self._playback_lock:
            playback = output.apply_to(self.playback.synthesis)
            self.playback = playback
            if self.speaker is not None:
                self.speaker.sink.settings = playback

    def __call__(self, context, stop):
        profile = self.reply_profile
        provider = (KindroidClient(*self.settings.credentials(), cooldown=self.kindroid_cooldown) if profile is None
                    else ChatClient(profile, self.settings.reply_key(profile.credential)))

        def mic_level(*values):
            context.report("mic_level", *values)

        def speaker_level(*values):
            context.report("speaker_level", *values)

        reference = None
        if self.phone is None:
            reference = PlaybackReference()
            enhancement = EchoProcessor(reference)
            microphone = SpeechInput(WindowsMicrophone(), enhancement, mic_level)
        else:
            microphone = self.phone.microphone(mic_level)
        harness, job = context.harness, context.job
        scope = job.work.scope

        def stage(text):
            context.report("stage", text)

        recognition, synthesis = None, None
        synthesis_offer = None
        if self.placement is not None:
            if any(self.targets[kind] != LOCAL for kind in self.targets if kind != "decision"):
                stage("Checking speech model placement")
            recognition, choice = self.placement.choose_model(
                self.targets["stt"], ModelChoice(stt_offer(self.call_input), self.call_input.threads),
                self.sst_preference, stop)
            offer = choice.offer
            self.call_input = replace(self.call_input, model=offer.model, stt_backend=offer.backend,
                                      threads=choice.threads)
            if self.playback.speed:
                synthesis, synthesis_offer, voice = self.placement.choose_tts(
                    self.targets["tts"], self.playback.synthesis, self.tts_preference, stop)
                with self._playback_lock:
                    self.playback = self.playback.output.apply_to(voice)
            if stop.is_set():
                return "Call stopped."
            output_node = f"TTS · {synthesis.name}" if synthesis is not None else "TTS · muted"
            context.report("route", f"SST · {recognition.name}   |   {output_node}")

        remote_stt = recognition is not None and recognition.client is not None
        remote_tts = synthesis is not None and synthesis.client is not None

        vulkan = self.call_input.stt_backend == "vulkan"
        vulkan_directory = self.settings.fluid_vulkan if vulkan else None
        stt_key = recognition_key(self.settings.dictate, self.call_input, vulkan_directory=vulkan_directory)

        def create_recognizer():
            if vulkan:
                return FluidVulkan(vulkan_directory, self.call_input.threads,
                                   lambda pid: harness.watch_process(job, pid, slot="stt"))
            recognizer = DictateRecognizer(self.settings.dictate)
            recognizer.select_model(self.call_input.model, self.call_input.threads)
            return recognizer

        def recognition_startup(token, status):
            return harness.recognition_startup(job, token, status, load_bytes=COLD_HOST_BYTES if vulkan else 0)

        @contextmanager
        def recognize_on_demand(turn_id, turn_stop, status):
            turn = Lineage(scope.workflow_id, scope.job_id, turn_id)
            with harness.telemetry.online("Speech recognition"), harness.models.borrow(
                stt_key, create_recognizer, turn_stop, status, turn,
                before_load=lambda: recognition_startup(turn_stop, status),
                expires_at=lambda: (microphone.last_speech_at or monotonic()) + self.call_input.stt_idle,
            ) as recognizer:
                if vulkan and recognizer is not None:
                    harness.watch_process(job, recognizer.process_id, warm=True, slot="stt")
                yield recognizer

        def create_synthesizer():
            return self.settings.synthesis.create(self.playback, process_started=lambda pid: harness.watch_process(job, pid))

        def ready():
            sample = harness.ready(job)
            details = sample.description() if sample is not None else ""
            if self.phone is None and self.call_input.interrupt and self.speaker is not None and not enhancement.available:
                details += "\nInstall the WebRTC audio package to interrupt during playback."
            context.report("resources", details)

        try:
            with ExitStack() as leases:
                recognize = recognize_on_demand
                if remote_stt:
                    idle = self.call_input.stt_idle if self.call_input.stt_on_demand else None
                    if not self.call_input.stt_on_demand:
                        stage(f"Preparing SST on {recognition.name}")
                        RemoteRecognizer(recognition.client, offer, self.call_input.threads,
                                         scope, stop, idle, stage).prepare()

                    def recognize(turn_id, turn_stop, status):
                        turn = Lineage(scope.workflow_id, scope.job_id, turn_id)
                        return nullcontext(RemoteRecognizer(recognition.client, offer, self.call_input.threads,
                                                            turn, turn_stop, idle, status))
                else:
                    harness.models.evict_idle(keep=(stt_key,), only="stt", scope=scope)
                if not remote_stt and self.call_input.stt_on_demand:
                    harness.models.set_recognition_idle(self.call_input.stt_idle, scope=scope)
                elif not remote_stt:
                    leases.enter_context(harness.telemetry.online("Speech recognition"))
                    recognizer = leases.enter_context(harness.models.borrow(
                        stt_key, create_recognizer, stop, stage, scope,
                        before_load=(lambda: recognition_startup(stop, stage)) if vulkan else None,
                    ))
                    if recognizer is None:
                        return "Call stopped."
                    if vulkan:
                        harness.watch_process(job, recognizer.process_id, warm=True, slot="stt")

                    def recognize(_turn_id, _turn_stop, _status):
                        return nullcontext(recognizer)
                if self.playback.speed:
                    if remote_tts:
                        model = RemoteSynthesis(synthesis.client, synthesis_offer, self.playback.temperature,
                                                scope, stage)
                        stage(f"Preparing TTS on {synthesis.name}")
                        model.prepare(stop)
                    else:
                        model = leases.enter_context(harness.models.borrow(
                            self.settings.synthesis.key(self.playback), create_synthesizer,
                            stop, stage, scope,
                        ))
                        if model is None:
                            return "Call stopped."
                        harness.watch_process(job, model.process_id, warm=True)
                    endpoint = self.receiver or (None if self.desktop_phone_output else self.phone)
                    sink = (endpoint.playback(self.playback, speaker_level) if endpoint is not None
                            else AudioPlayback(self.playback, speaker_level, reference=reference))
                    with self._playback_lock:
                        sink.settings = self.playback
                        self.speaker = SynthesizedSpeech(model, sink)
                replay = (self.phone.record_reply if self.phone is not None and
                          not (self.desktop_phone_output or self.receiver) else lambda _: nullcontext())
                run_call(microphone, recognize, self.speaker, provider, harness.state,
                         self.call_input, stop, stage, lambda message: context.report("message", message), ready,
                         work=harness.call_work(job, cloud=True),
                         completed=lambda message: context.report("completed_message", message),
                         continue_after_failure=self.phone is not None, record_reply=replay,
                         issue=lambda label, text: context.report("call_issue", label, text))
        finally:
            with self._playback_lock:
                self.speaker = None
        return "Call ended."


def load_history(settings, context, stop):
    provider = KindroidClient(*settings.credentials())
    with context.harness.telemetry.online("Kindroid connector"):
        rows, more = provider.history(settings.history_guard, stop)
    if stop.is_set():
        return "History stopped."
    for index, (speaker, source, body) in enumerate(rows):
        context.report("history_message", Message(f"history-{index}", speaker, body, origin=source))
    if more:
        return f"Recent history · {len(rows)} shown · newer messages outside this page."
    if rows:
        return f"Recent history · {len(rows)} shown."
    return "No displayable messages in the last 24 hours."
