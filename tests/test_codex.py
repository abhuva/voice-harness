from concurrent.futures import ThreadPoolExecutor
import http.client
import json
import os
from pathlib import Path
from socket import socket
import sys
from tempfile import TemporaryDirectory
from threading import Event, Thread
from time import monotonic
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

from PyQt6 import sip
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication

from voice_harness.codex_bridge import CodexBridge
from voice_harness.codex_rpc import codex_executable
from voice_harness.codex_service import CodexServer
from voice_harness.codex_startup import CodexStartup
from voice_harness.contracts import VoiceError
from voice_harness.workspace_app import WorkspaceServer

try:
    from voice_harness.workspace_window import WorkspaceWindow
except ImportError:
    WorkspaceWindow = None


FIXTURE = Path(__file__).with_name("fixtures") / "codex_app_server.py"


class CodexExecutableTests(unittest.TestCase):
    @unittest.skipUnless(sys.platform == "win32", "Windows npm layout")
    def test_discovers_scoop_npx_codex_without_the_shell_shim_on_path(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        scoop = root / "Scoop"
        appdata = root / "Roaming"
        environment = {"SCOOP": str(scoop), "APPDATA": str(appdata),
                       "LOCALAPPDATA": str(root / "Local"), "NPM_CONFIG_CACHE": ""}
        modules = scoop / "persist/nodejs/cache/_npx/fixture/node_modules"
        metadata = modules / "@openai/codex/package.json"
        metadata.parent.mkdir(parents=True)
        metadata.write_text("{}", encoding="ascii")
        relative_exe = Path("@openai/codex-win32-x64/vendor/x86_64-pc-windows-msvc/bin/codex.exe")
        cached = modules / relative_exe
        cached.parent.mkdir(parents=True)
        cached.touch()

        with (patch.dict(os.environ, environment), patch("voice_harness.codex_rpc.shutil.which", return_value=None),
              patch("voice_harness.codex_rpc.platform.machine", return_value="AMD64")):
            self.assertEqual(codex_executable(), cached.resolve())
            installed = appdata / "npm/node_modules" / relative_exe
            installed.parent.mkdir(parents=True)
            installed.touch()
            self.assertEqual(codex_executable(), installed.resolve())
            self.assertEqual(codex_executable(cached), cached.resolve())


class CodexTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(TemporaryDirectory())
        self.root = Path(directory)
        self.project = self.root / "project"
        self.project.mkdir()
        self.var = self.root / "var"
        self.var.mkdir()
        (self.var / "codex-service.json").write_text(json.dumps({"roots": {"Project": str(self.project)}}))
        self.service = self.start_service()
        self.monitor = WorkspaceServer(self.root)
        self.run_server(self.monitor)
        self.enterContext(patch("voice_harness.codex_bridge.PORT", self.service.server_port))

    def run_server(self, server):
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        thread.start()

        def finish():
            server.shutdown()
            server.server_close()
            thread.join(2)

        self.addCleanup(finish)
        return server

    def start_service(self):
        server = self.run_server(CodexServer(("127.0.0.1", 0), self.root,
                                             [sys.executable, str(FIXTURE.resolve())], ("127.0.0.1", 0)))
        self.run_server(server.remote)
        return server

    def request(self, method, path, data=None, key=None, server=None):
        server = server or self.monitor
        with self.response(method, path, data, key, server) as reply:
            return reply.status, json.load(reply)

    def response(self, method, path, data=None, key=None, server=None):
        server = server or self.monitor
        connection = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=4)
        self.addCleanup(connection.close)
        headers = {"Authorization": f"Bearer {self.monitor.token if key is None else key}",
                   "Content-Type": "application/json"}
        connection.request(method, path, json.dumps(data) if data is not None else None, headers)
        return connection.getresponse()

    def create(self, base, *, root=None, key=None, server=None, access="restricted"):
        ident = uuid4().hex
        code, result = self.request("PUT", base, {"id": ident, "root": root or str(self.project),
                                    "model": "fixture", "effort": "low", "access": access}, key, server)
        self.assertEqual(code, 200, result)
        return f"{base}/{ident}", ident

    def until(self, response, condition):
        deadline = monotonic() + 4
        while monotonic() < deadline:
            frame = response.readline()
            self.assertTrue(frame, "Codex stream ended")
            if frame.strip() and condition(snapshot := json.loads(frame)):
                return snapshot
        self.fail("Codex state did not arrive before the test deadline")

    def test_multiple_sessions_approvals_stop_and_reconnect(self):
        base = "/api/codex/local/sessions"
        a, _ = self.create(base)
        b, _ = self.create(base, access="full")
        self.assertEqual(self.request("GET", base, key="unauthorized")[0], 403)
        first = {"id": uuid4().hex, "text": "First fixture"}
        second = {"id": uuid4().hex, "text": "Second fixture"}
        self.assertEqual(self.request("PUT", a + "/send", first)[0], 202)
        self.assertEqual(self.request("PUT", b + "/send", second)[0], 202)
        with self.response("GET", a + "/events") as stream:
            live = self.until(stream, lambda state: state["approvals"])
            self.assertEqual(live["activeRequest"], first["id"])
            self.assertIn("Checking fixture", json.dumps(live))
            self.assertIn("live fixture output", json.dumps(live))
            self.assertNotIn("Must never be exposed", json.dumps(live))
            approval = live["approvals"][0]["id"]
        with self.response("GET", a + "/events") as reconnected, self.response("GET", b + "/events") as other:
            self.assertEqual(self.until(reconnected, lambda state: state["approvals"])["approvals"][0]["id"], approval)
            self.assertEqual(self.until(other, lambda state: state["approvals"])["activeRequest"], second["id"])
            decision = {"id": approval, "decision": "accept"}
            self.assertEqual(self.request("PUT", b + "/approve", decision)[0], 409)
            self.assertEqual(self.request("PUT", a + "/send", second)[0], 409)
            self.assertEqual(self.request("PUT", a + "/approve", decision)[0], 202)
            self.assertEqual(self.request("PUT", b + "/stop", {"id": first["id"]})[0], 409)
            self.assertEqual(self.request("PUT", b + "/stop", {"id": second["id"]})[0], 202)
            completed = self.until(reconnected, lambda state: not state["session"]["active"])
            interrupted = self.until(other, lambda state: not state["session"]["active"])
            self.assertIn("Fixture **reply**", json.dumps(completed))
            self.assertEqual(interrupted["turns"][-1]["status"], "interrupted")
        self.assertEqual(self.request("PUT", a + "/send", first)[0], 202)
        with self.response("GET", a + "/events") as stream:
            self.assertFalse(self.until(stream, lambda _: True)["session"]["active"])

        empty, empty_id = self.create(base)
        self.service.sessions.get("local", empty_id).connect()
        self.service.remote.shutdown()
        self.service.shutdown()
        self.service.server_close()
        restarted = self.start_service()
        with patch("voice_harness.codex_bridge.PORT", restarted.server_port):
            with self.response("GET", a + "/events") as stream:
                recovered = self.until(stream, lambda state: state["turns"])
                self.assertIn("Fixture **reply**", json.dumps(recovered))
            self.assertEqual(self.request("PUT", a + "/send", first)[0], 202)
            with self.response("GET", empty + "/events") as stream:
                self.assertEqual(self.until(stream, lambda state: not state["loading"])["turns"], [])
                self.assertEqual(self.request("PUT", empty + "/send", second)[0], 202)
                self.assertTrue(self.until(stream, lambda state: state["approvals"])["session"]["active"])

    def test_remote_scope_authorizes_named_roots_and_isolates_sessions(self):
        service, key = self.service.remote, self.service.remote.key
        self.assertEqual(self.request("GET", "/v1/catalog", key="wrong", server=service)[0], 403)
        code, catalog = self.request("GET", "/v1/catalog", key=key, server=service)
        self.assertEqual((code, catalog["roots"], catalog["fullAccess"]), (200, ["Project"], False))
        remote, ident = self.create("/v1/sessions", root="Project", key=key, server=service)
        self.assertEqual(self.request("GET", "/v1/sessions", key=self.service.key, server=self.service),
                         (200, {"sessions": []}))
        self.assertEqual(self.request("GET", remote + "/events", key=self.service.key, server=self.service)[0], 409)
        self.assertEqual(self.request("GET", "/v1/sessions", key=self.service.key, server=service)[0], 403)
        self.assertEqual(self.request("GET", "/v1/sessions", key=key, server=self.service)[0], 403)
        create = {"id": uuid4().hex, "root": "Project", "model": "fixture", "effort": "low", "access": "full"}
        self.assertEqual(self.request("PUT", "/v1/sessions", create, key=key, server=service)[0], 409)
        create.update(root=str(self.project), access="restricted")
        self.assertEqual(self.request("PUT", "/v1/sessions", create, key=key, server=service)[0], 409)
        (self.var / "codex-peers.json").write_text(json.dumps({
            "office": {"name": "Office PC", "url": "https://office.example.ts.net:8443", "key": key}
        }))
        self.assertEqual(CodexBridge(self.var).peers()["office"][:3], ("Office PC", "office.example.ts.net", 8443))
        self.assertEqual(self.request("GET", "/api/codex/hosts")[1]["hosts"][-1],
                         {"id": "office", "name": "Office PC"})
        with patch("voice_harness.codex_bridge.HTTPSConnection",
                   side_effect=lambda _host, _port, timeout: http.client.HTTPConnection(
                       "127.0.0.1", service.server_port, timeout=timeout)):
            self.assertEqual(self.request("GET", "/api/codex/office/sessions")[1]["sessions"][0]["id"], ident)
        self.assertNotIn(key, json.dumps(self.request("GET", "/api/codex/hosts")[1]))

    def test_monitor_reuses_a_ready_service_and_keeps_start_local(self):
        with patch.object(self.monitor.codex.startup, "launch") as launch:
            self.assertEqual(self.request("PUT", "/api/codex/local/start", {}, key="unauthorized")[0], 403)
            self.assertEqual(self.request("GET", "/api/codex/local/start")[0], 404)
            self.assertEqual(self.request("PUT", "/api/codex/office/start", {})[0], 404)
            self.assertEqual(self.request("PUT", "/api/codex/local/start", {}), (200, {"state": "running"}))
            launch.assert_not_called()
        with socket() as reserved:
            reserved.bind(("127.0.0.1", 0))
            with patch("voice_harness.codex_bridge.PORT", reserved.getsockname()[1]):
                self.assertEqual(self.monitor.codex.local_state(), "absent")

    def test_simultaneous_cold_start_requests_share_one_detached_launch(self):
        started, ready = Event(), Event()
        self.addCleanup(ready.set)
        startup = CodexStartup(self.root, lambda: "ready" if ready.is_set() else "absent")
        job, process = Mock(), Mock()
        process.poll.return_value = None

        def launch():
            started.set()
            self.assertTrue(ready.wait(2))
            return job, process

        with patch.object(startup, "launch", side_effect=launch) as launcher, ThreadPoolExecutor(2) as pool:
            first = pool.submit(startup.ensure)
            self.assertTrue(started.wait(2))
            second = pool.submit(startup.ensure)
            ready.set()
            self.assertEqual(first.result(timeout=3), {"state": "running"})
            self.assertEqual(second.result(timeout=3), {"state": "running"})
        launcher.assert_called_once()
        job.terminate.assert_not_called()
        job.close.assert_called_once()
        process.close.assert_called_once()

    def test_startup_timeout_reaps_only_its_owned_startup(self):
        startup = CodexStartup(self.root, Mock(side_effect=["absent", "occupied"]))
        job, process = Mock(), Mock()
        with (patch.object(startup, "launch", return_value=(job, process)),
              patch("voice_harness.codex_startup.monotonic", side_effect=[0, 0, 13]),
              patch("voice_harness.codex_startup.sleep")):
            with self.assertRaisesRegex(VoiceError, "did not become ready"):
                startup.ensure()
        job.terminate.assert_called_once()
        job.close.assert_called_once()
        process.close.assert_called_once()

        startup = CodexStartup(self.root, lambda: "occupied")
        with (patch.object(startup, "launch") as launch,
              patch("voice_harness.codex_startup.STARTUP_TIMEOUT", 0)):
            with self.assertRaisesRegex(VoiceError, "did not become ready"):
                startup.ensure()
            launch.assert_not_called()

    @unittest.skipIf(WorkspaceWindow is None, "Install the Monitor runtime to check the embedded window")
    def test_codex_panel_streams_activity_and_accepts_an_approval(self):
        self.app = QApplication.instance() or QApplication(["voice-harness-codex-tests"])
        if not self.app.arguments():
            self.skipTest("Run this module separately to initialize WebEngine with a program name")
        window = WorkspaceWindow(self.monitor.origin, self.monitor.token, self.app)
        self.addCleanup(sip.delete, window)
        window.show()
        window.load_workspace()
        page = window.web_view.page()
        startup = self.monitor.codex.startup
        ensure_start = self.enterContext(patch.object(startup, "ensure", wraps=startup.ensure))

        def javascript(source):
            results = []
            page.runJavaScript(source, results.append)
            deadline = monotonic() + 2
            while not results and monotonic() < deadline:
                QTest.qWait(10)
            return results[0] if results else None

        def wait_for(source, seconds=6):
            deadline = monotonic() + seconds
            while not javascript(source):
                if monotonic() >= deadline:
                    contents = javascript("document.querySelector('.codex-panel')?.innerText")
                    self.fail(f"{source}\n{contents}")
                QTest.qWait(20)

        wait_for("!!document.querySelector('#codex-launchers button')", 10)
        javascript("document.querySelector('#workspace-sidebar-toggle').click();"
                   "document.querySelector('#codex-launchers button').click()")
        wait_for("!!document.querySelector('.codex-setup button.primary:enabled')")
        ensure_start.assert_called_once_with()
        javascript(f"document.querySelector('.codex-setup input[type=text]').value = {json.dumps(str(self.project))};"
                   "document.querySelector('.codex-setup button.primary').click()")
        wait_for("!!document.querySelector('.codex-chat:not([hidden]) button.primary:enabled')")
        javascript("document.querySelector('.codex-chat textarea').value = 'Fixture prompt';"
                   "document.querySelector('.codex-chat button.primary').click()")
        wait_for("document.querySelector('.codex-approval')?.textContent.includes('fixture command')")
        self.assertTrue(javascript("document.querySelector('.codex-transcript').textContent.includes('Checking fixture')"))
        javascript("document.querySelector('.codex-approval button').click()")
        wait_for("document.querySelector('.codex-assistant .message-markdown strong')?.textContent === 'reply'")
        self.assertFalse(javascript("!!document.querySelector('.codex-approval')"))
