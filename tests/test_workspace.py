from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from time import monotonic
import unittest

from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication

from voice_harness.contracts import VoiceError
from voice_harness.monitor_ipc import MonitorServer
from voice_harness.workspace_app import WorkspaceServer


class FixtureMonitor:
    def __init__(self):
        self.snapshot = {"at": 1, "nodes": [], "routing": {"routes": {}}, "phone": {"saved": "phone"},
                         "activity": [], "diagnostics": {}}
        self.active = True
        self.commands = []

    def refresh(self):
        pass

    def dispatch(self, command, argument):
        self.commands.append((command, argument))
        if command == "save_phone":
            raise VoiceError("Fixture phone output refused.")
        if command == "save_routing":
            self.snapshot["routing"]["routes"] = argument
        return self.snapshot

    def close(self):
        self.active = False


class WorkspaceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.monitor = FixtureMonitor()
        self.host = MonitorServer(self.root, self.monitor)
        self.addCleanup(self.host.close)
        self.server = self.launch()

    def launch(self):
        server = self.enterContext(WorkspaceServer(self.root))
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": .025}, daemon=True)
        thread.start()
        self.addCleanup(server.shutdown)
        return server

    def request(self, method, path, data=None, *, auth=True, headers=None, raw=False):
        headers = dict(headers or {})
        if auth:
            headers["Authorization"] = "Bearer " + self.server.token
        if data is not None:
            headers["Content-Type"] = "application/json"
        body = json.dumps(data).encode() if data is not None else None
        port = self.server.server_port

        def exchange():
            peer = HTTPConnection("127.0.0.1", port, timeout=4)
            try:
                peer.request(method, path, body=body, headers=headers)
                reply = peer.getresponse()
                content = reply.read()
                return reply.status, content if raw else json.loads(content)
            finally:
                peer.close()

        with ThreadPoolExecutor(1) as executor:
            future = executor.submit(exchange)
            deadline = monotonic() + 5
            while not future.done() and monotonic() < deadline:
                QTest.qWait(10)
            return future.result(timeout=.1)

    def test_workspace_relays_the_existing_monitor_contract_and_commands(self):
        status, page = self.request("GET", "/", auth=False, raw=True)
        self.assertEqual(status, 200)
        self.assertIn(b"/vendor/trellis.css", page)
        self.assertEqual(self.request("GET", "/vendor/trellis.js", auth=False, raw=True)[0], 200)
        status, reply = self.request("GET", "/api/state")
        self.assertEqual((status, reply["snapshot"]["at"]), (200, 1))
        status, reply = self.request("PUT", "/api/routing", {"stt": "auto"})
        self.assertEqual((status, reply["snapshot"]["routing"]["routes"]), (200, {"stt": "auto"}))
        self.assertEqual(self.request("PUT", "/api/phone-output", "fixture"), (409, {
            "error": "Fixture phone output refused.",
        }))
        self.assertEqual(self.monitor.commands, [
            ("snapshot", None), ("save_routing", {"stt": "auto"}), ("save_phone", "fixture"),
        ])

    def test_saved_layout_reopens_with_a_fresh_client_without_stopping_the_host(self):
        layout = {"schema": 1, "version": 1, "root": None, "views": {}, "floating": [], "hidden": []}
        self.assertEqual(self.request("PUT", "/api/layout", layout)[0], 200)
        self.server.shutdown()
        self.assertTrue(self.monitor.active)
        self.server = self.launch()
        self.assertEqual(self.request("GET", "/api/layout"), (200, {"layout": layout}))
        self.assertEqual(self.request("GET", "/api/state")[0], 200)
        self.assertEqual(self.monitor.commands, [("snapshot", None)])

    def test_only_the_local_browser_session_can_read_or_mutate_monitor_state(self):
        self.assertEqual(self.request("GET", "/api/state", auth=False)[0], 403)
        self.assertEqual(self.request("PUT", "/api/routing", {}, headers={"Origin": "https://example.test"})[0], 403)
        self.assertEqual(self.request("GET", "/api/state", headers={"Host": "example.test"})[0], 403)
        self.assertEqual(self.request("PUT", "/api/stop", {})[0], 404)
        self.assertEqual(self.request("PUT", "/api/layout", {})[0], 400)
        self.assertEqual(self.monitor.commands, [])
