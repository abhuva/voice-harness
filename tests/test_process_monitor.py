from pathlib import Path
import unittest
from unittest.mock import Mock

from voice_harness.process_monitor import ProcessReadings, ProcessSampler


STARTED = 134_097_000_000_000_000
MIB = 1024 ** 2


def process(pid, parent=0, role="", offset=0):
    return {"pid": pid, "parent": parent, "role": role, "image": "fixture.exe", "started": STARTED + offset}


class ProcessMonitorTests(unittest.TestCase):
    def setUp(self):
        self.rows = [
            process(1, role="monitor"),
            process(2, 1, "monitor", 10),
            process(3, 2, "codex", 20),
            process(4, 3, "app-server", 30),
            process(5, role="voice", offset=40),
            process(6, 5, offset=50),
            process(7, role="worker", offset=60),
            process(8, 7, offset=70),
            process(9, 3, offset=5),
            process(10),
            process(11, 4, offset=35),
        ]
        self.voice = Mock(return_value={
            "host": {"pid": 5, "state": "running"},
            "diagnostics": {"modules": [], "models": [
                {"pid": 6, "kind": "tts", "backend": "cuda", "model": "Fixture", "state": "Warm"},
                {"pid": 6, "kind": "tts", "backend": "cuda", "model": "Another", "state": "Warm"},
                {"pid": None, "kind": "stt", "backend": "cpu", "model": "Shared", "state": "Warm"},
            ]},
        })
        self.codex = Mock(return_value={"pid": 3, "revision": "abcdef1", "sessions": [
            {"pid": 4, "name": "Fixture checkout", "state": "Idle", "folder": "worktree", "branch": "codex/fixture"},
            {"pid": 8, "name": "Unowned metadata", "state": "Idle", "folder": "", "branch": ""},
        ]})
        self.cpu = 10
        self.now = 20
        self.gpu = Mock()
        self.gpu.read.return_value = None, {6: 256 * MIB, 8: 512 * MIB}
        self.gpu.adapter_dedicated_bytes = 449 * MIB
        self.sampler = ProcessSampler(
            Path.cwd(), self.voice, self.codex, inventory=lambda _: self.rows, measure=self.measure,
            gpu_factory=lambda: self.gpu, monitor_pid=2, clock=lambda: self.now, cores=4,
        )
        self.addCleanup(self.sampler.close)

    def measure(self, pid):
        row = next(row for row in self.rows if row["pid"] == pid)
        return 64 * MIB, self.cpu, row["started"] + 3

    def test_groups_owned_children_and_counts_each_process_once(self):
        groups = {group["name"]: group for group in self.sampler.sample()}
        self.assertEqual(list(groups), ["Monitor", "Codex service", "Voice host", "Model worker"])
        self.assertEqual([row["pid"] for row in groups["Monitor"]["processes"]], [1, 2])
        service, app_server, tool = groups["Codex service"]["processes"]
        self.assertEqual(service["details"], ["Started from abcdef1"])
        self.assertEqual((app_server["pid"], app_server["name"], app_server["state"], app_server["depth"]),
                         (4, "Fixture checkout", "Idle", 1))
        self.assertEqual(app_server["details"], ["worktree", "codex/fixture"])
        self.assertEqual((tool["pid"], tool["depth"]), (11, 2))
        self.assertIsNone(app_server["cpu"])
        host, model = groups["Voice host"]["processes"]
        self.assertEqual(host["details"], ["stt · Shared · cpu · Warm"])
        self.assertEqual((model["pid"], model["ram"], model["vram"], len(model["details"])),
                         (6, 64 * MIB, 256 * MIB, 2))
        worker_child = groups["Model worker"]["processes"][1]
        self.assertEqual((worker_child["name"], worker_child["vram"]), ("fixture.exe", 512 * MIB))

    def test_cpu_uses_total_capacity_and_resets_when_a_pid_is_reused(self):
        self.sampler.sample()
        self.cpu = 12
        self.now += 2
        self.rows[3] = process(4, 3, "app-server", 90)
        self.gpu.read.return_value = None, None
        groups = {group["name"]: group for group in self.sampler.sample()}
        self.assertEqual(groups["Monitor"]["processes"][0]["cpu"], 25)
        reused = groups["Codex service"]["processes"][1]
        self.assertIsNone(reused["cpu"])
        self.assertIsNone(reused["vram"])
        self.assertEqual([row["pid"] for row in groups["Codex service"]["processes"]], [3, 4])

    def test_headless_services_appear_with_voice_stopped_and_older_codex_service(self):
        self.rows = [row for row in self.rows if row["pid"] not in (5, 6)]
        self.voice.return_value = None
        self.codex.return_value = None
        groups = {group["name"]: group for group in self.sampler.sample()}
        self.assertNotIn("Voice host", groups)
        codex = groups["Codex service"]
        self.assertEqual(codex["notice"], "Session details unavailable")
        self.assertEqual(codex["processes"][1]["name"], "Codex App Server")
        self.assertEqual(codex["processes"][1]["ram"], 64 * MIB)
        self.assertEqual(groups["Model worker"]["processes"][1]["vram"], 512 * MIB)

    def test_unavailable_sample_retains_last_completed_reading(self):
        sampler = Mock()
        sampler.adapter_dedicated_bytes = 449 * MIB
        sampler.sample.side_effect = [[{"name": "Monitor"}], OSError("Fixture failure")]
        readings = ProcessReadings(sampler, interval=0)
        self.addCleanup(readings.close)
        self.assertEqual(readings.read()["state"], "sampling")
        readings.pending.result(timeout=2)
        self.assertEqual(readings.read()["state"], "ready")
        with self.assertRaises(OSError):
            readings.pending.result(timeout=2)
        stale = readings.read()
        self.assertEqual(stale["state"], "unavailable")
        self.assertEqual(stale["groups"], [{"name": "Monitor"}])
        self.assertEqual(stale["adapter_vram"], 449 * MIB)
        self.assertIsNotNone(stale["at"])
