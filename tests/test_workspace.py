from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from time import monotonic
import unittest
from unittest.mock import Mock, patch

from PyQt6 import sip
from PyQt6.QtCore import QUrl
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication

from voice_harness.contracts import VoiceError
from voice_harness.monitor_ipc import MonitorServer
from voice_harness.workspace_app import WorkspaceServer
from voice_harness.workspace_host import STARTUP_TIMEOUT, WorkspaceHost

try:
    from voice_harness.workspace_window import WorkspaceWindow
except ImportError:
    WorkspaceWindow = None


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
        if command == "host_status":
            return {"state": "running", "mode": "headless"}
        if command == "stop_host":
            return {"state": "stopping", "mode": "headless"}
        if command == "operator_state":
            return None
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
        cls.app = QApplication.instance() or QApplication(["voice-harness-workspace-tests"])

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

    def test_failed_start_waits_for_its_owned_process_tree_before_enabling_retry(self):
        host = WorkspaceHost(self.root, None, Mock(side_effect=ConnectionError))
        job = host.job = Mock()
        child = host.process = Mock()
        child.poll.return_value = None
        job.active.side_effect = (True, True, False)
        host.started = 100
        with patch("voice_harness.workspace_host.monotonic", return_value=100 + STARTUP_TIMEOUT):
            self.assertEqual(host.status()["state"], "stopping")
            job.terminate.assert_called_once()
            job.close.assert_not_called()
            self.assertEqual(host.status()["state"], "failed")
        job.close.assert_called_once()
        child.close.assert_called_once()
        self.assertIsNone(host.process)

    def test_workspace_relays_the_existing_monitor_contract_and_commands(self):
        status, page = self.request("GET", "/", auth=False, raw=True)
        self.assertEqual(status, 200)
        self.assertIn(b"/vendor/trellis.css", page)
        self.assertIn(b'popovertarget="workspace-menu"', page)
        self.assertIn(b'popovertarget="saved-workspaces"', page)
        self.assertIn(b'<dialog id="stop-harness"', page)
        self.assertEqual(self.request("GET", "/vendor/trellis.js", auth=False, raw=True)[0], 200)
        for module in ("workspace_controls.js", "workspace_layout.js", "workspace_groups.js", "workspace_switcher.js",
                       "session_audio.js", "session_profile.js", "session_markdown.js"):
            self.assertEqual(self.request("GET", f"/{module}", auth=False, raw=True)[0], 200)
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

    def test_workspace_relays_headless_lifecycle_and_grants_import_once(self):
        self.assertEqual(self.request("PUT", "/api/host", auth=False)[0], 403)
        self.assertEqual(self.request("GET", "/api/host"), (200, {"host": {"state": "running", "mode": "headless"}}))
        self.assertEqual(self.request("PUT", "/api/host", "start")[1]["host"]["state"], "running")
        self.assertEqual(self.request("PUT", "/api/host", "stop")[1]["host"]["state"], "stopping")
        url = "/api/voice/import_recordings"
        self.assertEqual(self.request("PUT", url, ["fixture.wav"])[0], 409)
        token = self.server.select_recordings(["fixture.wav"])
        self.assertEqual(self.request("PUT", url, auth=False)[0], 403)
        self.assertEqual(self.request("PUT", url, token)[0], 200)
        self.assertEqual(self.request("PUT", url, token)[0], 409)
        self.assertEqual(self.monitor.commands, [
            ("host_status", None), ("host_status", None), ("stop_host", None),
            ("import_recordings", ["fixture.wav"]),
        ])

    def test_selected_prompt_can_be_reloaded_by_the_authenticated_workspace(self):
        path = self.root / "fixture.md"
        path.write_text("First synthetic prompt", encoding="utf-8")
        self.assertEqual(self.request("GET", "/api/prompt-file")[0], 409)
        self.server.select_prompt_file(path)
        self.assertEqual(self.request("GET", "/api/prompt-file", auth=False)[0], 403)
        self.assertEqual(self.request("GET", "/api/prompt-file"), (200, {
            "name": "fixture.md", "text": "First synthetic prompt",
        }))
        path.write_text("Updated synthetic prompt", encoding="utf-8")
        self.assertEqual(self.request("GET", "/api/prompt-file")[1]["text"], "Updated synthetic prompt")

    def test_saved_layout_reopens_with_a_fresh_client_without_stopping_the_host(self):
        layout = {
            "schema": 1, "version": 1, "monitorTheme": "light",
            "root": {"kind": "panel", "id": "holder", "views": ["group-1"], "selected": "group-1"},
            "views": {"group-1": {"type": "window-group", "title": "Activity"}},
            "floating": [], "hidden": [],
            "monitorGroups": {
                "group-1": {
                    "schema": 1,
                    "root": {
                        "kind": "split", "id": "vertical", "axis": "y", "weights": [.6, .4],
                        "children": [
                            {"kind": "panel", "id": view, "views": [view], "selected": view}
                            for view in ("timeline", "log")
                        ],
                    },
                    "views": {"timeline": {"type": "timeline"}, "log": {"type": "log"}},
                    "floating": [], "hidden": [],
                },
            },
        }
        self.assertEqual(self.request("PUT", "/api/layout", layout)[0], 200)
        self.server.shutdown()
        self.assertTrue(self.monitor.active)
        self.server = self.launch()
        self.assertEqual(self.request("GET", "/api/layout"), (200, {"layout": layout}))
        self.assertEqual(self.request("GET", "/api/state")[0], 200)
        self.assertEqual(self.monitor.commands, [("snapshot", None)])

    def test_named_workspaces_preserve_snapshots_and_reopen_the_working_layout(self):
        layout = {"schema": 1, "version": 1, "monitorTheme": "light"}
        revised = {**layout, "monitorTheme": "dark"}
        legacy = self.server.layouts.path
        legacy.parent.mkdir()
        legacy.write_text(json.dumps(layout), encoding="utf-8")
        endpoint = "/api/workspaces"
        self.assertEqual(self.request("GET", endpoint), (200, {
            "active": "Default", "revision": 0, "layout": layout, "names": ["Default"],
        }))
        self.assertEqual(self.request("PUT", endpoint, {"revision": 0, "name": "  Calls  ", "layout": layout}),
                         (200, {"active": "Calls", "revision": 1, "layout": layout, "names": ["Default", "Calls"]}))
        self.assertEqual(self.request("PUT", "/api/layout", {"revision": 1, "layout": revised})[0], 200)
        self.server.shutdown()
        self.server = self.launch()
        self.assertEqual(self.request("GET", endpoint)[1], {
            "active": "Calls", "revision": 1, "layout": revised, "names": ["Default", "Calls"],
        })
        self.assertEqual(self.request("PUT", endpoint, {"revision": 1, "name": "calls", "layout": revised})[0], 409)
        self.assertEqual(self.request("PUT", endpoint, {"revision": 1, "name": "Monitor", "layout": revised})[0], 200)
        self.assertEqual(self.request("PUT", endpoint, {"revision": 2, "select": "Calls"}), (200, {
            "active": "Calls", "revision": 3, "layout": layout, "names": ["Default", "Calls", "Monitor"],
        }))
        self.assertEqual(self.request("PUT", "/api/layout", {"revision": 1, "layout": revised})[0], 409)
        self.assertEqual(self.request("GET", "/api/layout"), (200, {"layout": layout}))
        self.assertEqual(self.request("PUT", endpoint, {"revision": 3, "select": "Monitor"})[1]["layout"], revised)
        self.assertEqual(self.request("PUT", endpoint, {"revision": 4, "select": "Default"})[1]["layout"], layout)
        self.assertTrue(self.monitor.active)
        self.assertEqual(self.monitor.commands, [])

    @unittest.skipIf(WorkspaceWindow is None, "Install the Monitor runtime to check the embedded window")
    def test_trellis_runs_inside_the_native_monitor_window(self):
        if not self.app.arguments():
            self.skipTest("Run this module separately to initialize WebEngine with a program name")
        window = WorkspaceWindow(self.server.origin, self.server.token, self.app)
        self.addCleanup(sip.delete, window)
        window.show()
        window.load_workspace()
        page = window.web_view.page()

        def javascript(source):
            results = []
            page.runJavaScript(source, results.append)
            deadline = monotonic() + 2
            while not results and monotonic() < deadline:
                QTest.qWait(10)
            return results[0] if results else None

        with patch("PyQt6.QtGui.QDesktopServices.openUrl") as open_url:
            deadline = monotonic() + 10
            while monotonic() < deadline:
                if javascript("document.querySelector('#theme')?.disabled === false"):
                    break
                QTest.qWait(10)
            else:
                self.fail("Trellis did not initialize in the embedded Monitor window")
            open_url.assert_not_called()
        def wait_for(source):
            deadline = monotonic() + 5
            while not javascript(source):
                self.assertLess(monotonic(), deadline, source)
                QTest.qWait(20)

        def open_panel(name):
            return javascript(
                f"(() => {{ const name = {json.dumps(name)};"
                "document.querySelector('#workspace-menu-button').click();"
                "const button = Array.from(document.querySelectorAll('#workspace-menu .launcher'))"
                ".find(item => item.lastChild.textContent === name); button.click();"
                "return Array.from(document.querySelectorAll('[data-trellis-part=tab-title]'))"
                ".some(tab => tab.textContent === name); })()")

        node = {"name": "Fixture PC", "local": True, "state": "Online", "telemetry": "live",
                "sample": {"at": 1000, "cpu": {"name": "Fixture CPU", "used": 12}, "gpus": []}}
        span = {"id": "test-span", "machine": "Fixture PC", "node": "local", "module": "Fixture",
                "stage": "Waiting for fixture", "start": 995, "end": None}
        self.monitor.snapshot.update(at=1000, nodes=[node], activity=[span], presence=True)

        self.assertTrue(open_panel("Nodes"))
        wait_for("document.querySelector('.machine [aria-label=\"CPU utilization\"]')?.getAttribute('aria-valuenow') === '12'")
        javascript("window.fixtureCard = document.querySelector('.machine'); true")
        node["sample"]["cpu"]["used"] = 25
        wait_for("document.querySelector('.machine [aria-label=\"CPU utilization\"]')?.getAttribute('aria-valuenow') === '25'")
        self.assertTrue(javascript("window.fixtureCard === document.querySelector('.machine')"))

        self.assertTrue(open_panel("Timeline"))
        wait_for("!!document.querySelector('.timeline-bar')")
        javascript("window.fixtureBar = document.querySelector('.timeline-bar'); window.fixtureBar.focus(); true")
        self.monitor.snapshot["at"] = 1001
        wait_for("document.querySelector('.timeline-bar')?.title.includes('6.00 s')")
        self.assertTrue(javascript("window.fixtureBar === document.querySelector('.timeline-bar')"
                                   " && window.fixtureBar === document.activeElement"))

        javascript("document.querySelector('#workspace-menu-button').click();"
                   "document.querySelector('#overview').click();"
                   "document.querySelector('#workspace-overview button').click(); true")
        wait_for("!!document.querySelector('[data-view=log] .focus-view:not([hidden])')")
        javascript("window.fixtureFocus = document.querySelector('[data-view=log] .focus-view'); true")
        self.monitor.snapshot["activity"] = [{**span, "end": 1001, "outcome": "Completed"}]
        wait_for("document.querySelector('[data-view=log] .view-compact')?.textContent.includes('Completed')")
        self.assertTrue(javascript("window.fixtureFocus === document.querySelector('[data-view=log] .focus-view')"))

        wait_for("document.querySelector('#connection').dataset.state === 'online'")
        javascript("document.querySelector('#connection').click(); true")
        wait_for("document.querySelector('#stop-harness').open")
        javascript("document.querySelector('#stop-harness button[value=no]').click(); true")
        wait_for("!document.querySelector('#stop-harness').open")
        self.assertNotIn(("stop_host", None), self.monitor.commands)
        self.assertEqual(javascript("Array.from(document.querySelectorAll('#voice-launchers button'), "
                                    "button => button.lastChild.textContent)"), ["SST", "TTS", "Voice cloning"])
        expected = ["Nodes", "Timeline", "Log", "Diagnostics", "Routing", "Settings", "JevOS",
                    "Sessions", "dB Meters", "Profile", "Sound Control", "Local Model", "Cloud Model", "SST", "TTS", "Voice cloning",
                    "Hermes Chat", "Hermes Settings"]
        self.assertEqual(javascript("Array.from(document.querySelectorAll('#workspace-menu .launcher'), "
                                    "button => button.lastChild.textContent)"), expected)
        for name in expected:
            self.assertTrue(open_panel(name), name)
        markdown = json.dumps("# Heading\n\n**Bold and *italic***\n\n<img src=x>\n\n- One\n- Two")
        javascript(
            "import('/session_markdown.js').then(({renderMarkdown}) => {"
            "const bubble = document.createElement('div');"
            f"renderMarkdown(bubble, {markdown});"
            "window.fixtureMarkdown = bubble.querySelector('h1')?.textContent === 'Heading'"
            " && bubble.querySelector('strong em')?.textContent === 'italic'"
            " && bubble.querySelectorAll('li').length === 2"
            " && bubble.textContent.includes('<img src=x>') && !bubble.querySelector('img');"
            "}); true")
        wait_for("window.fixtureMarkdown === true")
        self.assertEqual(page.url(), QUrl(self.server.origin + "/"))
        self.assertTrue(window.profile.isOffTheRecord())
        self.assertFalse(page.acceptNavigationRequest(QUrl("https://example.test/"), None, True))
        window.close()
        self.assertTrue(self.monitor.active)

    def test_only_the_local_browser_session_can_read_or_mutate_monitor_state(self):
        self.assertEqual(self.request("GET", "/api/state", auth=False)[0], 403)
        self.assertEqual(self.request("PUT", "/api/routing", {}, headers={"Origin": "https://example.test"})[0], 403)
        self.assertEqual(self.request("GET", "/api/state", headers={"Host": "example.test"})[0], 403)
        self.assertEqual(self.request("PUT", "/api/stop", {})[0], 404)
        self.assertEqual(self.request("PUT", "/api/layout", {})[0], 400)
        self.assertEqual(self.request("GET", "/api/workspaces", auth=False)[0], 403)
        self.assertEqual(self.request("PUT", "/api/workspaces", {}, auth=False)[0], 403)
        self.assertEqual(self.monitor.commands, [])
