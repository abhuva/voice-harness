import base64
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import asdict
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import struct
from tempfile import TemporaryDirectory
from threading import Event, Thread
from time import monotonic
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from uuid import uuid4

import numpy as np
import requests

from voice_harness.contracts import Message, VoiceError
from voice_harness.model_discovery import Catalogue, Target
from voice_harness.node_adapters import RemoteRecognizer, RemoteSynthesis, remote_scores, run_job
from voice_harness.node_inventory import NodeIdentity
from voice_harness.node_protocol import (
    API, ModelChoice, ModelDefaults, Offer, NodeClient, NodeStatus, TtsChoice, TtsVoice, WorkerTransportError, retry_worker,
    WorkerUnavailable,
)
from voice_harness.node_worker import Busy, Handler, TtsConfiguration, Worker, WorkerConfiguration
from voice_harness.placement import AUTO, LOCAL, Peer, Placement
from voice_harness.presets import SynthesisSettings
from voice_harness.settings import Settings, WORKER_DEFAULT
from voice_harness.work_types import Lineage


SST = Offer("stt", "multilingual", "cpu")
SST_GPU = Offer("stt", "fluid-speech-pro", "vulkan")
TTS = Offer("tts", "18m", "cpu", "alba")
OFFICE_TTS = Offer("tts", "18m", "cuda", "original", "a" * 64)
JEVOS = Offer("decision", "jevos-v5", "cpu")
JEVOS_GPU = Offer("decision", "jevos-v5", "vulkan")
COMPLETION = Offer("completion", "fixture-32k", "vulkan")
MIB = 1024 ** 2


def reservation(offer):
    ident = uuid4().hex
    return {"offer": asdict(offer), "options": {}, "request_id": ident,
            "scope": asdict(Lineage("fixture-call", ident, "fixture-turn"))}


class Models:
    def __init__(self):
        self.calls = []
        self.unloaded = []

    def selection(self, offer, options):
        return options

    def execute(self, offer, options, payload, scope, stop, *, resident, progress=None, recheck=None):
        self.calls.append((offer, options, scope, payload))
        if progress is not None:
            progress("stage", "Loading model")
            progress("stage", "Executing")
        if offer.kind == "stt":
            return {"text": "Synthetic transcript"}
        if offer.kind == "tts":
            return {"rate": 24000, "pcm": base64.b64encode(struct.pack("<f", 0.1)).decode()}
        return {"scores": [0.75]}

    def unload(self, *, only=None):
        self.unloaded.append(only)

    def decision_resident(self, offer):
        return any(call[0] == offer for call in self.calls) and "decision" not in self.unloaded

    def model_ready(self, offer, options):
        return any(call[:2] == (offer, options) for call in self.calls) and offer.kind not in self.unloaded


class NodeTests(unittest.TestCase):
    def setUp(self):
        self.identity = NodeIdentity(str(uuid4()), "Fixture office")
        self.models = Models()
        self.tts_path = Path(self.enterContext(TemporaryDirectory())) / "worker-tts.json"
        self.voices = (TtsVoice(TtsChoice(TTS), "Alba"), TtsVoice(TtsChoice(OFFICE_TTS), "Office only"))
        self.offers = (SST, TTS, JEVOS, OFFICE_TTS, SST_GPU, JEVOS_GPU)
        self.scoring = (ModelChoice(JEVOS), ModelChoice(JEVOS_GPU))
        self.recognition = (ModelChoice(SST, 4), ModelChoice(SST_GPU, 6))
        model_settings = {
            "stt": WorkerConfiguration(self.tts_path.with_name("worker-stt.json"), self.recognition, SST, ModelDefaults),
            "decision": WorkerConfiguration(self.tts_path.with_name("worker-decision.json"), self.scoring, JEVOS, ModelDefaults),
        }
        self.worker = Worker(self.identity, self.offers, self.models, model_settings=model_settings,
                             tts=TtsConfiguration(self.tts_path, self.voices),
                             read_ram=lambda: 12000 * MIB, read_vram=lambda: 16000 * MIB)
        self.worker.start()
        self.addCleanup(self.worker.close)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.worker = self.worker
        self.server.clients = {"127.0.0.1"}
        self.key = "1" * 64
        self.server.authorization = ("Bearer " + self.key).encode()
        Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        self.client = NodeClient(self.url, self.key, self.identity.ident, name="Office PC")
        self.scope = Lineage("call-fixture", "call-job", "turn-fixture")

    def test_remote_adapters_and_receipts(self):
        stop = Event()
        self.assertEqual(self.client.status().offers, self.offers)
        recognizer = RemoteRecognizer(self.client, SST, 2, self.scope, stop)
        self.assertEqual(recognizer.transcribe(np.zeros((160, 1), dtype=np.int16)), "Synthetic transcript")
        synth = RemoteSynthesis(self.client, TTS, 0.3, self.scope)
        synth.set_turn("reply-fixture")
        self.assertEqual(synth.render("Synthetic reply.", stop).rate, 24000)
        messages = [Message(str(i), "Fixture", "Synthetic message") for i in range(3)]
        self.assertEqual(remote_scores(self.client, JEVOS, self.scope, messages, ("Synthetic question?",), stop), (0.75,))
        self.assertEqual([call[2].turn_id for call in self.models.calls],
                         ["turn-fixture", "reply-fixture", "turn-fixture"])
        self.assertEqual(len({call[2].job_id for call in self.models.calls}), 3)
        self.assertEqual(self.worker.claims, {})

    def test_synthesis_uses_separate_execution_and_result_time_limits(self):
        release = Event()
        execute = self.models.execute
        request = self.client.request
        readings = []

        def delayed(*args, **kwargs):
            release.wait(5)
            return execute(*args, **kwargs)

        def observe(method, path, payload=None, **options):
            if method == "GET" and path.startswith("/jobs/") and not readings:
                now = monotonic()
                with self.worker.lock:
                    claim = self.worker.claims[path.rsplit("/", 1)[1]]
                    readings.append((claim.deadline - now, options["deadline"] - now, options["timeout"]))
                release.set()
            return request(method, path, payload, **options)

        with patch.object(self.models, "execute", side_effect=delayed), \
                patch.object(self.client, "request", side_effect=observe):
            result = RemoteSynthesis(self.client, TTS, 0.3, self.scope).render("Fixture speech.", Event())
        self.assertEqual(result.rate, 24000)
        [(worker_budget, recovery, timeout)] = readings
        self.assertAlmostEqual(worker_budget, 240, delta=3)
        self.assertAlmostEqual(recovery, 30, delta=1)
        self.assertEqual(timeout, 15)

    def test_worker_rejects_bad_key_identity_and_web_origin(self):
        with self.assertRaises(WorkerUnavailable):
            NodeClient(self.url, "0" * 64, self.identity.ident).status()
        with self.assertRaises(WorkerUnavailable):
            NodeClient(self.url, self.key, str(uuid4())).status()
        with requests.Session() as session:
            session.trust_env = False
            response = session.get(self.url + API + "/status",
                                   headers={"Authorization": "Bearer " + self.key, "Origin": "http://localhost"},
                                   timeout=2)
        self.assertEqual(response.status_code, 403)

    def test_worker_monitor_returns_only_activity_from_the_observing_caller(self):
        private_scope = Lineage("private call", "private job", "private turn")
        self.worker.reserve({"offer": asdict(SST), "options": {"threads": 2}, "scope": asdict(private_scope)},
                            observer="100.64.10.2")
        # A TTS execution can complete beside the reserved SST slot.
        synth = RemoteSynthesis(self.client, TTS, 0.3, self.scope)
        synth.set_turn(self.scope.turn_id)
        self.assertIsNotNone(synth.render("Synthetic reply", Event()))
        self.assertIsNone(self.client.status().observation)
        data = self.client.status(monitoring=True).observation
        self.assertEqual([span["stage"] for span in data["activity"]],
                         ["Reserved", "Starting", "Loading model", "Executing"])
        self.assertTrue(all(span["turn"] == self.scope.turn_id for span in data["activity"]))
        self.assertEqual(data["activity"][-1]["outcome"], "completed")

    def test_job_operations_are_limited_to_the_reserving_caller(self):
        owner, other = "100.64.10.2", "100.64.10.3"
        receipt = self.worker.reserve({"offer": asdict(SST), "options": {"threads": 2},
                                       "scope": asdict(self.scope)}, observer=owner)
        ident = receipt["id"]
        for operation, args in ((self.worker.input_limit, ()), (self.worker.inspect, ()),
                                (self.worker.submit, ({"pcm": "AA=="},)), (self.worker.cancel, ())):
            with self.assertRaises(KeyError):
                operation(ident, *args, observer=other)
        self.assertEqual(self.worker.inspect(ident, observer=owner)["state"], "reserved")
        self.worker.cancel(ident, observer=owner)

    def test_deadline_and_cancellation_interrupt_a_blocked_response(self):
        from http.server import BaseHTTPRequestHandler

        reading, release = Event(), Event()

        class SlowResponse(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"{")
                self.wfile.flush()
                reading.set()
                release.wait(2.5)

        with ThreadingHTTPServer(("127.0.0.1", 0), SlowResponse) as server:
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                client = NodeClient(f"http://127.0.0.1:{server.server_port}", self.key, self.identity.ident)
                def read(**limits):
                    return client.request("GET", "/status", **limits)

                start = monotonic()
                with self.assertRaisesRegex(WorkerTransportError, "deadline"):
                    retry_worker(read, Event(), deadline=start + 0.25)
                self.assertTrue(reading.is_set())
                self.assertLess(monotonic() - start, 1.5)
                reading.clear()
                stop = Event()
                with ThreadPoolExecutor(max_workers=1) as executor:
                    future = executor.submit(retry_worker, read, stop)
                    self.assertTrue(reading.wait(1))
                    stop.set()
                    self.assertIsNone(future.result(timeout=1))
            finally:
                release.set()
                server.shutdown()
                thread.join(2)

    def test_lost_reservation_submission_and_result_responses_reuse_one_job(self):
        request = self.client.request
        reserve_calls, submit_calls, stages = [], [], []
        result_lost = False

        def intermittent(method, path, payload=None, **kwargs):
            if method == "POST" and path == "/jobs":
                reserve_calls.append(payload["request_id"])
                receipt = request(method, path, payload, **kwargs)
                if len(reserve_calls) == 1:
                    raise WorkerTransportError("Reservation response lost.")
                return receipt
            if method == "POST":
                submit_calls.append(path)
                if len(submit_calls) == 1:
                    raise WorkerTransportError("Input did not arrive.")
                receipt = request(method, path, payload, **kwargs)
                if len(submit_calls) == 2:
                    with self.assertRaises(VoiceError):
                        request(method, path, {"pcm": "AAAA"}, **kwargs)
                    raise WorkerTransportError("Submission response lost.")
                return receipt
            nonlocal result_lost
            if method == "GET" and len(submit_calls) >= 2 and not result_lost:
                result_lost = True
                raise WorkerTransportError("Could not read the latest receipt.")
            return request(method, path, payload, **kwargs)

        with patch.object(self.client, "request", side_effect=intermittent):
            output = RemoteRecognizer(self.client, SST, 2, self.scope, Event(), stage=stages.append).transcribe(
                np.zeros((160, 1), dtype=np.int16))
        self.assertEqual(output, "Synthetic transcript")
        self.assertEqual(len(self.models.calls), 1)
        self.assertTrue(result_lost)
        self.assertEqual(reserve_calls, [reserve_calls[0]] * 2)
        self.assertEqual(submit_calls, ["/jobs/" + reserve_calls[0]] * 3)
        self.assertTrue(all(text.startswith("SST on Office PC") for text in stages))
        self.assertEqual(self.worker.claims, {})

    def test_job_errors_identify_module_node_and_phase(self):
        with patch.object(self.client, "request", side_effect=WorkerUnavailable("HTTP 403")):
            for offer, label in ((TTS, "TTS"), (SST, "SST"), (JEVOS, "Jevos")):
                with self.assertRaisesRegex(WorkerUnavailable, f"{label} on Office PC.*reserving job.*403"):
                    run_job(self.client, offer, {}, self.scope, {}, Event())

    def test_worker_status_survives_short_probe_gaps(self):
        peer = Peer("Office PC", self.client, ("tts",))
        previous = Placement._probe(peer, None, None)
        with patch.object(self.client, "status", side_effect=WorkerTransportError("Probe timed out.")):
            missed = Placement._probe(peer, previous, None)
            missed_twice = Placement._probe(peer, missed, None)
            unavailable = Placement._probe(peer, missed_twice, None)
        self.assertEqual(missed.status, previous.status)
        self.assertEqual(missed_twice.missed_probes, 2)
        self.assertIsNone(unavailable.status)
        self.assertEqual(Placement._probe(peer, missed, None).missed_probes, 0)
        with patch.object(self.client, "status", side_effect=WorkerUnavailable("Identity mismatch.")):
            self.assertIsNone(Placement._probe(peer, previous, None).status)

    def test_jevos_stays_warm_after_idle_and_cancellation(self):
        payload = {"messages": [], "questions": []}
        self.assertEqual(run_job(self.client, JEVOS, {}, self.scope, payload, Event()), {"scores": [0.75]})
        run_job(self.client, TTS, {"temperature": 0.3}, self.scope, {"text": "Test"}, Event())
        self.worker._expire(monotonic() + 60)
        self.assertEqual(self.client.status().warm, (JEVOS,))
        self.assertEqual(self.models.unloaded, ["tts"])

        running, stopped = Event(), Event()

        def score(_offer, _options, _payload, _scope, stop, *, resident, progress=None, recheck=None):
            running.set()
            self.assertTrue(stop.wait(3))
            stopped.set()
            return {"scores": [0.5]}

        self.models.execute = score
        stop = Event()
        with ThreadPoolExecutor() as executor:
            result = executor.submit(run_job, self.client, JEVOS, {}, self.scope, payload, stop)
            self.assertTrue(running.wait(2))
            stop.set()
            self.assertIsNone(result.result(3))
            self.assertTrue(stopped.wait(2))
        deadline = monotonic() + 2
        while "decision" in self.client.status().busy and monotonic() < deadline:
            Event().wait(0.02)
        self.assertIn(JEVOS, self.client.status().warm)
        self.assertNotIn("decision", self.models.unloaded)

    def test_worker_status_remains_responsive_during_speech_unload(self):
        run_job(self.client, TTS, {"temperature": 0.3}, self.scope, {"text": "Test"}, Event())
        entered, release = Event(), Event()
        unload = self.models.unload

        def cleanup(*, only=None):
            entered.set()
            self.assertTrue(release.wait(3))
            unload(only=only)

        with patch.object(self.models, "unload", side_effect=cleanup), ThreadPoolExecutor() as executor:
            future = executor.submit(self.worker._expire, monotonic() + 60)
            try:
                self.assertTrue(entered.wait(2))
                status = self.client.status()
                self.assertIn("tts", status.busy)
                self.assertNotIn(TTS, status.warm)
            finally:
                release.set()
            future.result(2)
        self.assertNotIn("tts", self.client.status().busy)

    def test_failed_cleanup_settles_claim_and_leaves_other_capabilities_available(self):
        native_unload = self.models.unload

        def unload(*, only=None):
            if only == "stt":
                raise OSError("Synthetic close failure")
            native_unload(only=only)

        data = reservation(SST_GPU)
        ident = self.worker.reserve(data)["id"]
        with (patch.object(self.models, "execute", side_effect=VoiceError("Synthetic inference error")),
              patch.object(self.models, "unload", side_effect=unload)):
            self.worker.submit(ident, {})
            deadline = monotonic() + 2
            receipt = self.worker.inspect(ident)
            while receipt["state"] == "running" and monotonic() < deadline:
                Event().wait(0.01)
                receipt = self.worker.inspect(ident)
            self.assertEqual(receipt["state"], "failed")
            self.assertIn("cleanup could not be confirmed", receipt["result"]["error"])
        status = self.client.status()
        self.assertNotIn("stt", status.busy)
        self.assertIn(SST_GPU, status.failed)
        self.assertGreater(self.worker.quarantined["stt"][1], 0)
        with self.assertRaisesRegex(ValueError, "Restart the worker"):
            self.worker.reserve(reservation(SST))
        speaker = RemoteSynthesis(self.client, TTS, 0.3, self.scope)
        self.assertEqual(speaker.render("Synthetic reply", Event()).rate, 24000)

    def test_idle_cleanup_failure_does_not_skip_other_evictions(self):
        models = Models()
        worker = Worker(self.identity, self.offers, models)
        self.addCleanup(worker.close)
        worker.warm.update(stt=(SST_GPU, 0), tts=(TTS, 0))
        native_unload = models.unload

        def unload(*, only=None):
            if only == "stt":
                raise OSError("Synthetic close failure")
            native_unload(only=only)

        with patch.object(models, "unload", side_effect=unload):
            worker._expire(monotonic())
        self.assertEqual(models.unloaded, ["tts"])
        status = NodeStatus.decode(worker.status())
        self.assertEqual(status.busy, ())
        self.assertIn(SST_GPU, status.failed)

    def test_admission_credits_only_ready_owned_process_memory(self):
        models = Models()
        catalogue = Catalogue({COMPLETION: Target(6144, 8192, profile=SimpleNamespace(gpu_reserve_mib=1536))}, ())
        models.completion = SimpleNamespace(inventory=lambda: catalogue)
        available = [16000 * MIB, 11545 * MIB]
        usage = {}
        worker = Worker(self.identity, (SST_GPU, JEVOS_GPU), models,
                        read_ram=lambda: available[0], read_vram=lambda: available[1],
                        read_usage=lambda pids: {pid: usage.get(pid, (None, None)) for pid in pids})
        self.addCleanup(worker.close)
        worker._sample()
        ident = worker.reserve(reservation(COMPLETION))["id"]
        claim = worker.claims[ident]
        self.assertEqual(claim.state, "reserved")
        available[:] = 6000 * MIB, 4722 * MIB
        worker._sample()
        with self.assertRaises(Busy):
            worker.reserve(reservation(SST_GPU))
        claim.state = "running"
        worker._resident(claim, (101, 102))
        worker._sample()
        with self.assertRaises(Busy):
            worker.reserve(reservation(SST_GPU))
        usage.update({101: (200 * MIB, 100 * MIB), 102: (4800 * MIB, 6700 * MIB)})
        worker._sample()
        self.assertEqual(claim.observed, (5000 * MIB, 6800 * MIB))
        worker.cancel(worker.reserve(reservation(SST_GPU))["id"])
        available[1] = 3000 * MIB
        worker._sample()
        with self.assertRaises(Busy):
            worker.reserve(reservation(JEVOS_GPU))
        worker.cancel(worker.reserve(reservation(SST_GPU))["id"])
        worker._resident(claim, ())
        self.assertEqual(claim.observed, (0, 0))

    def test_worker_recovers_catalogue_after_refresh_failure(self):
        model = SimpleNamespace(inventory=lambda: Catalogue({COMPLETION: Target(6144, 8192)}, ()))
        models = Models()
        models.completion = model
        worker = Worker(self.identity, (SST,), models)
        self.addCleanup(worker.close)
        worker.readings = 16000 * MIB, 11545 * MIB
        with patch.object(model, "refresh", create=True, side_effect=[OSError("Synthetic scan failure"),
                                                                     model.inventory()]):
            worker._refresh_catalogue()
            stale = NodeStatus.decode(worker.status())
            self.assertTrue(stale.completion_stale)
            self.assertIn(COMPLETION, stale.offers)
            with self.assertRaises(Busy):
                worker.reserve(reservation(COMPLETION))
            worker.cancel(worker.reserve(reservation(SST))["id"])
            worker._refresh_catalogue()
        self.assertFalse(NodeStatus.decode(worker.status()).completion_stale)
        worker.cancel(worker.reserve(reservation(COMPLETION))["id"])

    def test_placement_discards_failed_future_and_retries(self):
        settings = Settings(self.tts_path.parent / "future", self.tts_path.parent)
        placement = Placement(settings, settings.assets)
        self.addCleanup(placement.close)
        failed = Future()
        failed.set_exception(OSError("Synthetic placement failure"))
        prior = {LOCAL: "last verified inventory"}
        replacement = {LOCAL: "fresh inventory"}
        placement._current, placement._pending = (500, prior), failed
        with (patch("voice_harness.placement.monotonic", return_value=500) as clock,
              patch.object(placement, "_read", return_value=(501, replacement)) as read):
            self.assertIs(placement.snapshot(), prior)
            self.assertTrue(placement.discovery_error)
            self.assertIsNone(placement._pending)
            clock.return_value = 501
            self.assertIs(placement.snapshot(), prior)
            self.assertIs(placement._pending.result(2)[1], replacement)
            self.assertIs(placement.snapshot(), replacement)
            self.assertFalse(placement.discovery_error)
            read.assert_called_once_with(prior)

    def test_local_catalogue_error_keeps_other_offers_and_recovers(self):
        settings = Settings(self.tts_path.parent / "refresh", self.tts_path.parent)
        catalogue = Catalogue({COMPLETION: Target(6144, 8192)}, ())
        completion = SimpleNamespace(refresh=lambda: catalogue)
        placement = Placement(settings, settings.assets, completion=completion)
        self.addCleanup(placement.close)
        with patch("voice_harness.placement.inventory", return_value=(SST,)):
            initial = placement._read({})[1]
            with patch.object(completion, "refresh", side_effect=OSError("Synthetic catalogue failure")):
                stale = placement._read(initial)[1]
            recovered = placement._read(stale)[1]
        self.assertEqual(stale[LOCAL].status.offers, (SST, COMPLETION))
        self.assertTrue(stale[LOCAL].status.completion_stale)
        self.assertFalse(recovered[LOCAL].status.completion_stale)

    def test_automatic_and_pinned_routing_use_only_compatible_approved_nodes(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            settings = Settings(root, root / "assets")
            settings.local.mkdir()
            (settings.local / "node-peers.json").write_text(json.dumps([{
                "id": self.identity.ident, "name": "Office PC", "url": self.url, "key": self.key,
                "capabilities": ["tts"],
            }]), encoding="utf-8")
            route = Placement(settings, settings.assets / "decision")
            try:
                stop = Event()
                self.assertIsNone(route.choose(LOCAL, TTS, stop).client)
                self.assertEqual(route.choose(AUTO, TTS, stop).client.ident, self.identity.ident)
                with self.assertRaisesRegex(WorkerUnavailable, "approved SST"):
                    route.choose(self.identity.ident, SST, stop)
                with self.assertRaisesRegex(WorkerUnavailable, "lacks"):
                    route.choose(self.identity.ident, Offer("tts", "18m", "cpu", "original"), stop)
                route.save({"stt": LOCAL, "tts": self.identity.ident, "decision": AUTO})
                self.assertEqual(route.routes["tts"], self.identity.ident)
                self.assertFalse((settings.pocket / "custom.safetensors").exists())
                office = TtsChoice(OFFICE_TTS, 0.42)
                settings.save_routed_tts(self.identity.ident, office)
                self.assertEqual(settings.load_routed_tts(self.identity.ident), office)
                self.assertIsNone(settings.load_routed_tts(AUTO))
                self.assertEqual(settings.load_tts(), SynthesisSettings())
                for target in (self.identity.ident, AUTO):
                    node, offer, voice = route.choose_tts(target, SynthesisSettings(), office, stop)
                    self.assertEqual(node.client.ident, self.identity.ident)
                    self.assertEqual(offer, OFFICE_TTS)
                    self.assertEqual(voice.temperature, 0.42)
                    pcm = RemoteSynthesis(node.client, offer, voice.temperature, self.scope).render("Fixture.", stop)
                    self.assertEqual(pcm.rate, 24000)
                settings.save_routed_tts(self.identity.ident, WORKER_DEFAULT)
                node, offer, _ = route.choose_tts(self.identity.ident, SynthesisSettings(), WORKER_DEFAULT, stop)
                self.assertEqual(node.client.ident, self.identity.ident)
                self.assertEqual(offer, TTS)
            finally:
                route.close()

    def test_worker_defaults_require_separate_access_and_persist_a_valid_version(self):
        status = self.client.status()
        self.assertEqual(status.tts_voices, self.voices)
        self.assertFalse(status.tts_editable)
        choice = TtsChoice(OFFICE_TTS, 0.65)
        with self.assertRaisesRegex(VoiceError, "cannot edit"):
            self.client.save_tts_defaults(0, choice)
        self.server.settings_clients = {"tts": {"127.0.0.1"}}
        self.assertTrue(self.client.status().tts_editable)
        with self.assertRaises(VoiceError):
            NodeClient(self.url, self.key, str(uuid4())).save_tts_defaults(0, choice)
        with self.assertRaises(VoiceError):
            self.client.save_tts_defaults(0, TtsChoice(Offer("tts", "7m", "cuda", "alba")))
        saved = self.client.save_tts_defaults(0, choice)
        self.assertEqual(saved.revision, 1)
        self.assertEqual(saved.choice, choice)
        with self.assertRaisesRegex(VoiceError, "changed"):
            self.client.save_tts_defaults(0, TtsChoice(TTS))
        self.assertEqual(self.client.status().tts_defaults, saved)
        self.assertEqual(TtsConfiguration(self.tts_path, self.voices).defaults, saved)

    def test_routed_recognition_and_scoring_read_independent_revisioned_defaults(self):
        client = self.client
        self.server.settings_clients = {"stt": {"127.0.0.1"}}
        self.assertEqual(client.status().model_editable, ("stt",))
        self.assertEqual(client.status().model_defaults["decision"].choice, self.scoring[0])
        with self.assertRaisesRegex(VoiceError, "cannot edit"):
            client.save_model_defaults("decision", 0, self.scoring[1])
        with self.assertRaises(VoiceError):
            client.save_model_defaults("stt", 0, ModelChoice(Offer("stt", "german", "cpu"), 3))
        stt = client.save_model_defaults("stt", 0, self.recognition[1])
        with self.assertRaisesRegex(VoiceError, "changed"):
            client.save_model_defaults("stt", 0, self.recognition[0])
        self.server.settings_clients["decision"] = {"127.0.0.1"}
        jevos = client.save_model_defaults("decision", 0, self.scoring[1])
        self.assertEqual(client.status().model_defaults, {"stt": stt, "decision": jevos})
        self.assertEqual(WorkerConfiguration(self.tts_path.with_name("worker-stt.json"), self.recognition,
                                             SST, ModelDefaults).defaults, stt)

        root = Path(self.enterContext(TemporaryDirectory()))
        settings = Settings(root, root / "empty-assets")
        settings.local.mkdir()
        (settings.local / "node-peers.json").write_text(json.dumps([{
            "id": self.identity.ident, "name": "Office PC", "url": self.url, "key": self.key,
            "capabilities": ["stt", "decision"],
        }]), encoding="utf-8")
        route = Placement(settings, settings.assets / "decision")
        self.addCleanup(route.close)
        stop = Event()
        for fallback, effective in ((self.recognition[0], stt.choice), (self.scoring[0], jevos.choice)):
            node, choice = route.choose_model(self.identity.ident, fallback, WORKER_DEFAULT, stop)
            self.assertEqual(node.client.ident, client.ident)
            self.assertEqual(choice, effective)
            node, choice = route.choose_model(AUTO, fallback, effective, stop)
            self.assertEqual(node.client.ident, client.ident)
            self.assertEqual(choice, effective)

    def test_stop_reaches_running_worker_and_late_output_is_discarded(self):
        started, cancelled, stop = Event(), Event(), Event()

        def work(offer, options, payload, scope, claimed_stop, *, resident, progress=None):
            started.set()
            if claimed_stop.wait(2):
                cancelled.set()
            return {"text": "Late"}

        self.models.execute = work
        with ThreadPoolExecutor() as executor:
            result = executor.submit(run_job, self.client, SST, {"threads": 1}, self.scope, {"pcm": "AA=="}, stop)
            self.assertTrue(started.wait(2))
            stop.set()
            self.assertIsNone(result.result(3))
            self.assertTrue(cancelled.wait(2))
