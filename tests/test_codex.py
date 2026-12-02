from concurrent.futures import Future, ThreadPoolExecutor
import http.client
import json
import os
from pathlib import Path
from socket import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Barrier, Event, Thread
from time import monotonic
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

from PyQt6 import sip
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication

from voice_harness.codex_activity import turn_snapshot, turn_view, update_delta, update_item
from voice_harness.codex_bridge import CodexBridge
from voice_harness.codex_rpc import CodexRpc, codex_executable
from voice_harness.codex_service import CodexServer, key_file
from voice_harness.codex_startup import CodexStartup
from voice_harness.contracts import VoiceError
from voice_harness.workspace_app import WorkspaceServer

try:
    from voice_harness.workspace_window import WorkspaceWindow
except ImportError:
    WorkspaceWindow = None


FIXTURE = Path(__file__).with_name("fixtures") / "codex_app_server.py"


class CodexProtocolTests(unittest.TestCase):
    def test_summary_deltas_keep_index_order_until_the_completed_item(self):
        turn = turn_view({"id": "turn", "status": "inProgress"})
        for index, delta in [(1, "Second"), (0, "Fir"), (0, "st"), (1, " section")]:
            update_delta(turn, "item/reasoning/summaryTextDelta",
                         {"itemId": "reasoning", "summaryIndex": index, "delta": delta})
        frame = turn_snapshot(turn)
        self.assertEqual(frame["items"][0]["text"], "First\nSecond section")
        self.assertNotIn("summaries", frame)
        update_item(turn, {"id": "reasoning", "type": "reasoning", "summary": ["Final", "summary"]}, "completed")
        self.assertEqual(turn_snapshot(turn)["items"][0]["text"], "Final\nsummary")
        self.assertEqual(turn["summaries"], {})

    def test_request_deadline_terminates_a_child_that_never_reads_stdin(self):
        rpc = CodexRpc([sys.executable, "-c", "import time; time.sleep(15)"], Path.cwd(), Mock(), Mock())
        self.addCleanup(rpc.close)
        start = monotonic()
        with patch("voice_harness.codex_rpc.RPC_SECONDS", 0.3):
            with self.assertRaisesRegex(VoiceError, "did not acknowledge"):
                rpc.call("fixture", {"input": "x" * (1024 * 1024)})
        self.assertLess(monotonic() - start, 2)
        self.assertIsNotNone(rpc.process.wait(timeout=2))

    def test_close_releases_a_blocked_pipe_writer(self):
        writing = Event()
        popen = subprocess.Popen

        def watch_pipe(*args, **kwargs):
            process = popen(*args, **kwargs)
            stdin = process.stdin
            write = stdin.write

            def watched_write(frame):
                writing.set()
                return write(frame)

            stdin.write = watched_write
            return process

        with patch("voice_harness.codex_rpc.subprocess.Popen", side_effect=watch_pipe):
            rpc = CodexRpc([sys.executable, "-c", "import time; time.sleep(15)"], Path.cwd(), Mock(), Mock())
        self.addCleanup(rpc.close)
        with ThreadPoolExecutor(1) as pool:
            request = pool.submit(rpc.call, "fixture", {"input": "x" * (1024 * 1024)})
            try:
                self.assertTrue(writing.wait(2))
            finally:
                rpc.close()
            with self.assertRaisesRegex(VoiceError, "disconnected"):
                request.result(timeout=2)
        self.assertFalse(rpc.writer.is_alive())
        self.assertIsNotNone(rpc.process.poll())

    def test_key_publishers_reuse_the_first_complete_key(self):
        path = Path(self.enterContext(TemporaryDirectory())) / "service.key"
        contenders = Barrier(2, timeout=3)

        def generate(_):
            value = "a" if contenders.wait() == 0 else "b"
            return value * 43

        with patch("voice_harness.codex_service.token_urlsafe", side_effect=generate), ThreadPoolExecutor(2) as pool:
            first = pool.submit(key_file, path)
            second = pool.submit(key_file, path)
            self.assertEqual(first.result(timeout=4), second.result(timeout=4))
        self.assertEqual(path.read_text().strip(), first.result())
        self.assertEqual(list(path.parent.iterdir()), [path])

    @unittest.skipUnless(os.name == "posix", "POSIX file modes")
    def test_posix_keys_ignore_umask_and_refuse_exposed_keys(self):
        path = Path(self.enterContext(TemporaryDirectory())) / "service.key"
        previous = os.umask(0o777)
        try:
            value = key_file(path)
        finally:
            os.umask(previous)
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        path.chmod(0o644)
        with self.assertRaisesRegex(VoiceError, "rotate the key"):
            key_file(path)
        self.assertEqual(path.stat().st_mode & 0o777, 0o644)
        self.assertEqual(path.read_text().strip(), value)

    def test_bind_failure_preserves_the_socket_error(self):
        with socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            with self.assertRaises(OSError):
                CodexServer(listener.getsockname(), Path.cwd(), [])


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

    def test_catalog_route_has_its_own_timeout(self):
        with patch("voice_harness.codex_bridge.HTTPConnection", wraps=http.client.HTTPConnection) as connection:
            self.assertEqual(self.request("GET", "/api/codex/local/catalog")[0], 200)
            self.assertEqual(self.request("GET", "/api/codex/local/sessions")[0], 200)
        catalog, sessions = [call.kwargs["timeout"] for call in connection.call_args_list]
        self.assertGreaterEqual(catalog, 48)
        self.assertEqual(sessions, 16)

    def test_invalid_unicode_leaves_the_receipt_available_for_valid_input(self):
        path, ident = self.create("/api/codex/local/sessions")
        submit = uuid4().hex
        self.assertEqual(self.request("PUT", path + "/send", {"id": submit, "text": "\ud800"}),
                         (409, {"error": "The prompt contains invalid Unicode text."}))
        session = self.service.sessions.get("local", ident)
        self.assertNotIn(submit, session.record["receipts"])
        self.assertEqual(self.request("PUT", path + "/send", {"id": submit, "text": "Grüße 🐈"})[0], 202)
        with self.response("GET", path + "/events") as stream:
            live = self.until(stream, lambda state: state["approvals"])
            self.assertEqual(live["turns"][-1]["items"][0]["text"], "Grüße 🐈")

    def test_stale_disconnect_and_approval_during_transport_teardown(self):
        _, ident = self.create("/api/codex/local/sessions")
        session = self.service.sessions.get("local", ident)
        stale, rpc = Mock(), Mock()
        session.rpc = stale
        with patch("voice_harness.codex_sessions.background"):
            session.send({"id": uuid4().hex, "text": "fixture"})
        receipt = session.active
        session.disconnected(stale)
        self.assertIs(session.active, receipt)
        session.rpc = rpc
        closing, release = Event(), Event()

        def fail_start(*_):
            with session.changed:
                session.approvals["fixture"] = {"decisions": ["accept"]}
            raise VoiceError("fixture failure")

        def close():
            closing.set()
            self.assertTrue(release.wait(2))

        rpc.call.side_effect, rpc.close.side_effect = fail_start, close
        with patch.object(session, "connect", return_value=rpc), ThreadPoolExecutor(1) as pool:
            work = pool.submit(session._send, receipt, "fixture")
            try:
                self.assertTrue(closing.wait(2))
                with self.assertRaisesRegex(VoiceError, "approval is no longer available"):
                    session.approve({"id": "fixture", "decision": "accept"})
                with self.assertRaisesRegex(VoiceError, "active turn"):
                    session.send({"id": uuid4().hex, "text": "too early"})
            finally:
                release.set()
            work.result(timeout=3)
        rpc.close.side_effect = None
        self.assertIsNone(session.active)

    def test_simultaneous_cold_start_requests_share_one_detached_launch(self):
        started, joined, ready = Event(), Event(), Event()
        startup = CodexStartup(self.root, lambda: "ready" if ready.is_set() else "absent")
        job, process = Mock(), Mock()
        process.poll.return_value = None

        def launch():
            started.set()
            self.assertTrue(ready.wait(2))
            return job, process

        class ObservedFuture(Future):
            def result(self, *args, **kwargs):
                joined.set()
                return super().result(*args, **kwargs)

        with (patch.object(startup, "launch", side_effect=launch) as launcher,
              patch("voice_harness.codex_startup.Future", ObservedFuture), ThreadPoolExecutor(2) as pool):
            first = pool.submit(startup.ensure)
            try:
                self.assertTrue(started.wait(2))
                second = pool.submit(startup.ensure)
                self.assertTrue(joined.wait(2))
            finally:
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
    def test_codex_panel_switches_activity_detail_and_accepts_an_approval(self):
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
        badge = "document.querySelector('[data-type=codex] [data-trellis-part=tab-badge]')"
        self.assertTrue(javascript(f"{badge}.hidden"))
        javascript(f"document.querySelector('.codex-setup input[type=text]').value = {json.dumps(str(self.project))};"
                   "document.querySelector('.codex-setup button.primary').click()")
        wait_for("!!document.querySelector('.codex-chat:not([hidden]) button.primary:enabled')")
        self.assertEqual(javascript(f"{badge}.title"), "Ready")
        self.assertEqual(javascript(f"{badge}.dataset.tone"), "good")
        ready_color = javascript(f"getComputedStyle({badge}).backgroundColor")
        javascript("document.querySelector('.codex-chat textarea').value = 'Fixture prompt';"
                   "document.querySelector('.codex-chat button.primary').click()")
        wait_for("document.querySelector('.codex-approval')?.textContent.includes('fixture command')")
        self.assertEqual(javascript(f"{badge}.title"), "Working")
        self.assertEqual(javascript(f"{badge}.dataset.tone"), "warn")
        self.assertNotEqual(javascript(f"getComputedStyle({badge}).backgroundColor"), ready_color)
        detail = "document.querySelector('.codex-activity-detail')"
        summaries = "[...document.querySelectorAll('.codex-activity summary')]"
        visible_activity = "[...document.querySelectorAll('.codex-activity')].some(row => row.getClientRects().length)"
        self.assertEqual(javascript(f"{detail}.textContent"), "Detail · Full")
        labels = javascript(f"{summaries}.map(row => row.innerText)")
        self.assertTrue(labels[0].startswith("Reasoning summary"))
        self.assertTrue(labels[1].startswith("fixture command"))

        javascript(f"{detail}.click()")
        self.assertEqual(javascript(f"{detail}.textContent"), "Detail · Simplified")
        self.assertEqual(javascript(f"{summaries}.map(row => row.innerText)"), ["Thinking", "Tool call"])
        javascript(f"{summaries}.forEach(row => row.click())")
        self.assertEqual(javascript(f"{summaries}.map(row => row.innerText)"), labels)
        self.assertEqual(javascript(
            "[...document.querySelectorAll('.codex-activity[open] pre')].map(row => row.innerText)"),
            ["Checking fixture", "live fixture output"])

        javascript(f"{detail}.click()")
        self.assertEqual(javascript(f"{detail}.textContent"), "Detail · None")
        self.assertFalse(javascript(visible_activity))
        self.assertEqual(javascript("document.querySelector('.codex-user .message-markdown').innerText"),
                         "Fixture prompt")
        self.assertTrue(javascript("!!document.querySelector('.codex-approval button:enabled')"))
        javascript("document.querySelector('.codex-approval button').click()")
        wait_for("document.querySelector('.codex-assistant .message-markdown strong')?.textContent === 'reply'")
        wait_for(f"{badge}.title === 'Ready'")
        self.assertFalse(javascript("!!document.querySelector('.codex-approval')"))
        self.assertFalse(javascript(visible_activity))
        javascript(f"{detail}.click()")
        self.assertEqual(javascript(f"{detail}.textContent"), "Detail · Full")
        self.assertTrue(javascript(visible_activity))
        self.assertIn("Exit code 0", javascript("document.querySelector('.codex-activity:last-of-type pre').innerText"))

        javascript(f"{detail}.click();"
                   "document.querySelector('#workspace-name').click();"
                   "document.querySelector('#save-current-workspace').click()")
        wait_for("document.querySelector('#workspace-save-status')?.textContent === 'Workspace saved.'")
        _, saved = self.request("GET", "/api/workspaces")
        first = next(view for view in saved["layout"]["views"].values() if view["type"] == "codex")
        second_path, second_id = self.create("/api/codex/local/sessions")
        layout = {"schema": 1, "version": 1, "floating": [], "hidden": [],
                  "root": {"kind": "panel", "id": "codex-tabs", "views": ["first", "second"], "selected": "first"},
                  "views": {"first": first, "second": {"type": "codex", "params": {"host": "local", "session": second_id}}}}
        self.assertEqual(self.request("PUT", "/api/workspaces", {"revision": saved["revision"], "layout": layout})[0], 200)
        javascript("window.codexFixtureBeforeReload = true")
        window.web_view.reload()
        wait_for(f"!window.codexFixtureBeforeReload && {detail}?.textContent === 'Detail · Simplified'"
                 " && !!document.querySelector('.codex-assistant .message-markdown strong')", 10)
        self.assertEqual(javascript(f"{summaries}.map(row => row.innerText)"), ["Thinking", "Tool call"])
        first_badge = "document.querySelector('[role=tab][data-view=first] [data-trellis-part=tab-badge]')"
        second_badge = "document.querySelector('[role=tab][data-view=second] [data-trellis-part=tab-badge]')"
        wait_for(f"{first_badge}?.title === 'Ready' && {second_badge}?.title === 'Ready'")
        self.assertEqual(self.request("PUT", second_path + "/send", {"id": uuid4().hex, "text": "Other fixture prompt"})[0],
                         202)
        wait_for(f"{second_badge}.title === 'Working'")
        self.assertEqual(javascript(f"{first_badge}.title"), "Ready")
        self.assertTrue(javascript(f"{second_badge}.closest('[role=tab]').getAttribute('aria-label').endsWith('Working')"))
