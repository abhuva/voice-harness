from dataclasses import asdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event, Thread
from time import monotonic
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

import requests

from voice_harness.application import Application
from voice_harness.completion import CompletionRequest, CompletionResult, GenerationSettings, completion_job_seconds, generate
from voice_harness.completion_http import CompletionHttpError, packets
from voice_harness.completion_runtime import CompletionRuntime
from voice_harness.completion_work import CompletionPreferences
from voice_harness.contracts import VoiceError
from voice_harness.harness import Harness
from voice_harness.lfm3_prompt import context_budget
from voice_harness.local_llama import LlamaProfile, gpu_slot, open_loopback
from voice_harness.model_discovery import BONSAI_COMPLETION_ID, ModelDiscovery
from voice_harness.node_inventory import NodeIdentity
from voice_harness.node_protocol import NodeClient, NodeStatus, Offer
from voice_harness.node_worker import Handler, NativeModels, Worker
from voice_harness.placement import AUTO, LOCAL, Candidate
from voice_harness.review_contract import MODEL_FILE
from voice_harness.settings import Settings
from voice_harness.state import State
from voice_harness.strata_runtime import StrataProfile
from voice_harness.task_prompts import read_prompt
from voice_harness.task_runner import TaskRunner
from voice_harness.task_store import TaskStore
from voice_harness.task_workers import TaskWorkers


OFFER = Offer("completion", "fixture-model", "cpu")
KEY = "1" * 64


class CompletionTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.enterContext(patch("voice_harness.model_discovery.runtime_home", return_value=self.root / "runtime-home"))
        self.posts = []
        self.plan = None
        self.release = Event()
        self.addCleanup(self.release.set)
        fixture = self

        class Model(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_GET(self):
                if self.path != "/v1/models":
                    return self.send_error(501)
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{"data":[{"id":"fixture-model"}]}')

            def do_POST(self):
                if self.path != "/v1/chat/completions":
                    return self.send_error(404)
                settings = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                fixture.posts.append(settings)
                self.send_response(200)
                self.end_headers()
                try:
                    if fixture.plan is not None:
                        chunk = {"choices": [{"delta": {"content": json.dumps(fixture.plan)}}]}
                        self.wfile.write(f"data: {json.dumps(chunk)}\n\ndata: [DONE]\n\n".encode())
                        return
                    self.wfile.write(b'data: {"choices":[{"delta":{"reasoning_content":"fixture detail"}}]}\n\n')
                    self.wfile.write(b'data: {"choices":[{"delta":{"content":"First "}}]}\n\n')
                    self.wfile.flush()
                    if settings["messages"][-1]["content"] == "Hold":
                        fixture.release.wait(5)
                    self.wfile.write(b'data: {"choices":[{"delta":{"content":"answer."}}]}\n\ndata: [DONE]\n\n')
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                    pass

        self.model = self.listen(Model)
        self.endpoint = f"http://127.0.0.1:{self.model.server_port}/v1/chat/completions"

    def listen(self, handler, **attributes):
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        vars(server).update(attributes)
        thread = Thread(target=server.serve_forever, daemon=True, kwargs={"poll_interval": 0.02})
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join, 2)
        self.addCleanup(server.shutdown)
        return server

    def configure(self, directory):
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "completion-endpoint.json").write_text(
            json.dumps({"endpoint": self.endpoint, "backend": "cpu", "ram_mib": 16}), "utf-8")

    def test_completion_can_run_without_qt_application(self):
        updates = []
        request = CompletionRequest("Test", system="Fixture system", generation=GenerationSettings(seed=42))
        result = generate(self.endpoint, OFFER.model, request, Event(), lambda *event: updates.append(event))
        self.assertEqual(result.text, "First answer.")
        self.assertIn(("thinking", "fixture detail"), updates)
        self.assertEqual(self.posts[0]["seed"], 42)
        self.assertEqual(self.posts[0]["messages"][0], {"role": "system", "content": "Fixture system"})
        with self.assertRaises(VoiceError):
            generate("http://example.test/v1/chat/completions", OFFER.model, request, Event())

    def test_malformed_metadata_keeps_context_from_the_selected_mount(self):
        props = {"default_generation_settings": {"n_ctx": 4096}}
        root = "http://127.0.0.1:18770/alpha"
        for token_data, expected in (({}, None), ({"tokens": [1, 2, 3]}, 3)):
            with patch("voice_harness.lfm3_prompt.metadata", side_effect=[props, {"prompt": "fixture"}, token_data]) as meta:
                budget = context_budget(root + "/v1/chat/completions", {"model": "fixture"}, Event())
                self.assertEqual((budget.prompt, budget.context), (expected, 4096))
                self.assertEqual([call.args[1] for call in meta.call_args_list],
                                 [root + "/props?model=fixture", root + "/apply-template", root + "/tokenize"])
        with patch("voice_harness.lfm3_prompt.metadata", side_effect=[props, {"unsupported": True}]):
            self.assertEqual(context_budget(root + "/v1/chat/completions", {"model": "fixture"}, Event()).context, 4096)

    def test_http_checks_cancellation_after_connection_and_preserves_port_defaults(self):
        from http.client import HTTPConnection, HTTPSConnection

        self.assertEqual((HTTPConnection("localhost", None).port, HTTPSConnection("localhost", None).port), (80, 443))
        self.assertEqual(HTTPSConnection("localhost", 5555).port, 5555)
        stop = Event()
        connection = Mock()
        connection.connect.side_effect = stop.set
        with patch("voice_harness.completion_http.HTTPConnection", return_value=connection):
            self.assertEqual(list(packets("POST", self.endpoint, {}, stop, monotonic() + 2)), [])
        connection.request.assert_not_called()
        with patch("voice_harness.completion_http.HTTPConnection", return_value=Mock()) as create:
            with self.assertRaisesRegex(CompletionHttpError, "deadline"):
                list(packets("POST", self.endpoint, {}, Event(), monotonic() - 1))
            create.return_value.request.assert_not_called()

    def test_completion_result_rejects_elapsed_integer_overflow(self):
        self.assertEqual(CompletionResult("Fixture", 0, 0).elapsed, 0)
        with self.assertRaisesRegex(VoiceError, "invalid completion result"):
            CompletionResult("Fixture", 10 ** 400)

    def test_clear_after_harness_release_discards_the_late_completion(self):
        settings = Settings(self.root / "caller", self.root)
        self.configure(settings.local)
        app = Application(settings, Harness(State(settings.local)))
        self.addCleanup(app.close)
        completed = Event()
        app.notify = lambda kind, *_: completed.set() if kind == "finished" else None
        execute = app.harness.execute
        with patch.object(app, "completion_models", return_value=((OFFER,), "")):
            def clear_before_finalize(*args, **kwargs):
                result = execute(*args, **kwargs)
                app.clear_completion()
                return result

            with patch.object(app.harness, "execute", side_effect=clear_before_finalize):
                app.start_completion(LOCAL, OFFER, CompletionRequest("First"))
                self.assertTrue(completed.wait(3))
            self.assertFalse(app.completion_conversation.history)
            completed.clear()
            app.start_completion(LOCAL, OFFER, CompletionRequest("Second"), include_history=True)
            self.assertTrue(completed.wait(3))
            self.assertEqual(len(self.posts[-1]["messages"]), 2)
            self.assertEqual(app.completion_conversation.history[-1][0], "Second")

            with patch("voice_harness.application.Thread") as thread:
                thread.return_value.start.side_effect = RuntimeError("Synthetic start failure")
                with self.assertRaisesRegex(VoiceError, "Could not start text completion"):
                    app.start_completion(LOCAL, OFFER, CompletionRequest("Third"))
            self.assertIsNone(app.active)

    def test_automatic_local_completion_reserves_expected_host_ram(self):
        from voice_harness.admission import Admission

        settings = Settings(self.root / "caller", self.root)
        self.configure(settings.local)
        app = Application(settings, Harness(State(settings.local), admission=Admission(lambda: 8 * 1024 ** 3)))
        self.addCleanup(app.close)
        done = Event()
        app.notify = lambda kind, *_: done.set() if kind == "finished" else None
        reserved = []

        def complete(_offer, _request, _stop, _report):
            reserved.append(app.harness._reservations[app.active.job.id].memory)
            return CompletionResult("Fixture", 0)

        with (patch.object(app, "completion_models", return_value=((OFFER,), "")),
              patch.object(app.placement, "choose", return_value=Candidate("Fixture host")),
              patch.object(app.completion, "generate", side_effect=complete)):
            app.start_completion(AUTO, OFFER, CompletionRequest("Test"))
            self.assertTrue(done.wait(3))
        self.assertEqual(reserved, [16 * 1024 ** 2])

    def test_profile_checks_the_configured_gpu_reading(self):
        from subprocess import CompletedProcess
        from dataclasses import replace

        profile = LlamaProfile(self.root / "fixture.gguf", self.root / "fixture.exe", "fixture", "vulkan",
                               4096, 16, 2048, ("--device", "Vulkan1"), gpu_reserve_mib=0)
        device_list = b"  Vulkan0: NVIDIA fixture A (8192 MiB, 4096 MiB free)\r\n  Vulkan1: fixture B (8192 MiB, 1024 MiB free)\r\n"
        probe = CompletedProcess([], 0, device_list, b"")
        with (patch("voice_harness.local_llama.subprocess.run", return_value=probe),
              patch("voice_harness.local_llama.available_memory", return_value=4096 * 1024 ** 2)):
            with self.assertRaisesRegex(VoiceError, "Vulkan1 needs"):
                profile.require_capacity()
            self.assertEqual(replace(profile, flags=("--device", "Vulkan0")).require_capacity(), "Vulkan0")
            with self.assertRaisesRegex(VoiceError, "Could not match vulkan"):
                replace(profile, flags=()).require_capacity()
            self.assertIsNone(replace(profile, flags=(), allow_unknown_vram=True).require_capacity())

    def test_managed_worker_keeps_the_target_that_was_reserved(self):
        from voice_harness.model_discovery import Catalogue, Target
        from voice_harness.work_types import Lineage

        settings = Settings(self.root / "worker", self.root)
        runtime = CompletionRuntime(settings.local)
        offer = Offer("completion", "fixture", "vulkan")
        profile = LlamaProfile(self.root / "model.gguf", self.root / "runner.exe", offer.model, offer.backend,
                               4096, 16, 32, ("--device", "Vulkan1"))
        selected = Target(profile.ram_mib, profile.vram_mib, profile=profile)
        runtime.catalogue = Catalogue({offer: selected}, ())
        worker = Worker(NodeIdentity(str(uuid4()), "Fixture worker"), (),
                        NativeModels(settings, self.root, completion=runtime),
                        read_ram=lambda: 4096 * 1024 ** 2, read_vram=lambda: None)
        self.addCleanup(worker.close)
        worker._sample()
        scope = Lineage("fixture", uuid4().hex, "turn")
        receipt = worker.reserve({"offer": asdict(offer), "options": {}, "scope": asdict(scope)})
        self.assertEqual(worker.claims[receipt["id"]].reserved_vram, 32 * 1024 ** 2)
        worker.catalogue = runtime.catalogue = Catalogue({offer: Target(1024, 2048, "http://127.0.0.1:9")}, ())
        with patch.object(runtime, "generate", return_value=CompletionResult("Fixture", 0)) as run:
            worker.submit(receipt["id"], CompletionRequest("Test").encode())
            end = monotonic() + 2
            while worker.inspect(receipt["id"])["state"] == "running" and monotonic() < end:
                Event().wait(0.01)
        self.assertEqual(worker.inspect(receipt["id"])["state"], "completed")
        self.assertIs(run.call_args.kwargs["target"], selected)

    def test_extended_prompt_and_deadline_are_version_compatible(self):
        text = "sample " * 5000
        with self.assertRaises(VoiceError):
            CompletionRequest(text)
        old = CompletionRequest("Test").encode()
        self.assertNotIn("timeout_seconds", old["generation"])
        self.assertNotIn("prompt_limit", old["generation"])
        settings = GenerationSettings(prompt_limit=65536, timeout_seconds=1200)
        request = CompletionRequest(text, generation=settings, history=((text, "Reply"),))
        encoded = request.encode()
        self.assertEqual(CompletionRequest.decode(encoded), request)
        self.assertEqual(completion_job_seconds(encoded) - completion_job_seconds(old), 1020)
        generate(self.endpoint, OFFER.model, request, Event())
        self.assertEqual(self.posts[0]["messages"][-3]["content"], text)
        self.assertEqual(self.posts[0]["messages"][-1]["content"], text)

    def test_configured_timeout_includes_waiting_for_reply(self):
        request = CompletionRequest("Hold", generation=GenerationSettings(timeout_seconds=1))
        with self.assertRaisesRegex(VoiceError, "exceeded its deadline"):
            generate(self.endpoint, OFFER.model, request, Event())

    def test_context_remains_visible_when_runtime_counts_server_side(self):
        with patch("voice_harness.lfm3_prompt.metadata",
                   side_effect=[{"default_generation_settings": {"n_ctx": 32768}}, None]):
            counted = context_budget(self.endpoint, {"model": OFFER.model}, Event())
        self.assertIsNone(counted.prompt)
        self.assertIn("32,768 context tokens", counted.display(192))

    def test_managed_loopback_reports_owned_processes_and_clears_them_on_exit(self):
        source = """
from http.server import BaseHTTPRequestHandler, HTTPServer
import os
import sys

class Ready(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header('X-Fixture-Pid', str(os.getpid()))
        self.end_headers()

HTTPServer(('127.0.0.1', int(sys.argv[1])), Ready).serve_forever()
"""
        observations = []

        def command(port):
            return [sys.executable, "-c", source, str(port)]

        with open_loopback(command, Event(), timeout=4, label="Fixture", resident=observations.append) as url:
            self.assertTrue(url.startswith("http://127.0.0.1:"))
            self.assertEqual(len(observations), 1)
            with requests.get(url + "/health", timeout=2) as response:
                self.assertIn(int(response.headers["X-Fixture-Pid"]), observations[0])
        self.assertEqual(observations[-1], ())

    def test_completion_catalogue_can_recover_and_gates_stale_execution(self):
        self.configure(self.root / "var")
        runtime = CompletionRuntime(self.root / "var")
        expected = runtime.refresh()
        with patch.object(runtime.discovery, "scan", side_effect=OSError("Synthetic filesystem failure")):
            with self.assertRaises(OSError):
                runtime.refresh()
        self.assertIs(runtime.inventory(), expected)
        with self.assertRaisesRegex(VoiceError, "could not be refreshed"):
            runtime.generate(OFFER, CompletionRequest("Test"), Event(), lambda *_: None)
        runtime.refresh()
        result = runtime.generate(OFFER, CompletionRequest("Test"), Event(), lambda *_: None)
        self.assertEqual(result.text, "First answer.")

    def test_strata_offer_uses_managed_loopback_runtime(self):
        local = self.root / "var"
        source = local / "strata"
        script = source / "terminal/serve/server.py"
        script.parent.mkdir(parents=True)
        script.touch()
        (local / "model.gguf").touch()
        (local / "strata-inkling.exe").touch()
        (local / "tokenizer.json").touch()
        (local / "chat_template.jinja").touch()
        (local / "model-inventory.json").write_text(json.dumps({"gguf": [{
            "id": "strata-fixture", "file": "model.gguf", "runner": "strata-inkling.exe", "engine": "strata",
            "strata_source": "strata", "backend": "cuda", "context": 32768, "ram_mib": 10240, "vram_mib": 8192,
            "vram_experts_gib": 5.5, "ram_experts_gib": 12,
        }]}), "utf-8")
        runtime = CompletionRuntime(local)
        offer = Offer("completion", "strata-fixture", "cuda")
        profile = runtime.inventory().targets[offer].profile
        self.assertIsInstance(profile, StrataProfile)
        self.assertEqual(profile.config(local / "tokenizer")["args"][-4:],
                         ["--vram-experts-gb", "5.5", "--ram-experts-gb", "12"])
        with (patch("voice_harness.completion_runtime.gpu_slot"),
              patch("voice_harness.completion_runtime.open_strata") as launch,
              patch("voice_harness.completion_runtime.generate") as generate_text):
            launch.return_value.__enter__.return_value = self.endpoint.removesuffix("/v1/chat/completions")
            runtime.generate(offer, CompletionRequest("Test"), Event(), lambda *_: None)
            self.assertEqual(launch.call_args.args[0], profile)
            self.assertFalse(generate_text.call_args.kwargs["zero_thinking_budget"])

    def test_discovers_cold_models_and_unconfigured_files_without_loading_them(self):
        local = self.root / "var"
        local.mkdir()
        models = self.root / "weights"
        models.mkdir()
        unknown = models / "unconfigured.gguf"
        unknown.touch()
        custom = models / "configured.gguf"
        custom.touch()
        runner = self.root / "llama-server.exe"
        runner.touch()
        bundled = local / "lfm3/LFM3-1.7B-Q4_K_M.gguf"
        bundled.parent.mkdir()
        bundled.touch()
        vulkan = local / "jevos-vulkan/b12777/llama-server.exe"
        vulkan.parent.mkdir(parents=True)
        vulkan.touch()
        pi = self.root / "runtime-home/pi-review"
        (pi / "runtime").mkdir(parents=True)
        (pi / MODEL_FILE).touch()
        (pi / "runtime/llama-server.exe").touch()
        cli = pi / "pi/node_modules/@earendil-works/pi-coding-agent/dist/cli.js"
        cli.parent.mkdir(parents=True)
        cli.touch()
        (local / "model-inventory.json").write_text(json.dumps({
            "directories": [str(models)], "endpoints": [{"endpoint": self.endpoint, "backend": "cpu", "ram_mib": 16}],
            "gguf": [{"id": "custom", "file": str(custom), "runner": str(runner),
                      "backend": "cpu", "context": 4096, "ram_mib": 32, "zero_thinking_budget": False}],
        }), "utf-8")
        with patch("voice_harness.model_discovery.shutil.which", return_value="node.exe"):
            runtime = CompletionRuntime(local)
            first = runtime.inventory()
            bonsai = Offer("completion", BONSAI_COMPLETION_ID, "cuda")
            cpu_model = Offer("completion", "custom", "cpu")
            lfm3 = Offer("completion", "lfm3-local", "vulkan")
            self.assertEqual(set(first.targets), {OFFER, cpu_model, bonsai, lfm3})
            self.assertEqual(first.targets[lfm3].profile.context, 4096)
            self.assertEqual(runtime.resources(bonsai), (4096 * 1024 ** 2, 9600 * 1024 ** 2))
            models_by_name = {item.model: item for item in first.models}
            self.assertEqual(models_by_name[unknown.name].reason, "No compatible launch profile configured")
            self.assertEqual(models_by_name[BONSAI_COMPLETION_ID].capabilities, ("completion", "review"))
            self.assertEqual(models_by_name[OFFER.model].source, "server")
            status = NodeStatus(str(uuid4()), "Fixture", tuple(first.targets), (), (), None, None, None,
                                discovered=first.models)
            self.assertEqual(NodeStatus.decode(json.loads(json.dumps(status.encode()))), status)
            self.assertNotIn(str(pi), json.dumps(status.encode()))
            with (patch("voice_harness.completion_runtime.open_model") as launch,
                  patch("voice_harness.completion_runtime.generate") as run):
                launch.return_value.__enter__.return_value = self.endpoint.split("/v1/")[0]
                runtime.generate(cpu_model, CompletionRequest("Test"), Event(), lambda *_: None)
                self.assertEqual(launch.call_args.args[0].model, custom)
                self.assertEqual(run.call_args.args[:2], (self.endpoint, "custom"))
                self.assertIs(run.call_args.kwargs["zero_thinking_budget"], False)
            runner.unlink()
            second = runtime.refresh()
            self.assertNotIn(cpu_model, second.targets)
            self.assertIn("Missing configured runner", [item.reason for item in second.models])

    def test_gguf_launch_options_allow_bounded_hybrid_offload(self):
        self.assertEqual(ModelDiscovery.launch_flags(
            {"device": "Vulkan1", "cpu_moe_layers": 16, "ubatch_size": 16, "warmup": False, "auto_fit": False},
            "vulkan"), ("--device", "Vulkan1", "--n-cpu-moe", "16", "--ubatch-size", "16", "--no-warmup", "--fit", "off"))
        for options in ({"device": "CUDA0"}, {"device": "Vulkan1,CPU"}, {"cpu_moe_layers": True},
                        {"cpu_moe_layers": 257}, {"ubatch_size": 0}, {"warmup": 1}, {"auto_fit": "off"}):
            with self.subTest(options=options), self.assertRaises(ValueError):
                ModelDiscovery.launch_flags(options, "vulkan")

    def test_gguf_profile_can_set_the_type_of_both_kv_caches(self):
        for cache_type in ("f16", "q8_0"):
            with self.subTest(cache_type=cache_type):
                self.assertEqual(
                    ModelDiscovery.launch_flags({"flash_attention": "on", "kv_cache_type": cache_type}, "cuda"),
                    ("--flash-attn", "on", "--cache-type-k", cache_type, "--cache-type-v", cache_type),
                )
        self.assertEqual(ModelDiscovery.launch_flags({}, "cuda"), ())
        with self.assertRaisesRegex(ValueError, "Invalid GGUF KV cache type"):
            ModelDiscovery.launch_flags({"kv_cache_type": ["q8_0"]}, "cuda")
        with self.assertRaisesRegex(ValueError, "requires flash attention"):
            ModelDiscovery.launch_flags({"flash_attention": "off", "kv_cache_type": "q8_0"}, "cuda")
        self.assertEqual(
            ModelDiscovery.launch_flags({"flash_attention": "off", "kv_cache_type": "f16"}, "cuda"),
            ("--flash-attn", "off", "--cache-type-k", "f16", "--cache-type-v", "f16"),
        )

    def test_zero_effort_can_omit_the_runtime_token_clamp(self):
        settings = GenerationSettings(thinking="off")
        self.assertEqual(settings.sampling()["reasoning_budget_tokens"], 0)
        compatible = settings.sampling(zero_thinking_budget=False)
        self.assertNotIn("reasoning_budget_tokens", compatible)
        self.assertEqual(compatible["reasoning_effort"], "none")
        self.assertEqual(GenerationSettings(thinking="on", thinking_limit=72)
                         .sampling(zero_thinking_budget=False)["reasoning_budget_tokens"], 72)

    def test_gpu_reservation_excludes_another_process_and_releases(self):
        path = self.root / "shared-gpu.lock"
        script = ("import sys; sys.path.insert(0, sys.argv[2]); from pathlib import Path; "
                  "from voice_harness.local_llama import gpu_slot; "
                  "from voice_harness.contracts import VoiceError\n"
                  "try:\n with gpu_slot(Path(sys.argv[1])): print('acquired')\n"
                  "except VoiceError: print('busy')\n")
        source = Path(__file__).resolve().parents[1] / "src"

        def reading():
            result = subprocess.run([sys.executable, "-c", script, str(path), str(source)],
                                    capture_output=True, timeout=10)
            self.assertEqual(result.returncode, 0, result.stderr.decode(errors="replace"))
            return result.stdout.strip()

        with gpu_slot(path):
            self.assertEqual(reading(), b"busy")
        self.assertEqual(reading(), b"acquired")

    def office_worker(self):
        office = Settings(self.root / "office", self.root / "assets")
        self.configure(office.local)
        runtime = CompletionRuntime(office.local)
        ident = str(uuid4())
        worker = Worker(NodeIdentity(ident, "Fixture Office"), runtime.offers(),
                        NativeModels(office, office.assets, completion=runtime),
                        read_ram=lambda: 8 * 1024 ** 3, read_vram=lambda: None)
        worker.start()
        self.addCleanup(worker.close)
        server = self.listen(Handler, worker=worker, clients={"127.0.0.1"}, settings_clients={},
                             authorization=("Bearer " + KEY).encode())
        origin = f"http://127.0.0.1:{server.server_port}"
        return worker, ident, origin

    def test_task_planning_runs_model_advertised_only_by_an_approved_worker(self):
        _, ident, origin = self.office_worker()
        settings = Settings(self.root / "caller", self.root / "assets")
        settings.local.mkdir(parents=True)
        (settings.local / "completion-endpoint.json").write_text(json.dumps({
            "endpoint": f"http://127.0.0.1:{self.model.server_port}/absent/chat/completions",
            "backend": "cpu",
            "ram_mib": 16,
        }), "utf-8")
        (settings.local / "node-peers.json").write_text(json.dumps([
            {"id": ident, "name": "Fixture Office", "url": origin, "key": KEY, "capabilities": ["completion"]}
        ]), "utf-8")
        app = Application(settings, Harness(State(settings.local)))
        self.addCleanup(app.close)
        store = TaskStore(settings.local.resolve() / "tasks")
        store.prepare()
        self.plan = {"title": "Check reconnect", "description": "Time the reconnect",
                     "kind": "report", "acceptance": "Record elapsed time", "ready": True}
        workers = TaskWorkers(app.harness, app.completion, None, app.placement)
        runner = TaskRunner(store, app.harness, workers)

        store.change({"action": "rules", "rules": {"model": OFFER.model}})
        note = "Measure reconnect time."
        store.capture(note)
        task, rules, evidence = runner.next_task()
        runner.finish(task, runner.execute(task, rules, evidence))
        self.assertEqual(store.detail(task["id"])["state"], "needs_you")
        self.assertEqual(self.posts, [])

        offer = asdict(OFFER)
        store.prompt_choices()
        path = store.prompts / "remote-planning.md"
        system = "Fixture planning prompt from Markdown.\n"
        path.write_text("---\nkind: prompt\nscope: task-manager\n---\n" + system, encoding="utf-8")
        prompt = read_prompt(path)
        store.activate_prompt(prompt.name, prompt.revision)
        store.change({"action": "rules", "rules": {"model": offer}})
        saved = store.detail(task["id"])
        store.change({"action": "triage", "id": saved["id"], "revision": saved["revision"]})
        task, rules, evidence = runner.next_task()
        runner.finish(task, runner.execute(task, rules, evidence))
        self.assertEqual(app.placement.model_locations("completion")[OFFER], ["Fixture Office"])
        self.assertEqual(app.completion_destination(), LOCAL)
        self.assertEqual(app.harness.queue.status(task["attempt"]["id"]), "completed")
        self.assertEqual(store.snapshot()["rules"]["model"], offer)
        result = store.detail(task["id"])
        self.assertEqual((result["title"], result["state"]), ("Check reconnect", "ready"))
        prompt, = self.posts
        self.assertEqual(prompt["model"], OFFER.model)
        self.assertEqual([message["role"] for message in prompt["messages"]], ["system", "user"])
        self.assertEqual(prompt["messages"][0]["content"], system)
        self.assertEqual(prompt["messages"][-1]["content"], note)

    def test_application_discovers_routes_streams_and_preserves_existing_placement(self):
        worker, ident, origin = self.office_worker()
        with requests.get(origin + "/node/v1/status", headers={"Authorization": "Bearer " + KEY}, timeout=2) as reply:
            self.assertEqual(reply.json()["offers"], [])  # Older clients still decode this worker.
        status = NodeClient(origin, KEY, ident).status()
        self.assertIn(OFFER, status.offers)
        self.assertEqual([item.model for item in status.discovered], [OFFER.model])

        settings = Settings(self.root / "caller", self.root / "assets")
        self.configure(settings.local)
        (settings.local / "placement.json").write_text(json.dumps({"stt": LOCAL, "tts": AUTO, "decision": LOCAL}))
        (settings.local / "node-peers.json").write_text(json.dumps([
            {"id": ident, "name": "Fixture Office", "url": origin, "key": KEY, "capabilities": ["tts"]}
        ]))
        (settings.local / "node-capabilities.json").write_text(json.dumps({ident: ["completion"]}), "utf-8")
        events, first, finished = [], Event(), Event()

        def publish(kind, *values):
            events.append((kind, values))
            if kind == "completion_text":
                first.set()
            if kind == "finished":
                finished.set()

        app = Application(settings, Harness(State(settings.local)), notify=publish)
        self.addCleanup(app.close)
        deadline = monotonic() + 4
        while not app.completion_models(ident)[0] and monotonic() < deadline:
            Event().wait(0.02)
        self.assertEqual(app.completion_models(ident)[0], (OFFER,))
        self.assertEqual(app.completion_models(AUTO)[0], (OFFER,))
        self.assertEqual(app.placement.routes["tts"], AUTO)
        self.assertEqual(app.placement.routes["completion"], LOCAL)
        app.save_completion_route(ident)
        prefs = GenerationSettings(temperature=0.77, seed=19, prompt_limit=262144, timeout_seconds=1200)
        app.save_completion_settings(ident, OFFER, prefs)
        reloaded = CompletionPreferences(settings.local / "completion-settings.json")
        self.assertEqual(reloaded.for_model(ident, OFFER), prefs)
        self.assertEqual(reloaded.for_model(LOCAL, OFFER), GenerationSettings())

        job = app.start_completion(ident, OFFER, CompletionRequest("Hold", generation=prefs))
        self.assertTrue(first.wait(4), events)
        self.assertFalse(finished.is_set())
        self.assertGreater(next(iter(worker.claims.values())).deadline - monotonic(), 1200)
        with self.assertRaises(VoiceError):
            app.start_completion(ident, OFFER, CompletionRequest("Duplicate"))
        self.release.set()
        self.assertTrue(finished.wait(4), events)
        outcome, = [values for kind, values in events if kind == "completion_finished"]
        self.assertEqual(outcome[0], job.id)
        self.assertEqual(outcome[2].text, "First answer.")
        self.assertEqual(app.harness.queue.status(job.id), "completed")
        self.assertEqual(self.posts[0]["temperature"], 0.77)

        first.clear()
        finished.clear()
        self.release.clear()
        cancelled = app.start_completion(ident, OFFER, CompletionRequest("Hold"))
        self.assertTrue(first.wait(4), events)
        app.stop_completion()
        self.assertTrue(finished.wait(4), events)
        self.assertEqual(app.harness.queue.status(cancelled.id), "cancelled")
        last = [values for kind, values in events if kind == "completion_finished"][-1]
        self.assertEqual(last[0], cancelled.id)
        self.assertIsNone(last[2])
        self.assertEqual(len(app.completion_conversation.history), 1)
