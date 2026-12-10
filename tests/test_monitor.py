from concurrent.futures import Future
from contextlib import ExitStack
from contextlib import redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic, time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

from PyQt6.QtCore import Qt
from PyQt6.QtNetwork import QLocalServer, QLocalSocket
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QDialog, QProgressBar, QTableWidget

from voice_harness.application import Application
from voice_harness.bases_cli import main as bases_cli
from voice_harness.bases_query import query as query_base
from voice_harness.bases_store import BasesStore
from voice_harness.decision_view import DecisionHeatmap
from voice_harness.decisions import QUESTIONS, Score
from voice_harness.harness import Harness, WorkerSpec
from voice_harness.hardware import HardwareSampler, ModelUsage
from voice_harness.gpu_counters import GpuCounters, group_by_pid
from voice_harness.monitor import Monitor
from voice_harness.monitor_app import MonitorWindow
from voice_harness.monitor_inventory import TailnetInventory
from voice_harness.monitor_ipc import MonitorClient, MonitorServer, _remove_stale_socket, socket_name
from voice_harness.monitor_service import MonitorService
from voice_harness.monitor_diagnostics import Diagnostics
from voice_harness.node_protocol import NodeStatus
from voice_harness.placement import Candidate, Peer
from voice_harness.residency import ModelKey, ModelObservation
from voice_harness.settings import Settings
from voice_harness.state import State
from voice_harness.telemetry import TurnTiming
from voice_harness.work_types import Lineage, ResourceProfile, WorkRequest
from voice_harness.workspace_app import monitor_exchange, monitor_qt_args


class MonitorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def wait_for(self, condition):
        deadline = monotonic() + 4
        while not condition():
            self.assertLess(monotonic(), deadline)
            QTest.qWait(10)

    def test_retained_adapter_utilization_is_stale_until_wddm_recovers(self):
        with patch("ctypes.WinDLL", side_effect=OSError, create=True):
            counters = GpuCounters()
        counters.query = object()
        counters.engines, counters.memory = object(), object()
        counters.pdh = SimpleNamespace(PdhCollectQueryData=Mock(side_effect=(0, 1, 0, 0)))
        instance = "pid_123_luid_0x0_0x1_phys_0_eng_0_engtype_3D"
        sampler = HardwareSampler()
        sampler.gpu_counters = counters
        with patch.object(counters, "_values", side_effect=([(instance, 42)], [], None, [], [(instance, 20)], [])), \
                patch("voice_harness.hardware.gpu_readings", return_value=[]):
            first, dropped, unreadable, recovered = (sampler.sample(())[2]["gpus"][0] for _ in range(4))
        self.assertNotIn("stale", first)
        self.assertEqual(dropped, dict(first, stale=True))
        self.assertEqual(unreadable, dropped)
        self.assertEqual(recovered, dict(first, used=20))

    def test_monitor_uses_software_compositing_on_windows(self):
        self.assertEqual(monitor_qt_args("Monitor", software_rendering=False, windows=True),
                         ["Monitor", "--webEngineArgs", "--disable-gpu-compositing"])
        self.assertEqual(monitor_qt_args("Monitor", software_rendering=True, windows=True),
                         ["Monitor", "--webEngineArgs", "--disable-gpu"])
        self.assertEqual(monitor_qt_args("Monitor", software_rendering=False, windows=False), ["Monitor"])

    def test_adapter_dedicated_memory_and_process_attribution_are_independent(self):
        with patch("ctypes.WinDLL", side_effect=OSError, create=True):
            counters = GpuCounters(adapter_memory=True)
        counters.query = object()
        counters.engines, counters.memory, counters.adapter_memory = object(), object(), object()
        counters.pdh = SimpleNamespace(PdhCollectQueryData=Mock(side_effect=(0, 0, 0, 1)))
        mib = 1024 ** 2
        process_memory = [("pid_42_luid_0x0_0x1_phys_0", 5_033 * mib)]
        adapter_memory = [("luid_0x0_0x1_phys_0", 445 * mib), ("luid_0x0_0x2_phys_0", 4 * mib)]
        partial = [adapter_memory[0], ("luid_0x0_0x2_phys_0", float("nan"))]
        with patch.object(counters, "_values", side_effect=([], process_memory, adapter_memory,
                                                            [], process_memory, partial,
                                                            [], process_memory, None)) as values:
            self.assertEqual(counters.read(), ({}, {42: 5_033 * mib}))
            self.assertEqual(counters.adapter_dedicated_bytes, 449 * mib)
            values.assert_called_with(counters.adapter_memory, require_all=True)
            self.assertEqual(counters.read(), ({}, {42: 5_033 * mib}))
            self.assertIsNone(counters.adapter_dedicated_bytes)
            self.assertEqual(counters.read(), ({}, {42: 5_033 * mib}))
            self.assertIsNone(counters.adapter_dedicated_bytes)
            self.assertEqual(counters.read(), (None, None))
            self.assertIsNone(counters.adapter_dedicated_bytes)

    def test_failed_background_readings_keep_the_last_sample_and_recover(self):
        with TemporaryDirectory() as directory:
            monitor = Monitor(Harness(State(Path(directory))))
            self.addCleanup(monitor.close)
            monitor.readings.next_sample = float("inf")
            inventory = TailnetInventory()
            self.addCleanup(inventory.close)
            inventory.enabled = False
            monitor.readings.latest = (("Prior hardware reading",), {}, {"at": 1})
            inventory.nodes = ("Prior node",)
            for poller in (monitor.readings, inventory):
                poller.pending = Future()
                poller.pending.set_exception(RuntimeError("Fixture failure"))
            snapshot = monitor.snapshot()
            self.assertIn("Hardware sampling temporarily failed.", snapshot.hardware)
            self.assertIn("Prior hardware reading", snapshot.hardware)
            self.assertEqual(snapshot.resources, {"at": 1})
            self.assertEqual(inventory.poll(), ("Prior node",))
            self.assertIn("temporarily unavailable", inventory.error)
            for poller, result in ((monitor.readings, (("New reading",), {}, None)), (inventory, ("New node",))):
                self.assertIsNone(poller.pending)
                poller.pending = Future()
                poller.pending.set_result(result)
            self.assertEqual(monitor.snapshot().hardware, "New reading")
            self.assertEqual(inventory.poll(), ("New node",))
            self.assertEqual(inventory.error, "")

    def test_only_a_refused_local_socket_is_eligible_for_stale_cleanup(self):
        errors = QLocalSocket.LocalSocketError
        with patch.object(QLocalSocket, "connectToServer"), \
                patch.object(QLocalSocket, "waitForConnected", side_effect=(True, False, False)), \
                patch.object(QLocalSocket, "error", side_effect=(errors.SocketAccessError,
                                                               errors.ConnectionRefusedError)), \
                patch.object(QLocalServer, "removeServer", return_value=True) as remove:
            self.assertFalse(_remove_stale_socket("live"))
            self.assertFalse(_remove_stale_socket("inaccessible"))
            self.assertTrue(_remove_stale_socket("stale"))
        remove.assert_called_once_with("stale")

    def test_terminal_signals_from_a_retired_socket_spare_the_current_request(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            endpoint = QLocalServer()
            client = MonitorClient(root)
            try:
                self.assertTrue(endpoint.listen(socket_name(root)))
                self.assertTrue(client.request("state"))
                old_peer = client.peer
                client.reset()
                self.assertTrue(client.request("routing", {}))
                active = client.peer
                old_peer.disconnected.emit()
                old_peer.errorOccurred.emit(QLocalSocket.LocalSocketError.PeerClosedError)
                self.assertIs(client.peer, active)
                self.assertEqual(client.command, "routing")
            finally:
                client.reset()
                endpoint.close()

    def test_monitor_reconnects_during_a_call_and_shows_stages_missed_while_closed(self):
        with TemporaryDirectory() as directory, ExitStack() as cleanup:
            root = Path(directory)
            settings = Settings(root, root / "bundle")
            harness = Harness(State(settings.local))
            application = Application(settings, harness)
            cleanup.callback(application.close)
            job = harness.submit("Local fixture")
            harness.execute(job, lambda _: "Completed")
            timing = TurnTiming()
            for name, at in (("voice_end", 1), ("transcript_ready", 5.15), ("send", 5.2),
                             ("first_text", 5.7), ("first_audio", 6.05), ("first_audio", 7)):
                timing.mark(name, at)
            harness.telemetry.add_turn(Lineage("call", job.id, "turn"), timing)

            advance, ready = Event(), Event()

            def operation(context, stop):
                with harness.telemetry.online("Audio playback"):
                    advance.wait()
                    if stop.is_set():
                        return "Done"
                    context.report("stage", "Loading speech recognition")
                    context.report("stage", "Executing recognition")
                    ready.set()
                    stop.wait()
                return "Done"

            def stop_fixture():
                application.stop()
                advance.set()
                self.wait_for(lambda: application.stopped)

            service = MonitorService(application)
            service.inventory.enabled = False
            server = MonitorServer(root, service)
            cleanup.callback(server.close)
            cleanup.callback(stop_fixture)
            self.assertTrue(application._start("Call", operation, "Opening microphone"))
            monitor = MonitorWindow(root)
            cleanup.callback(monitor.close)
            monitor.show()
            self.wait_for(lambda: any(span["module"] == "Audio playback" for span in monitor.timeline.activity))
            self.assertTrue(monitor.isWindow() and monitor.isVisible())
            self.assertEqual([monitor.diagnostics.latency.item(0, column).text() for column in range(1, 4)],
                             ["4.150 s", "0.500 s", "0.350 s"])
            monitor.close()
            self.assertFalse(monitor.timer.isActive())
            background = harness.submit_work(WorkRequest("fixture.background"))
            worker = WorkerSpec("fixture", {"fixture.background": lambda *_: None},
                                lambda _: ResourceProfile(resident_bytes=0, extra_bytes=0, cpu_threads=1,
                                                          basis="fixture"))
            self.assertEqual(harness.run_next(worker), background)
            advance.set()
            self.wait_for(ready.is_set)
            self.assertFalse(application.closing)
            self.assertIsNotNone(application.active)

            reopened = MonitorWindow(root)
            cleanup.callback(reopened.close)
            reopened.show()
            self.wait_for(lambda: any(span["stage"] == "Loading speech recognition"
                                      for span in reopened.timeline.activity))
            self.assertTrue(any(span["stage"] == "Executing recognition" and span["end"] is None
                                for span in reopened.timeline.activity))
            self.assertTrue(any(span["job"] == background.scope.job_id and span["outcome"] == "completed"
                                for span in reopened.timeline.activity))
            activity_tabs = reopened.tabs.widget(1)
            self.assertEqual([activity_tabs.tabText(i).replace("&", "") for i in range(activity_tabs.count())],
                             ["Timeline", "Log", "Diagnostics"])
            self.assertEqual(reopened.timeline.findChildren(QTableWidget), [])
            reopened.tabs.setCurrentWidget(activity_tabs)
            activity_tabs.setCurrentWidget(reopened.activity_log)
            log = reopened.activity_log
            row = next(i for i in range(log.rowCount()) if log.item(i, 2).text() == "Loading speech recognition")
            log.setCurrentCell(row, 2)
            QTest.keyClick(log, Qt.Key.Key_Return)
            details = log.findChild(QDialog)
            self.assertIsNotNone(details)
            self.assertTrue(details.isVisible())
            details.close()
            application.stop()
            self.wait_for(lambda: application.stopped)
            self.wait_for(lambda: any(span["outcome"] == "cancelled" for span in reopened.timeline.activity))
            self.assertTrue(any(reopened.diagnostics.jobs.item(row, 1).text() == "Completed"
                                for row in range(reopened.diagnostics.jobs.rowCount())))
    def test_monitor_connects_to_the_headless_entry_point_without_phone(self):
        bootstrap = '''
import sys
from pathlib import Path
from PyQt6.QtCore import QTimer
from voice_harness import __main__ as host
from voice_harness.admission import Admission
from voice_harness.harness import Harness

original = host.headless_loop
host.Harness = lambda state: Harness(state, admission=Admission(available=lambda: 16 * 1024**3))
def loop(app, application, origin, runners):
    stop_file = Path(sys.argv[2]) / "stop-fixture"
    timer = QTimer(interval=40)
    timer.timeout.connect(lambda: application.close() if stop_file.exists() else None)
    timer.start()
    QTimer.singleShot(12000, application.close)
    return original(app, application, origin, runners)

host.headless_loop = loop
sys.exit(host.main())
'''
        with TemporaryDirectory() as directory:
            root = Path(directory)
            vault = root / "notes"
            vault.mkdir()
            (vault / "Tasks.base").write_text(
                """filters: 'file.ext == "md"'
views: [{name: Status, order: [note.status]}]
""", encoding="utf-8")
            note = vault / "fixture.md"
            note.write_text("---\nstatus: initial\n---\n", encoding="utf-8")
            bases = BasesStore(root / "var")
            output = StringIO()
            with redirect_stdout(output):
                self.assertEqual(bases_cli(["--root", str(root), "add-root", str(vault)]), 0)
            vault_id = json.loads(output.getvalue())["root"]
            environment = {key: value for key, value in os.environ.items()
                           if key != "VOICE_HARNESS_TAILNET_TOKEN"}
            command = [sys.executable, "-c", "import sys; sys.path.insert(0, 'src');\n" + bootstrap,
                       "--root", str(root), "--assets", str(root / "bundle"), "--headless"]
            child = subprocess.Popen(command, env=environment, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                     creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            monitor = MonitorWindow(root)
            try:
                monitor.show()
                self.wait_for(lambda: monitor.status.text() == "Connected to the local harness")
                self.assertIn("disabled", monitor.phone.availability.text())
                monitor.tabs.setCurrentWidget(monitor.phone)
                self.assertTrue(monitor.phone.output.isVisible())
                monitor.phone.output.setCurrentIndex(monitor.phone.output.findData("desktop"))
                monitor.phone.save.click()
                self.wait_for(lambda: monitor.phone.saved == "desktop")
                monitor.close()
                self.assertIsNone(child.poll())
                self.assertEqual(monitor_exchange(root, "host_status"),
                                 {"state": "running", "mode": "headless", "phone": False})
                self.assertGreater(monitor_exchange(root, "processes")["host"]["pid"], 0)
                try:
                    self.wait_for(lambda: bases.status(vault_id)["roots"][0]["checked"])
                except AssertionError:
                    self.fail(bases.status(vault_id))
                self.assertEqual(query_base(bases, vault_id, "Tasks.base")["rows"][0]["values"], ["initial"])
                with redirect_stdout(cli_result := StringIO()):
                    self.assertEqual(bases_cli(["--root", str(root), "query", vault_id, "Tasks.base",
                                                "--view-name", "Status", "--search", "Initial", "--all"]), 0)
                self.assertEqual(json.loads(cli_result.getvalue())["rows"], [{"path": "fixture.md", "values": ["initial"]}])
                if os.name == "nt":
                    note.write_text("---\nstatus: changed\n---\n", encoding="utf-8")
                    self.wait_for(lambda: query_base(bases, vault_id, "Tasks.base")["rows"][0]["values"] == ["changed"])
                operator = monitor_exchange(root, "operator_state")
                self.assertEqual(operator["session"]["title"], "Conversation")
                self.assertEqual(operator["hermes"]["origin"], "http://127.0.0.1:8642")
                profile = monitor_exchange(root, "save_model_profile", {"profile": {
                    "name": "Fixture profile", "provider": "kindroid", "settings": {
                        "key": "FIXTURE_KEY", "ai_id": "FIXTURE_AI_ID",
                    },
                }})
                monitor_exchange(root, "session_configure", {"title": "Fixture session", "model_id": profile["profile_id"]})
                operator = monitor_exchange(root, "operator_state")
                self.assertEqual(operator["session"]["title"], "Fixture session")
                session = operator["session"]["id"]
                self.assertNotIn("models", operator)
                catalog = monitor_exchange(root, "operator_catalog", {
                    "kind": "models", "revision": operator["catalog_revision"], "offset": 0,
                })
                self.assertIsNone(catalog["next"])
                self.assertIn(profile["profile_id"], dict(catalog["items"]))
                page = monitor_exchange(root, "session_page", {"id": session})["page"]
                self.assertEqual((page["id"], page["messages"]), (session, []))
                self.assertEqual(monitor_exchange(root, "stop_host")["state"], "stopping")
                self.wait_for(lambda: child.poll() is not None)
            finally:
                monitor.close()
                (root / "stop-fixture").touch()
                try:
                    stdout, stderr = child.communicate(timeout=10)
                except subprocess.TimeoutExpired:
                    child.kill()
                    stdout, stderr = child.communicate(timeout=2)
            self.assertEqual(child.returncode, 0, (stdout, stderr))
            self.assertIn(b"running without desktop windows", stdout)

    def test_nodes_routing_and_top_level_phone_settings_use_the_host(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            settings = Settings(root, root / "bundle")
            application = Application(settings, Harness(State(settings.local)))
            self.addCleanup(application.close)
            service = MonitorService(application, "https://host.fixture.ts.net")
            service.inventory.enabled = False
            sample = {"at": time(), "cpu": {"name": "Fixture CPU", "cores": 8, "used": 35},
                      "gpus": [{"name": "Fixture GPU", "used": 20, "vram_available": 8, "vram_total": 12}]}
            desktop = {"HostName": "Host", "Online": True}
            offline = {"HostName": "Offline laptop", "Online": False}
            office = {"HostName": "Office", "Online": True, "DNSName": "office.fixture.ts.net.",
                      "TailscaleIPs": ["100.64.10.7"]}
            ident = str(uuid4())
            remote = NodeStatus(ident, "Office", (), (), (), None, None, None)
            peer = Peer("Office", SimpleNamespace(url="http://100.64.10.7:18771"), ("tts",))
            application.placement.peers[ident] = peer
            candidates = {ident: Candidate("Office", remote, verified_at=monotonic())}
            service.inventory.nodes = ({"HostName": "Inventory only", "DNSName": "other.fixture.ts.net",
                                        "TailscaleIPs": ["100.64.10.8"]},)
            with (patch.object(application.tailnet, "refresh"),
                  patch.object(application.tailnet, "snapshot",
                               return_value=(True, ((True, desktop), (False, offline), (False, office)))),
                  patch.object(application.monitor.readings, "poll", return_value=(("Fixture",), {}, sample)),
                  patch.object(application.placement, "snapshot", return_value=candidates)):
                server = MonitorServer(root, service)
                self.addCleanup(server.close)
                client = MonitorWindow(root)
                self.addCleanup(client.close)
                client.show()
                self.wait_for(lambda: client.nodes.table.rowCount() == 4)
                self.assertEqual([client.tabs.tabText(i).replace("&", "") for i in range(client.tabs.count())],
                                 ["Network", "Activity", "Settings"])
                self.assertIn("Offline", client.nodes.table.item(1, 1).text())
                self.assertEqual(client.nodes.table.item(1, 5).text(), "No enrolled worker")
                self.assertEqual(client.nodes.table.item(2, 5).text(), "Worker update needed")
                self.assertIn("status unknown", client.nodes.table.item(3, 1).text())
                bar = client.nodes.table.cellWidget(0, 2).findChild(QProgressBar)
                self.assertEqual(bar.value(), 350)
                self.assertIn("65.0% available", bar.format())
                self.assertEqual(client.nodes.table.cellWidget(0, 3).findChild(QProgressBar).value(), 200)

                def report(resources):
                    status = NodeStatus(ident, "Office", (), (), (), None, None, None,
                                        observation={"version": 1, "resources": resources, "activity": []})
                    candidates[ident] = Candidate("Office", status, verified_at=monotonic())
                    server.refresh()

                report(None)
                self.wait_for(lambda: client.nodes.table.item(2, 5).text() == "Sampling")
                report(dict(sample, at=time()))
                self.wait_for(lambda: client.nodes.table.item(2, 5).text() == "Live")
                self.assertEqual(client.nodes.table.cellWidget(2, 3).findChild(QProgressBar).value(), 200)
                report(dict(sample, at=time() - 31))
                self.wait_for(lambda: client.nodes.table.item(2, 5).text() == "Stale")
                self.assertIn("last sample", client.nodes.table.item(2, 5).toolTip())

                route = client.routing.choices["completion"]
                route.setCurrentIndex(route.findData("auto"))
                client.routing.save.click()
                self.wait_for(lambda: application.placement.routes["completion"] == "auto")
                client.tabs.setCurrentWidget(client.phone)
                self.assertTrue(client.phone.link.isReadOnly())
                self.assertEqual(client.phone.link.text(), "https://host.fixture.ts.net/")
                self.assertTrue(client.phone.save.isVisible())
                self.wait_for(client.phone.save.isEnabled)
                client.phone.output.setCurrentIndex(client.phone.output.findData("desktop"))
                client.phone.save.click()
                self.wait_for(lambda: settings.load_phone_output() == "desktop")
                client.phone.receiver_host.setCurrentIndex(client.phone.receiver_host.findText("Office"))
                with patch("voice_harness.phone_view.QDesktopServices.openUrl") as open_url:
                    client.phone.open_receiver.click()
                    self.assertEqual(open_url.call_args.args[0].toString(), "https://office.fixture.ts.net/listen")
                client.close()
                server.close()
                application.close()

    def test_heatmap_shows_percentages_and_preserves_question_provenance(self):
        heatmap = DecisionHeatmap()
        heatmap.load([
            Score(1, 0, "jevos-v5", {"Older question?": 0.05}),
            Score(2, 60, "jevos-v5", {QUESTIONS[0]: 0.73, "New question?": 1.0}),
        ], (QUESTIONS[0], "New question?"))
        table = heatmap.table
        self.assertEqual((table.rowCount(), table.columnCount()), (3, 2))
        self.assertEqual(table.verticalHeaderItem(0).text(), "Anger / frustration")
        self.assertEqual(table.item(0, 1).text(), "73%")
        self.assertIsNone(table.item(0, 0))
        self.assertEqual(table.item(2, 0).text(), "5%")
        self.assertIn("Older question?", table.item(2, 0).toolTip())

    def test_model_rows_show_measured_gpu_and_distinguish_shared_cpu(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            monitor = Diagnostics()
            usage = ModelUsage(200 * 2**20, 12.5, 38.2, 480 * 2**20)
            tts = ModelObservation(ModelKey("tts", (root, "18m", "alba", 0.3, "cuda")), "Warm", None, "cuda", 123)
            cpu = ModelObservation(ModelKey("stt", (root, "german", 4, "cpu")), "Warm", 300 * 2**20, "cpu")
            snapshot = type("Snapshot", (), {"models": (tts, cpu), "hardware": "", "usage": {"cuda": usage},
                                              "load_seconds": None, "released_bytes": None, "modules": (),
                                              "jobs": (), "turns": ()})
            data = MonitorService._diagnostics(snapshot)
            self.assertEqual(monitor.model_row(data["models"][0], data["usage"])[1:],
                             ("Pocket TTS 18M REFL · GPU (CUDA)", "Warm", "200 MiB", "12.5%", "38.2%", "480 MiB"))
            self.assertEqual(monitor.model_row(data["models"][1], {})[3:], ("300 MiB", "Shared", "0.0%", "0 MiB"))

        instances = [("pid_123_luid_1_eng_0", 30), ("pid_123_luid_1_eng_1", 41), ("pid_1234_luid_1_eng_0", 9)]
        self.assertEqual(group_by_pid(instances, max), {123: 41, 1234: 9})
