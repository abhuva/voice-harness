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
from PyQt6.QtCore import QPoint, Qt, QUrl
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


def run_javascript(page, source):
    results = []
    page.runJavaScript(source, results.append)
    deadline = monotonic() + 2
    while not results and monotonic() < deadline:
        QTest.qWait(10)
    return results[0] if results else None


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

    def test_file_explorer_lists_one_folder_under_the_selected_root(self):
        project = self.root / "project"
        project.mkdir()
        (project / "nested").mkdir()
        (project / "alpha.txt").touch()
        (project / "Zebra.txt").touch()
        (project / "nested" / "hidden-at-this-level.txt").touch()
        self.assertEqual(self.request("GET", "/api/explorer", auth=False)[0], 403)
        code, root = self.request("GET", "/api/explorer")
        self.assertEqual(code, 200)
        self.assertIn("project", root["folders"])
        entry = {"root": root["root"], "path": ["project"]}
        self.assertEqual(self.request("PUT", "/api/explorer", entry, auth=False)[0], 403)
        self.assertEqual(self.request("PUT", "/api/explorer", entry),
                         (200, {"folders": ["nested"], "files": ["alpha.txt", "Zebra.txt"]}))
        for path in ([".."], [str(project)], ["project/nested"], ["project", "missing"]):
            self.assertEqual(self.request("PUT", "/api/explorer", {**entry, "path": path})[0], 409)
        self.server.explorer.select_root(project)
        self.assertEqual(self.request("PUT", "/api/explorer", entry)[0], 409)

    @unittest.skipIf(WorkspaceWindow is None, "Install the Monitor runtime to check the embedded window")
    def test_native_file_explorer_navigates_stacked_panes_and_opens_local_files(self):
        if not self.app.arguments():
            self.skipTest("Run this module separately to initialize WebEngine with a program name")
        project = self.root / "Project"
        project.mkdir()
        (project / "Nested").mkdir()
        (project / "draft + 50%.txt").touch()
        chosen = Path(self.enterContext(TemporaryDirectory()))
        (chosen / "chosen.txt").touch()
        layout = {"schema": 1, "version": 1, "floating": [], "hidden": [],
                  "root": {"kind": "panel", "id": "browser", "views": ["explorer"], "selected": "explorer"},
                  "views": {"explorer": {"type": "fileExplorer"}}}
        self.assertEqual(self.request("PUT", "/api/workspaces", {"revision": 0, "layout": layout})[0], 200)
        window = WorkspaceWindow(self.server.origin, self.server.token, self.app, explorer=self.server.explorer)
        self.addCleanup(sip.delete, window)
        window.show()
        window.load_workspace()

        def javascript(source):
            return run_javascript(window.web_view.page(), source)

        def wait_for(source):
            deadline = monotonic() + 8
            while not javascript(source):
                self.assertLess(monotonic(), deadline, source)
                QTest.qWait(20)

        wait_for("[...document.querySelectorAll('.explorer-tree button')].some(button => button.textContent === 'Project')")
        self.assertTrue(javascript("""(() => {
            const [folders, files] = document.querySelectorAll('.explorer-pane');
            return folders.getBoundingClientRect().bottom < files.getBoundingClientRect().top;
        })()"""))
        javascript("[...document.querySelectorAll('.explorer-tree .explorer-name')]"
                   ".find(button => button.textContent === 'Project').click()")
        wait_for("document.querySelector('.explorer-files button')?.textContent === 'draft + 50%.txt'")
        self.assertNotIn("draft + 50%.txt", javascript("document.querySelector('.explorer-tree').textContent"))
        javascript("""document.querySelector('[aria-label="Toggle folders in Project"]').click()""")
        wait_for("[...document.querySelectorAll('.explorer-tree button')].some(button => button.textContent === 'Nested')")
        browser = window.web_view.focusProxy()

        def point_for(selector):
            x, y = javascript(f"(() => {{ const rect = document.querySelector({json.dumps(selector)}).getBoundingClientRect();"
                              "return [rect.x + rect.width / 2, rect.y + rect.height / 2]; })()")
            return QPoint(round(x), round(y))

        javascript("document.querySelector('.explorer-divider').focus()")
        QTest.keyClick(browser, Qt.Key.Key_Down)
        wait_for("document.querySelector('.explorer-divider').getAttribute('aria-valuenow') === '55'")
        with patch("PyQt6.QtGui.QDesktopServices.openUrl", return_value=True) as open_url:
            point = point_for(".explorer-files button")
            self.assertTrue(javascript(f"document.elementFromPoint({point.x()}, {point.y()})?.matches('.explorer-files button')"))
            javascript("document.querySelector('.explorer-files button').focus()")
            QTest.keyClick(browser, Qt.Key.Key_Return)
            deadline = monotonic() + 3
            while not open_url.called and monotonic() < deadline:
                QTest.qWait(20)
            self.assertEqual(open_url.call_count, 1, javascript("document.querySelector('.explorer-toolbar p').textContent"))
            expected = QUrl.fromLocalFile(str((project / "draft + 50%.txt").resolve()))
            open_url.assert_called_with(expected)
            open_url.reset_mock()
            # Deliver the DOM double-click during a trusted click in offscreen Qt.
            javascript("""(() => {
                const file = document.querySelector('.explorer-files button');
                file.addEventListener('click', () => file.dispatchEvent(new MouseEvent('dblclick')), {once: true});
            })()""")
            QTest.mouseClick(browser, Qt.MouseButton.LeftButton, pos=point)
            deadline = monotonic() + 3
            while not open_url.called and monotonic() < deadline:
                QTest.qWait(20)
            open_url.assert_called_once_with(expected)
        with patch("PyQt6.QtWidgets.QFileDialog.getExistingDirectory", return_value=str(chosen)):
            QTest.mouseClick(browser, Qt.MouseButton.LeftButton, pos=point_for(".explorer-toolbar button"))
            wait_for("document.querySelector('.explorer-files button')?.textContent === 'chosen.txt'")

    @unittest.skipIf(WorkspaceWindow is None, "Install the Monitor runtime to check the embedded window")
    def test_native_explorer_wheel_zoom_skips_icon_only_content_layout(self):
        if not self.app.arguments():
            self.skipTest("Run this module separately to initialize WebEngine with a program name")
        (self.root / "Project").mkdir()
        layout = {
            "schema": 1, "version": 1, "floating": [], "hidden": [],
            "root": {"kind": "split", "id": "row", "axis": "x", "weights": [.09, .22, .69], "children": [
                {"kind": "panel", "id": view, "views": [view], "selected": view}
                for view in ("tiny", "wide", "monitor")
            ]},
            "views": {"tiny": {"type": "fileExplorer"}, "wide": {"type": "fileExplorer"},
                      "monitor": {"type": "timeline"}},
        }
        self.assertEqual(self.request("PUT", "/api/workspaces", {"revision": 0, "layout": layout})[0], 200)
        window = WorkspaceWindow(self.server.origin, self.server.token, self.app, explorer=self.server.explorer)
        self.addCleanup(sip.delete, window)
        window.show()
        window.load_workspace()

        def javascript(source):
            return run_javascript(window.web_view.page(), source)

        def wait_for(source):
            deadline = monotonic() + 8
            while not javascript(source):
                self.assertLess(monotonic(), deadline, source)
                QTest.qWait(20)

        wait_for("!!document.querySelector('[data-panel=tiny][data-frame-only]') && "
                 "!!document.querySelector('[data-view=wide] .explorer-tree button') && "
                 "!!document.querySelector('[data-view=tiny] .explorer-tree button')")
        javascript("""(() => {
            window.zoomFixtures = Object.fromEntries(['tiny', 'wide'].map(id => {
                const panel = document.querySelector(`[data-trellis-part=panel][data-panel=${id}]`);
                const surface = document.querySelector(`[data-trellis-part=surface][data-view=${id}]`);
                const content = surface.firstElementChild;
                let iconOnly = panel.hasAttribute('data-frame-only');
                const fixture = { panel, surface, content, folder: content.querySelector('.explorer-tree button'),
                                  switches: 0, hiddenWrites: 0, visibleWrites: 0, reflowedBeforeIcon: false };
                const observer = new MutationObserver(records => {
                    const next = panel.hasAttribute('data-frame-only');
                    if (next !== iconOnly) fixture.switches++;
                    const writes = records.filter(record => record.target === content).length;
                    if (next && iconOnly) fixture.hiddenWrites += writes;
                    if (!next && !iconOnly) fixture.visibleWrites += writes;
                    if (!next && fixture.exitWidth && content.style.width !== fixture.exitWidth)
                        fixture.reflowedBeforeIcon = true;
                    iconOnly = next;
                });
                observer.observe(panel, {attributes: true, attributeFilter: ['data-frame-only']});
                observer.observe(content, {attributes: true, attributeFilter: ['style']});
                return [id, fixture];
            }));
            window.zoomWheel = (id, delta) => {
                const { panel } = zoomFixtures[id];
                const part = panel.hasAttribute('data-frame-only') ? 'frame-icon' : 'tabbar';
                const target = panel.querySelector(`[data-trellis-part=${part}]`);
                const rect = target.getBoundingClientRect();
                target.dispatchEvent(new WheelEvent('wheel', {
                    bubbles: true, cancelable: true, ctrlKey: true, deltaY: delta, deltaMode: 1,
                    clientX: rect.left + rect.width / 2, clientY: rect.top + rect.height / 2,
                }));
            };
        })()""")
        for panel in ("tiny", "wide"):
            initial_width = javascript(f"zoomFixtures.{panel}.panel.getBoundingClientRect().width")
            javascript(f"zoomWheel('{panel}', -3)")
            wait_for(f"zoomFixtures.{panel}.panel.getBoundingClientRect().width > 1000")
            if panel == "tiny":
                javascript("zoomFixtures.tiny.exitWidth = zoomFixtures.tiny.content.style.width")
            javascript(f"zoomWheel('{panel}', 3)")
            wait_for(f"Math.abs(zoomFixtures.{panel}.panel.getBoundingClientRect().width - {initial_width}) < 1")
            self.assertEqual(javascript(f"zoomFixtures.{panel}.switches"), 2 if panel == "tiny" else 0)
            if panel == "tiny":
                self.assertFalse(javascript("zoomFixtures.tiny.reflowedBeforeIcon"))
                self.assertTrue(javascript("getComputedStyle(zoomFixtures.tiny.surface).display === 'none'"))
                javascript("zoomFixtures.tiny.exitWidth = null")
        self.assertEqual(javascript("zoomFixtures.tiny.hiddenWrites"), 0)
        self.assertGreater(javascript("zoomFixtures.wide.visibleWrites"), 0)
        self.assertTrue(javascript("""Object.entries(zoomFixtures).every(([id, fixture]) =>
            fixture.folder === document.querySelector(`[data-view=${id}] .explorer-tree button`))"""))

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
        self.assertIn(b"/workspace_palettes.css", page)
        self.assertIn(b'aria-controls="workspace-sidebar"', page)
        self.assertIn(b'<nav id="workspace-sidebar" aria-label="Workspace sidebar" hidden>', page)
        self.assertIn(b'popovertarget="saved-workspaces"', page)
        self.assertIn(b'<dialog id="stop-harness"', page)
        self.assertEqual(self.request("GET", "/vendor/trellis.js", auth=False, raw=True)[0], 200)
        for module in ("workspace_controls.js", "workspace_layout.js", "workspace_groups.js", "workspace_switcher.js",
                       "workspace_map.js", "workspace_themes.js", "workspace_ui.js",
                       "session_audio.js", "session_profile.js", "session_markdown.js", "codex_panel.js", "codex.css"):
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
            "schema": 1, "version": 1,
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
        self.assertEqual(self.request("PUT", "/api/workspaces", {"revision": 0, "layout": layout})[0], 200)
        self.server.shutdown()
        self.assertTrue(self.monitor.active)
        self.server = self.launch()
        self.assertEqual(self.request("GET", "/api/layout"), (200, {"layout": layout}))
        self.assertEqual(self.request("GET", "/api/state")[0], 200)
        self.assertEqual(self.monitor.commands, [("snapshot", None)])

    def test_named_workspaces_and_map_reopen_from_explicit_saves(self):
        layout = {"schema": 1, "version": 1,
                  "root": {"kind": "panel", "id": "p1", "views": ["nodes"]}}
        revised = {**layout, "navigation": {"frame": ["p1"]}}
        map_layout = {"schema": 1, "version": 1, "root": {"kind": "panel", "id": "map-tile"}}
        legacy = self.server.layouts.path
        legacy.parent.mkdir()
        legacy.write_text(json.dumps(layout), encoding="utf-8")
        endpoint = "/api/workspaces"
        preview = [[0, 0, 1, 1]]
        self.assertEqual(self.request("GET", endpoint), (200, {
            "active": "Default", "revision": 0, "layout": layout, "names": ["Default"],
            "previews": {"Default": preview}, "map": None,
        }))
        self.assertEqual(self.request("PUT", endpoint, {"revision": 0, "name": "  Calls  ", "layout": layout}), (
            200, {"active": "Calls", "revision": 1, "layout": layout, "names": ["Default", "Calls"],
                  "previews": {"Default": preview, "Calls": preview}, "map": None}))
        self.assertEqual(self.request("PUT", endpoint, {"revision": 1, "layout": revised})[1]["layout"], revised)
        self.assertEqual(self.request("PUT", endpoint, {"revision": 2, "map": map_layout})[0], 400)
        self.assertEqual(self.request("PUT", endpoint, {"revision": 2, "save_map": map_layout})[1]["map"], map_layout)
        self.server.shutdown()
        self.server = self.launch()
        self.assertEqual(self.request("GET", endpoint)[1], {
            "active": "Calls", "revision": 3, "layout": revised, "names": ["Default", "Calls"],
            "previews": {"Default": preview, "Calls": preview}, "map": map_layout,
        })
        self.assertEqual(self.request("PUT", endpoint, {"revision": 3, "name": "calls", "layout": revised})[0], 409)
        self.assertEqual(self.request("PUT", endpoint, {"revision": 3, "name": "Monitor", "layout": layout})[0], 200)
        self.assertEqual(self.request("PUT", endpoint, {"revision": 4, "select": "Calls"}), (200, {
            "active": "Calls", "revision": 5, "layout": revised, "names": ["Default", "Calls", "Monitor"],
            "previews": {"Default": preview, "Calls": preview, "Monitor": preview}, "map": map_layout,
        }))
        self.assertEqual(self.request("PUT", endpoint, {"revision": 4, "layout": layout})[0], 409)
        self.assertEqual(self.request("PUT", endpoint, {"revision": 4, "save_map": layout})[0], 409)
        self.assertEqual(self.request("GET", "/api/layout"), (200, {"layout": revised}))
        self.assertEqual(self.request("PUT", endpoint, {"revision": 5, "select": "Monitor"})[1]["layout"], layout)
        self.assertEqual(self.request("PUT", endpoint, {"revision": 6, "select": "Default"})[1]["layout"], layout)
        self.assertEqual(json.loads(legacy.read_text(encoding="utf-8"))["layouts"]["Calls"], revised)
        self.assertTrue(self.monitor.active)
        self.assertEqual(self.monitor.commands, [])

    def test_existing_named_layouts_reopen_from_snapshots_instead_of_autosaved_drafts(self):
        layout = {"schema": 1, "version": 1}
        revised = {**layout, "navigation": {"frame": ["p1"]}}
        legacy = self.server.layouts.path
        legacy.parent.mkdir()
        endpoint = "/api/workspaces"
        for fields in ({"schema": 2, "layout": revised}, {"schema": 3, "drafts": {"Calls": revised}, "map": layout}):
            with self.subTest(schema=fields["schema"]):
                legacy.write_text(json.dumps({
                    **fields, "active": "Calls", "revision": 5, "layouts": {"Default": None, "Calls": layout},
                }), encoding="utf-8")
                saved = self.request("GET", endpoint)[1]
                self.assertEqual(saved["layout"], layout)
                self.assertEqual(saved["map"], fields.get("map"))
                self.assertIsNone(self.request("PUT", endpoint, {"revision": 5, "select": "Default"})[1]["layout"])
                self.assertEqual(self.request("PUT", endpoint, {"revision": 6, "select": "Calls"})[1]["layout"], layout)
                self.assertNotIn("drafts", json.loads(legacy.read_text(encoding="utf-8")))

    def test_monitor_preferences_persist_separate_edits_without_call_commands(self):
        endpoint = "/api/ui-settings"
        initial = {"zoom": "stepped", "quick": ["dark", "light"], "colors": {}, "theme": "dark"}
        self.assertEqual(self.request("GET", endpoint), (200, initial))
        self.assertEqual(self.request("PUT", endpoint, {"zoom": "direct"}, auth=False)[0], 403)
        self.assertEqual(self.request("PUT", endpoint, {"zoom": "fast"})[0], 400)
        self.assertEqual(self.request("PUT", endpoint, {"theme": "midnight", "colors": {
            "surface": "url(https://example.test)",
        }})[0], 400)
        self.assertEqual(self.request("PUT", endpoint, {"zoom": "direct"})[0], 200)
        self.assertEqual(self.request("PUT", endpoint, {"theme": "midnight", "quick": True})[0], 200)
        self.assertEqual(self.request("PUT", endpoint, {"theme": "dark", "quick": False})[0], 200)
        self.assertEqual(self.request("PUT", endpoint, {"theme": "midnight", "colors": {"surface": "#102030"}})[0], 200)
        self.server.shutdown()
        self.server = self.launch()
        self.assertEqual(self.request("GET", endpoint), (200, {
            "zoom": "direct", "quick": ["light", "midnight"], "colors": {"midnight": {"surface": "#102030"}},
            "theme": "midnight",
        }))
        self.assertEqual(self.request("PUT", endpoint, {"theme": "midnight", "colors": {}})[1]["colors"], {})
        self.assertEqual(self.monitor.commands, [])

    def test_theme_migrates_once_and_stays_independent_of_named_layouts(self):
        layout = {"schema": 1, "version": 1}
        self.server.layouts.path.parent.mkdir()
        self.server.layouts.path.write_text(json.dumps({
            "schema": 3, "active": "Default", "revision": 0, "map": None,
            "layouts": {"Default": {**layout, "monitorTheme": "sand"}, "Calls": {**layout, "monitorTheme": "light"}},
            "drafts": {"Default": {**layout, "monitorTheme": "midnight"}},
        }), encoding="utf-8")
        self.server.preferences.path.write_text(json.dumps({
            "zoom": "direct", "quick": ["dark", "midnight"], "colors": {"midnight": {"surface": "#102030"}},
        }), encoding="utf-8")
        preferences = "/api/ui-settings"
        workspaces = "/api/workspaces"
        self.assertEqual(self.request("GET", preferences), (200, {
            "theme": "midnight",
            "zoom": "direct", "quick": ["dark", "midnight"], "colors": {"midnight": {"surface": "#102030"}},
        }))
        self.assertEqual(self.request("GET", "/api/layout"), (200, {"layout": layout}))
        self.assertEqual(self.request("PUT", workspaces, {"revision": 0, "select": "Calls"})[1]["layout"], layout)
        self.server.shutdown()
        self.server = self.launch()
        self.assertEqual(self.request("GET", preferences)[1]["theme"], "midnight")
        self.assertEqual(self.request("PUT", preferences, {"theme": "ember"})[1]["theme"], "ember")
        new = self.request("PUT", workspaces, {
            "revision": 1, "name": "Research", "layout": {**layout, "monitorTheme": "light"},
        })
        self.assertEqual(new[1]["layout"], layout)
        self.assertEqual(self.request("GET", preferences)[1]["theme"], "ember")

    @unittest.skipIf(WorkspaceWindow is None, "Install the Monitor runtime to check the embedded window")
    def test_native_window_resizes_workspace_and_session_composer(self):
        if not self.app.arguments():
            self.skipTest("Run this module separately to initialize WebEngine with a program name")
        layout = {"schema": 1, "version": 1, "floating": [], "hidden": [],
                  "root": {"kind": "panel", "id": "chat", "views": ["sessions"], "selected": "sessions"},
                  "views": {"sessions": {"type": "sessions"}}}
        self.assertEqual(self.request("PUT", "/api/workspaces", {"revision": 0, "layout": layout})[0], 200)
        window = WorkspaceWindow(self.server.origin, self.server.token, self.app)
        self.addCleanup(sip.delete, window)
        window.show()
        window.load_workspace()
        page = window.web_view.page()

        def javascript(source):
            return run_javascript(page, source)

        def wait_for(source):
            deadline = monotonic() + 8
            while not javascript(source):
                self.assertLess(monotonic(), deadline, source)
                QTest.qWait(20)

        surface = "document.querySelector('[data-trellis-part=surface][data-view=sessions]')"
        wait_for(f"{surface}?.getBoundingClientRect().width > 0 && "
                 "document.querySelector('.session-composer .composer-grip')?.offsetWidth > 0")
        size = javascript(f"window.fixtureResizeSurface = {surface}; [innerWidth, {surface}.offsetWidth]")
        original_size = window.size()
        window.resize(original_size.width() + 200, original_size.height() + 100)
        wait_for(f"innerWidth > {size[0]} && {surface}.offsetWidth > {size[1]}")
        self.assertTrue(javascript(f"window.fixtureResizeSurface === {surface}"))
        window.resize(original_size)
        wait_for(f"innerWidth === {size[0]} && {surface}.offsetWidth === {size[1]}")

        composer_box = "document.querySelector('.session-composer textarea').getBoundingClientRect()"
        grip_box = "document.querySelector('.session-composer .composer-grip').getBoundingClientRect()"
        x, y, width, height = javascript(f"[{composer_box}.x, {composer_box}.y, "
                                         f"{composer_box}.width, {composer_box}.height]")
        grip_x, grip_y, grip_width = javascript(
            f"[{grip_box}.x + {grip_box}.width / 2, {grip_box}.y + {grip_box}.height / 2, {grip_box}.width]")
        self.assertLess(x + width - grip_x, grip_width)
        self.assertLess(grip_y, y + height / 2)
        browser = window.web_view.focusProxy()
        point = QPoint(round(grip_x), round(grip_y))
        mouse = Qt.MouseButton.LeftButton
        QTest.mousePress(browser, mouse, pos=point)
        QTest.mouseMove(browser, point - QPoint(40, 0), 30)
        self.assertAlmostEqual(javascript(f"{composer_box}.height"), height, delta=1)
        QTest.mouseMove(browser, point - QPoint(40, 48), 30)
        wait_for(f"{composer_box}.height > {height + 30}")
        self.assertAlmostEqual(javascript(f"{composer_box}.width"), width, delta=1)
        QTest.mouseMove(browser, point - QPoint(40, 0), 30)
        wait_for(f"Math.abs({composer_box}.height - {height}) < 2")
        QTest.mouseRelease(browser, mouse, pos=point - QPoint(40, 0))
        javascript("document.querySelector('.session-composer .composer-grip').focus();")
        QTest.keyClick(browser, Qt.Key.Key_Up)
        wait_for(f"{composer_box}.height > {height + 8}")

    @unittest.skipIf(WorkspaceWindow is None, "Install the Monitor runtime to check the embedded window")
    def test_trellis_runs_inside_the_native_monitor_window(self):
        if not self.app.arguments():
            self.skipTest("Run this module separately to initialize WebEngine with a program name")
        self.enterContext(patch.object(self.server.codex.startup, "ensure",
                                       side_effect=VoiceError("No Codex fixture for this test.")))
        endpoint = "/api/workspaces"
        fixture = {"schema": 1, "version": 1, "floating": [], "hidden": []}
        room = {"kind": "panel", "id": "nodes-room", "views": ["nodes"], "selected": "nodes"}
        layout = {**fixture, "root": room, "views": {"nodes": {"type": "nodes"}}}
        for revision, name in enumerate(("Calls", "Monitoring")):
            self.assertEqual(self.request("PUT", endpoint, {"revision": revision, "name": name, "layout": layout})[0], 200)
        self.assertEqual(self.request("PUT", endpoint, {"revision": 2, "select": "Default"})[0], 200)
        tiles = {name: {
            "kind": "panel", "id": name, "views": [f"workspace-{name}"], "selected": f"workspace-{name}",
        } for name in ("Default", "Calls", "Monitoring")}
        group = {"kind": "split", "id": "pair", "axis": "y", "weights": [.5, .5],
                 "children": [tiles["Calls"], tiles["Monitoring"]]}
        root = {"kind": "split", "id": "map-root", "axis": "x", "weights": [.5, .5],
                "children": [tiles["Default"], group]}
        board = {**fixture, "root": root, "views": {tile["selected"]: {"type": tile["selected"]}
                                                  for tile in tiles.values()},
                 "navigation": {"frame": ["Calls", "Monitoring"]}}
        self.assertEqual(self.request("PUT", endpoint, {"revision": 3, "save_map": board})[0], 200)
        window = WorkspaceWindow(self.server.origin, self.server.token, self.app)
        self.addCleanup(sip.delete, window)
        window.show()
        window.load_workspace()
        page = window.web_view.page()

        def javascript(source):
            return run_javascript(page, source)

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
                "const sidebar = document.querySelector('#workspace-sidebar');"
                "if (sidebar.hidden) document.querySelector('#workspace-sidebar-toggle').click();"
                "const button = Array.from(sidebar.querySelectorAll('.launcher'))"
                ".find(item => item.lastChild.textContent === name); button.click();"
                "return Array.from(document.querySelectorAll('[data-trellis-part=tab-title]'))"
                ".some(tab => tab.textContent === (name === 'New Codex panel' ? 'Codex' : name)); })()")

        node = {"name": "Fixture PC", "local": True, "state": "Online", "telemetry": "live",
                "sample": {"at": 1000, "cpu": {"name": "Fixture CPU", "used": 12}, "gpus": []}}
        span = {"id": "test-span", "machine": "Fixture PC", "node": "local", "module": "Fixture",
                "stage": "Waiting for fixture", "start": 995, "end": None}
        self.monitor.snapshot.update(at=1000, nodes=[node], activity=[span], presence=True)

        self.assertTrue(javascript("""(() => {
            const toggle = document.querySelector('#workspace-sidebar-toggle');
            const sidebar = document.querySelector('#workspace-sidebar');
            const workspace = document.querySelector('#workspace');
            const width = workspace.clientWidth;
            if (!sidebar.hidden || sidebar.closest('.trellis')) return false;
            toggle.click();
            if (sidebar.hidden || toggle.getAttribute('aria-expanded') !== 'true'
                || workspace.clientWidth >= width || sidebar.clientHeight !== workspace.clientHeight) return false;
            const voice = sidebar.querySelector('#voice-launchers').closest('details');
            voice.querySelector('summary').click();
            if (voice.open) return false;
            toggle.click();
            if (!sidebar.hidden || toggle.getAttribute('aria-expanded') !== 'false'
                || workspace.clientWidth !== width) return false;
            toggle.click();
            if (sidebar.hidden || voice.open) return false;
            voice.querySelector('summary').click();
            return voice.open;
        })()"""))
        self.assertTrue(open_panel("Nodes"))
        self.assertTrue(javascript("!document.querySelector('#workspace-sidebar').hidden"))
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

        javascript("document.querySelector('#overview').click();"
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
        snapshot = self.monitor.snapshot
        self.monitor.snapshot = None
        wait_for("document.querySelector('#connection span').textContent === 'Connecting…'"
                 " && !document.querySelector('#host-control-error').hidden"
                 " && document.querySelector('#host-control-error').textContent === 'Waiting for runtime observations.'")
        self.monitor.snapshot = snapshot
        wait_for("document.querySelector('#connection').dataset.state === 'online'"
                 " && document.querySelector('#host-control-error').hidden")
        self.assertEqual(javascript("Array.from(document.querySelectorAll('#voice-launchers button'), "
                                    "button => button.lastChild.textContent)"), ["SST", "TTS", "Voice cloning"])
        expected = ["Nodes", "Timeline", "Log", "Diagnostics", "Routing", "Settings", "JevOS", "File Explorer",
                    "Kindroid Hannah", "dB Meters", "Profile", "Sound Control", "Local Model", "Cloud Model",
                    "SST", "TTS", "Voice cloning",
                    "Hermes Chat", "Hermes Settings", "New Codex panel", "Monitor Settings", "Color Themes"]
        self.assertEqual(javascript("Array.from(document.querySelectorAll('#workspace-sidebar .launcher'), "
                                    "button => button.lastChild.textContent)"), expected)
        for name in expected:
            self.assertTrue(open_panel(name), name)
        self.assertTrue(open_panel("New Codex panel"))
        self.assertEqual(javascript("document.querySelectorAll('.codex-panel').length"), 2)
        markdown = json.dumps("# Heading\n\n**Bold and *italic***\n\n<img src=x>\n\n- One\n- Two")
        javascript(
            "import(new URL('/session_markdown.js', location.href).href).then(({renderMarkdown}) => {"
            "const bubble = document.createElement('div');"
            f"renderMarkdown(bubble, {markdown});"
            "window.fixtureMarkdown = bubble.querySelector('h1')?.textContent === 'Heading'"
            " && bubble.querySelector('strong em')?.textContent === 'italic'"
            " && bubble.querySelectorAll('li').length === 2"
            " && bubble.textContent.includes('<img src=x>') && !bubble.querySelector('img');"
            "}); true")
        wait_for("window.fixtureMarkdown === true")
        wait_for("document.querySelector('[data-view=colorThemes] .theme-picker button')?.offsetWidth > 0")
        self.assertEqual(javascript("document.querySelectorAll('.theme-picker button').length"), 9)
        javascript("""Array.from(document.querySelectorAll('.theme-picker button'))
            .find(button => button.textContent === 'Midnight').click(); true""")
        wait_for("document.documentElement.dataset.theme === 'midnight'")
        self.assertEqual(self.request("GET", "/api/ui-settings")[1]["theme"], "dark")
        self.assertIsNone(self.request("GET", "/api/layout")[1]["layout"])
        javascript("""(() => {
            const surface = [...document.querySelectorAll('.theme-colors label')]
                .find(label => label.textContent === 'Panels').querySelector('input');
            surface.value = '#102030';
            surface.dispatchEvent(new Event('input'));
            document.querySelector('.theme-actions .primary').click();
        })()""")
        wait_for("document.querySelector('[data-view=colorThemes] [role=status]').textContent === 'Theme applied.'")
        self.assertEqual(self.request("GET", "/api/ui-settings")[1]["colors"], {"midnight": {"surface": "#102030"}})
        javascript("document.querySelector('.theme-controls input').click(); true")
        wait_for("document.querySelector('.theme-controls p').textContent.endsWith('Midnight')")
        for theme in ("dark", "light", "midnight"):
            javascript("document.querySelector('#theme').click(); true")
            wait_for(f"document.documentElement.dataset.theme === '{theme}'")
        self.assertTrue(javascript("getComputedStyle(document.documentElement).getPropertyValue('--surface').trim() === '#102030'"))

        def wheel(selector, delta):
            javascript(f"""(() => {{
                const target = document.querySelector({json.dumps(selector)});
                const rect = target.getBoundingClientRect();
                target.dispatchEvent(new WheelEvent('wheel', {{
                    bubbles: true, cancelable: true, ctrlKey: true, deltaY: {delta}, deltaMode: 1,
                    clientX: rect.left + rect.width / 2, clientY: rect.top + rect.height / 2,
                }}));
            }})()""")

        calls_tile = "#workspace-map [data-view=workspace-Calls] .workspace-tile"
        live_fit = ("document.querySelector('#workspace-map').hidden"
                    " && document.querySelector('#workspace-name span').textContent === 'Calls'"
                    " && !!document.querySelector('#workspace [data-view=nodes]')"
                    " && !document.querySelector('#workspace .trellis[data-framed]')")
        tile_frame = "!!document.querySelector('#workspace-map [data-trellis-part=panel][data-framed]')"
        javascript("document.querySelector('#workspace-map-button').click(); true")
        wait_for("!document.querySelector('#workspace-map').hidden")
        self.assertTrue(javascript("document.querySelectorAll('#workspace .monitor-view').length === 0"
                                   " && document.querySelectorAll('#workspace-map .workspace-tile').length === 3"
                                   " && document.querySelector('#workspace-map .workspace-tile-diagram span') !== null"))
        self.assertEqual(javascript("document.querySelector('#workspace-name span').textContent"), "Default")
        wheel(calls_tile, -3)
        wait_for(tile_frame)
        self.assertTrue(javascript("!document.querySelector('#workspace-map').hidden"))
        QTest.qWait(350)
        wheel(calls_tile, -3)
        wait_for(live_fit)
        self.assertEqual(javascript("document.documentElement.dataset.theme"), "midnight")
        self.assertTrue(javascript("getComputedStyle(document.documentElement).getPropertyValue('--surface').trim() === '#102030'"))
        QTest.qWait(350)
        wheel("#workspace .trellis", 3)
        wait_for("!document.querySelector('#workspace-map').hidden && " + tile_frame)
        self.assertEqual(self.request("GET", endpoint)[1]["map"]["navigation"]["frame"], ["Calls", "Monitoring"])
        javascript("document.querySelector('#save-map').click(); true")
        wait_for("document.querySelector('#workspace-save-status').textContent === 'Map saved.'")
        self.assertEqual(self.request("GET", endpoint)[1]["map"]["navigation"]["frame"], ["Calls"])

        javascript("document.querySelector('#workspace-map-button').click(); true")
        wait_for(live_fit)
        self.assertTrue(open_panel("Monitor Settings"))
        wait_for("document.querySelector('#workspace-zoom-mode')?.offsetWidth > 0")
        self.assertEqual(javascript("document.querySelector('#workspace-zoom-mode').value"), "stepped")
        javascript("""const zoom = document.querySelector('#workspace-zoom-mode');
            zoom.value = 'direct'; zoom.dispatchEvent(new Event('change')); true""")
        wait_for("document.querySelector('[data-view=monitorSettings] [role=status]').textContent === 'Zoom setting saved.'")
        self.assertNotIn("monitorSettings", self.request("GET", endpoint)[1]["layout"]["views"])
        javascript("document.querySelector('#workspace-name').click();"
                   "document.querySelector('#save-current-workspace').click(); true")
        wait_for("document.querySelector('#workspace-save-status').textContent === 'Workspace saved.'")
        self.assertIn("monitorSettings", self.request("GET", endpoint)[1]["layout"]["views"])
        self.assertTrue(open_panel("Diagnostics"))
        javascript("document.querySelector('#workspace-map-button').click(); true")
        wait_for(f"!document.querySelector('#workspace-map').hidden && !({tile_frame})")
        QTest.qWait(350)
        wheel(calls_tile, -3)
        wait_for(live_fit)
        QTest.qWait(350)
        wheel("#workspace .trellis", 3)
        wait_for("!document.querySelector('#workspace-map').hidden"
                 " && !!document.querySelector('#workspace-map .trellis[data-framed]')"
                 " && !document.querySelector('#workspace-map [data-trellis-part=panel][data-framed]')")
        self.assertEqual(self.request("GET", endpoint)[1]["map"]["navigation"]["frame"], ["Calls"])
        window.web_view.reload()
        wait_for("document.querySelector('#workspace-map')?.hidden"
                 " && document.querySelector('#workspace-name span')?.textContent === 'Calls'"
                 " && !!document.querySelector('#workspace [data-view=monitorSettings]')")
        self.assertFalse(javascript("!!document.querySelector('#workspace [data-view=diagnostics]')"))
        javascript("""document.querySelector('#workspace-name').click();
            [...document.querySelectorAll('#workspace-choices button')]
                .find(button => button.textContent === 'Default').click(); true""")
        wait_for("document.querySelector('#workspace-name span').textContent === 'Default'")
        self.assertFalse(javascript("!!document.querySelector('#workspace [data-view=diagnostics]')"))
        self.assertTrue(open_panel("Diagnostics"))
        revision = self.request("GET", endpoint)[1]["revision"]
        self.assertEqual(self.request("PUT", endpoint, {"revision": revision, "save_map": board})[0], 200)
        save_current = ("document.querySelector('#workspace-name').click();"
                        "document.querySelector('#save-current-workspace').click(); true")
        javascript(save_current)
        wait_for("document.querySelector('#workspace-save-status').textContent.includes('Saved workspaces reloaded')")
        self.assertTrue(javascript("!!document.querySelector('#workspace [data-view=diagnostics]')"))
        self.assertIsNone(self.request("GET", endpoint)[1]["layout"])
        self.assertEqual(self.request("PUT", endpoint, {
            "revision": revision + 1, "name": "Other window", "layout": layout,
        })[0], 200)
        javascript(save_current)
        wait_for("document.querySelector('#workspace-name span').textContent === 'Other window'")
        self.assertFalse(javascript("!!document.querySelector('#workspace [data-view=diagnostics]')"))
        javascript(save_current)
        wait_for("document.querySelector('#workspace-save-status').textContent === 'Workspace saved.'")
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
        self.assertEqual(self.request("PUT", "/api/layout", {})[0], 404)
        self.assertEqual(self.request("GET", "/api/workspaces", auth=False)[0], 403)
        self.assertEqual(self.request("PUT", "/api/workspaces", {}, auth=False)[0], 403)
        self.assertEqual(self.monitor.commands, [])
