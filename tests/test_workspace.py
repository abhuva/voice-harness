from base64 import b64decode, b64encode
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory
from threading import Event, Thread
from time import monotonic
import unittest
from unittest.mock import Mock, patch

from PyQt6 import sip
from PyQt6.QtCore import QPoint, QPointF, Qt, QUrl, QUrlQuery
from PyQt6.QtGui import QImage, QWheelEvent
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QMessageBox

from voice_harness.admission import Admission
from voice_harness.bases_index import BasesRunner
from voice_harness.contracts import VoiceError
from voice_harness.code_graph import git
from voice_harness.codex_service import CodexServer
from voice_harness.local_file_updates import replace_document
from voice_harness.monitor_ipc import MonitorServer, socket_name
from voice_harness.harness import Harness
from voice_harness.music_player import MusicPlayer
from voice_harness.music_service import MusicService
from voice_harness.state import State
from voice_harness.supernote_device import DeviceEntry
from voice_harness.supernote_render import RenderedPage
from voice_harness.workspace_app import WorkspaceServer
from voice_harness.workspace_documents import DocumentChanged, WorkspaceDocuments
from voice_harness.workspace_host import STARTUP_TIMEOUT, WorkspaceHost
from voice_harness.workspace_images import cover_preview
from voice_harness.workspace_music import WorkspaceMusic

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


def wheel_over(window, selector, delta, modifiers=Qt.KeyboardModifier.ShiftModifier):
    web = window.web_view
    x, y = run_javascript(web.page(), f"""(() => {{
        const box = document.querySelector({json.dumps(selector)}).getBoundingClientRect();
        return [box.x + box.width / 2, box.y + box.height / 2];
    }})()""")
    receiver = web.focusProxy()
    position = web.mapToGlobal(QPoint(round(x), round(y)))
    event = QWheelEvent(QPointF(receiver.mapFromGlobal(position)), QPointF(position), QPoint(), QPoint(0, delta),
                        Qt.MouseButton.NoButton, modifiers, Qt.ScrollPhase.NoScrollPhase, False)
    QApplication.sendEvent(receiver, event)


class FixtureMonitor:
    def __init__(self):
        self.snapshot = {"at": 1, "nodes": [], "routing": {"routes": {}}, "phone": {"saved": "phone"},
                         "activity": [], "diagnostics": {}}
        self.operator = None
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
            return self.operator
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

    def fixture_image(self, name):
        image = QImage(24, 16, QImage.Format.Format_RGB32)
        image.fill(Qt.GlobalColor.darkCyan)
        path = self.root / name
        self.assertTrue(image.save(str(path)))
        return path

    def music_fixture(self, output):
        player = MusicPlayer(self.root / "playlist.sqlite3", output)
        service = MusicService(player, Mock())
        listener = MonitorServer(self.root, service, name=socket_name(self.root, "music"))
        self.addCleanup(listener.close)
        self.server.music = WorkspaceMusic(self.root, launch=lambda _: False)
        return player

    def test_music_api_requires_authentication_and_accepts_only_track_commands(self):
        output = Mock()
        self.music_fixture(output)
        endpoint = "/api/music-player"
        self.assertEqual(self.request("GET", endpoint, auth=False)[0], 403)
        self.assertEqual(self.request("PUT", endpoint, auth=False)[0], 403)
        self.assertEqual(self.request("PUT", endpoint, {"action": "add", "paths": ["private.mp3"]})[0], 409)
        self.assertEqual(self.request("PUT", endpoint, {"action": "play", "path": "private.mp3"})[0], 409)
        token = self.server.music.select([str(self.root / "Fixture.mp3")])
        add = {"action": "add", "selection": token}
        self.assertEqual(self.request("PUT", endpoint, add)[0], 200)
        self.assertEqual(self.request("PUT", endpoint, add)[0], 409)
        code, result = self.request("GET", endpoint)
        self.assertEqual(code, 200)
        track, = result["tracks"]
        self.assertEqual(track, {"id": track["id"], "name": "Fixture.mp3"})
        output.state.return_value = "playing"
        self.assertEqual(self.request("PUT", endpoint, {"action": "play", "id": track["id"]})[1]["state"], "playing")
        output.start.assert_called_once()

    @unittest.skipIf(WorkspaceWindow is None, "Install the Monitor runtime to check the embedded window")
    def test_music_panel_adds_multiple_files_and_reopens_without_stopping_output(self):
        if not self.app.arguments():
            self.skipTest("Run this module separately to initialize WebEngine with a program name")
        output = Mock()
        output.state.return_value = "playing"
        player = self.music_fixture(output)
        paths = [str(self.root / "First & second.MP3"), str(self.root / "Third.mp3")]
        picker = self.enterContext(patch("voice_harness.workspace_window.QFileDialog.getOpenFileNames",
                                         side_effect=[([], ""), (paths, "MP3 files (*.mp3)")]))
        def open_window():
            window = WorkspaceWindow(self.server.origin, self.server.token, self.app,
                                     choose_music_files=self.server.music.select)
            self.addCleanup(lambda: sip.delete(window) if not sip.isdeleted(window) else None)
            window.show()
            window.load_workspace()
            return window

        window = open_window()

        def javascript(source):
            return run_javascript(window.web_view.page(), source)

        def wait_for(source):
            deadline = monotonic() + 6
            while not javascript(source):
                self.assertLess(monotonic(), deadline, source)
                QTest.qWait(20)

        add = "document.querySelector('.music-toolbar button')"
        play = "document.querySelector('.music-toolbar button:nth-child(2)')"
        status = "document.querySelector('.music-player [role=status]')"
        launch = "document.querySelector('#workspace-sidebar [data-panel=musicPlayer]')"
        wait_for("document.querySelector('#workspace-sidebar-toggle')?.disabled === false")
        javascript("document.querySelector('#workspace-sidebar-toggle').click()")
        wait_for(f"Boolean({launch})")
        javascript(f"{launch}.click()")
        wait_for(f"{status}?.textContent === 'No tracks yet.'")

        def click(control):
            x, y = javascript(f"""(() => {{
                const box = {control}.getBoundingClientRect();
                return [box.x + box.width / 2, box.y + box.height / 2];
            }})()""")
            QTest.mouseClick(window.web_view.focusProxy(), Qt.MouseButton.LeftButton, pos=QPoint(round(x), round(y)))

        click(add)
        wait_for(f"{add}?.disabled === false")
        self.assertEqual(picker.call_count, 1)
        self.assertEqual(player.snapshot()["tracks"], [])
        click(add)
        wait_for("document.querySelectorAll('.music-playlist li').length === 2")
        self.assertEqual(picker.call_args.args[-1], "MP3 files (*.mp3)")
        self.assertEqual(javascript("[...document.querySelectorAll('.music-playlist li button:first-child')]"
                                    ".map(button => button.textContent)"), [Path(path).name for path in paths])
        output.start.assert_not_called()

        javascript(f"{play}.click()")
        wait_for(f"{play}?.textContent === 'Pause'")
        output.pause.side_effect = lambda: setattr(output.state, "return_value", "paused")
        javascript(f"{play}.click()")
        wait_for(f"{status}?.textContent === 'Paused'")
        output.play.side_effect = lambda: setattr(output.state, "return_value", "playing")
        javascript(f"{play}.click()")
        wait_for(f"{status}?.textContent === 'Playing'")
        stop_count = output.stop.call_count
        javascript("""document.querySelector('[role=tab][data-type=musicPlayer] [data-trellis-part=tab-close]').click()""")
        wait_for("!document.querySelector('.music-player')")
        self.assertEqual(output.stop.call_count, stop_count)
        javascript(f"{launch}.click()")
        wait_for(f"{status}?.textContent === 'Playing'")
        self.assertEqual(javascript("document.querySelector('.music-playlist [aria-current=true]').textContent"),
                         Path(paths[0]).name)
        sip.delete(window)
        self.server.shutdown()
        self.server = self.launch()
        self.server.music = WorkspaceMusic(self.root, launch=lambda _: False)
        window = open_window()
        wait_for("document.querySelector('#workspace-sidebar-toggle')?.disabled === false")
        if javascript("document.querySelector('#workspace-sidebar').hidden"):
            javascript("document.querySelector('#workspace-sidebar-toggle').click()")
        wait_for(f"Boolean({launch})")
        javascript(f"{launch}.click()")
        wait_for(f"{status}?.textContent === 'Playing'")
        self.assertEqual(output.stop.call_count, stop_count)
        javascript("document.querySelector('.music-toolbar button:last-child').click()")
        wait_for(f"{status}?.textContent === '2 tracks'")

    def test_bases_previews_scale_and_apply_jpeg_orientation(self):
        image = QImage(800, 400, QImage.Format.Format_RGB32)
        image.fill(Qt.GlobalColor.darkCyan)
        png = self.root / "cover.png"
        jpeg = self.root / "cover.jpg"
        self.assertTrue(image.save(str(png)))
        self.assertTrue(image.save(str(jpeg)))
        original = jpeg.read_bytes()
        # Little-endian EXIF with a single Orientation tag set to 6 (rotate 90 degrees).
        exif = (b"Exif\0\0II\x2a\0\x08\0\0\0\x01\0"
                b"\x12\x01\x03\0\x01\0\0\0\x06\0\0\0\0\0\0\0")
        jpeg.write_bytes(original[:2] + b"\xff\xe1" + (len(exif) + 2).to_bytes(2, "big") + exif + original[2:])
        for path, dimensions in ((png, (480, 240)), (jpeg, (240, 480))):
            with self.subTest(path=path.name):
                result = cover_preview(path)["image"]
                preview = QImage.fromData(b64decode(result.split(",", 1)[1]))
                self.assertEqual((preview.width(), preview.height()), dimensions)

    def test_bases_previews_reject_an_oversized_svg_before_rendering(self):
        svg = self.root / "large.svg"
        svg.write_text('<svg xmlns="http://www.w3.org/2000/svg" width="10000" height="10000"/>', encoding="utf-8")
        with self.assertRaisesRegex(VoiceError, "Could not read the Bases image"):
            cover_preview(svg)

    def test_bases_previews_scale_avif_to_bounded_png(self):
        try:
            from PIL import Image, features
        except ImportError:
            self.skipTest("Install Pillow with the Monitor runtime")
        if not features.check("avif"):
            self.skipTest("Pillow AVIF support is unavailable")
        avif = self.root / "cover.avif"
        Image.new("RGB", (900, 600), (0, 100, 120)).save(avif, "AVIF")
        result = cover_preview(avif)["image"]
        self.assertTrue(result.startswith("data:image/png;base64,"))
        preview = QImage.fromData(b64decode(result.split(",", 1)[1]))
        self.assertEqual((preview.width(), preview.height()), (480, 320))

    def test_processes_require_the_authenticated_workspace(self):
        response = {"state": "sampling", "at": None, "groups": []}
        with patch.object(self.server.processes, "read", return_value=response) as read:
            self.assertEqual(self.request("GET", "/api/processes", auth=False)[0], 403)
            self.assertEqual(self.request("PUT", "/api/processes", {})[0], 404)
            read.assert_not_called()
            self.assertEqual(self.request("GET", "/api/processes"), (200, response))
            read.assert_called_once_with()
        code, catalog = self.request("GET", "/api/module-catalog")
        self.assertEqual(code, 200)
        self.assertIn(("processes", "Processes"), {(module["id"], module["title"]) for module in catalog})

    @unittest.skipIf(WorkspaceWindow is None, "Install the Monitor runtime to check the embedded window")
    def test_native_hannah_refreshes_history_and_displays_provider_text_literally(self):
        if not self.app.arguments():
            self.skipTest("Run this module separately to initialize WebEngine with a program name")
        ident = "f" * 32
        session = {"id": ident, "title": "Fixture", "label": "Fixture Kin", "provider": "kindroid",
                   "page": {"id": ident, "messages": [], "before": None, "has_reply": False},
                   "operation": {}, "controls": {"busy": False, "can_call": True}}
        self.monitor.operator = {"session": session}
        dispatch = self.monitor.dispatch

        def fixture(command, argument):
            if command == "session_refresh_history":
                self.monitor.commands.append((command, argument))
                session["page"]["messages"] = [{"id": "kindroid-history-1", "body": "**Fixture** <img src=x>",
                                                 "speaker": "Hannah", "origin": "Kindroid text"}]
                session["operation"] = {"stage": "Kindroid history refreshed · 1 new message."}
                return None
            return dispatch(command, argument)

        self.enterContext(patch.object(self.monitor, "dispatch", side_effect=fixture))
        layout = {"schema": 1, "version": 1, "floating": [], "hidden": [],
                  "root": {"kind": "panel", "id": "chat", "views": ["sessions"], "selected": "sessions"},
                  "views": {"sessions": {"type": "sessions"}}}
        self.assertEqual(self.request("PUT", "/api/workspaces", {"revision": 0, "layout": layout})[0], 200)
        window = WorkspaceWindow(self.server.origin, self.server.token, self.app)
        self.addCleanup(sip.delete, window)
        window.show()
        window.load_workspace()

        def javascript(source):
            return run_javascript(window.web_view.page(), source)

        def wait_for(source):
            deadline = monotonic() + 6
            while not javascript(source):
                self.assertLess(monotonic(), deadline, source)
                QTest.qWait(20)

        refresh = ("[...document.querySelectorAll('.sessions-view button')]"
                   ".find(button => button.textContent === 'Refresh history')")
        wait_for(f"{refresh}?.disabled === false")
        javascript(f"{refresh}.click()")
        wait_for("document.querySelector('.sessions-view .message-markdown')?.textContent === '**Fixture** <img src=x>'")
        self.assertFalse(javascript("Boolean(document.querySelector('.sessions-view .message-markdown :is(strong, img)'))"))
        self.assertIn(("session_refresh_history", ident), self.monitor.commands)
        session["provider"] = "local"
        wait_for(f"{refresh}?.hidden === true")

    @unittest.skipIf(WorkspaceWindow is None, "Install the Monitor runtime to check the embedded window")
    def test_native_processes_expands_the_idle_codex_worker_and_sorts_live_measurements(self):
        if not self.app.arguments():
            self.skipTest("Run this module separately to initialize WebEngine with a program name")
        mib = 1024 ** 2
        at = 1_798_000_000
        monitor = {"id": "1:1", "pid": 1, "depth": 0, "name": "Monitor", "state": "Running",
                   "cpu": 4.0, "ram": 100 * mib, "vram": 5000 * mib, "details": [], "image": "monitor.exe", "started": at}
        codex = {**monitor, "id": "2:2", "pid": 2, "name": "Codex service", "cpu": 1.0, "ram": 100 * mib, "vram": None}
        child = {**codex, "id": "3:3", "pid": 3, "depth": 1, "name": "Fixture task", "state": "Idle",
                 "cpu": 0.0, "ram": 200 * mib, "image": "codex.exe", "details": ["codex/fixture"]}
        response = {"state": "ready", "at": at, "adapter_vram": 449 * mib, "groups": [
            {"id": "1:1", "name": "Monitor", "state": "Running", "processes": [monitor]},
            {"id": "2:2", "name": "Codex service", "state": "Running", "processes": [codex, child]},
        ]}
        self.enterContext(patch.object(self.server.processes, "read", return_value=response))
        window = WorkspaceWindow(self.server.origin, self.server.token, self.app)
        self.addCleanup(sip.delete, window)
        window.show()
        window.load_workspace()

        def javascript(source):
            return run_javascript(window.web_view.page(), source)

        def wait_for(source):
            deadline = monotonic() + 6
            while not javascript(source):
                self.assertLess(monotonic(), deadline, source)
                QTest.qWait(20)

        wait_for("document.querySelector('#workspace-sidebar-toggle')?.disabled === false")
        javascript("document.querySelector('#workspace-sidebar-toggle').click()")
        launcher = "[...document.querySelectorAll('#workspace-sidebar .launcher')]" \
                   ".find(button => button.lastChild.textContent === 'Processes')"
        wait_for(f"Boolean({launcher})")
        javascript(f"{launcher}.click()")
        wait_for("document.querySelector('.process-group button')?.textContent === 'Codex service'")
        self.assertTrue(javascript("document.querySelector('.process-sampled').textContent.includes('Adapter VRAM in use 449 MiB')"))
        self.assertTrue(javascript("document.querySelector('.process-table th:last-child button').textContent === 'Attributed VRAM'"))
        self.assertTrue(javascript("document.querySelector('.process-group')?.textContent.includes('300 MiB')"))
        javascript("document.querySelector('.process-group button').click()")
        wait_for("[...document.querySelectorAll('.process-child')].some(row => "
                 "row.textContent.includes('Fixture task') && row.textContent.includes('Idle') "
                 "&& row.textContent.includes('200 MiB') && row.textContent.includes('codex/fixture'))")
        javascript("[...document.querySelectorAll('.process-table th button')]"
                   ".find(button => button.textContent === 'CPU').click()")
        wait_for("document.querySelector('.process-group button')?.textContent === 'Monitor'")
        javascript("document.querySelector('.process-toolbar button').click()")
        wait_for("!document.querySelector('.process-toolbar button')?.disabled && "
                 "document.querySelectorAll('.process-child').length === 2")

    def existing_bookmark_links(self, identifier):
        navigation = self.request("GET", "/api/navigation")[1]
        navigation["revision"] = 1
        navigation["groups"].append({"id": "fixture-sites", "name": "Fixture sites",
                                     "shortcuts": [{"id": "fixture-link", "panel": identifier}]})
        navigation["dock"] = [{"panel": identifier}]
        path = self.server.navigation.path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"schema": 3, **navigation}), encoding="utf-8")
        return navigation

    def test_web_viewer_bookmarks_are_local_and_existing_links_survive_catalog_removal(self):
        endpoint = "/api/web-viewer"
        self.assertEqual(self.request("GET", endpoint, auth=False)[0], 403)
        self.assertEqual(self.request("PUT", endpoint, {"action": "open", "url": "http://localhost:4998/"},
                                      auth=False)[0], 403)
        for url in (
            "https://example.test/", "file:///C:/test.md", "http://127.0.0.1@example.test/",
            "http://localhost.example.test/", "http://127.1:4998/", "http://localhost:65536/",
            "http://localhost:0/", "http://localhost:4998\\@example.test/", self.server.origin,
        ):
            with self.subTest(url=url):
                self.assertEqual(self.request("PUT", endpoint, {"action": "open", "url": url})[0], 409)
        self.assertFalse(self.server.websites.allows_frame("http", "localhost", 4998))
        code, result = self.request("PUT", endpoint, {"action": "open", "url": "HTTP://LOCALHOST:04998/a#here"})
        self.assertEqual((code, result), (200, {"url": "http://localhost:4998/a#here"}))
        self.assertTrue(self.server.websites.allows_frame("http", "localhost", 4998))
        self.assertFalse(self.server.websites.allows_frame("https", "localhost", 4998))
        self.assertFalse(self.server.websites.path.exists())

        payload = {"action": "save", "title": " Fixture ledger ", "url": "http://127.0.0.1:4999/"}
        code, result = self.request("PUT", endpoint, payload)
        self.assertEqual(code, 200)
        shortcut = result["shortcut"]
        self.assertEqual(shortcut["title"], "Fixture ledger")
        self.assertEqual(self.request("GET", endpoint)[1], {"shortcuts": [shortcut]})
        self.assertFalse(self.server.websites.allows_frame("http", "127.0.0.1", 4999))
        self.assertNotIn(shortcut["id"], {module["id"] for module in self.request("GET", "/api/module-catalog")[1]})
        navigation = self.request("GET", "/api/navigation")[1]
        navigation["dock"] = [{"panel": shortcut["id"]}]
        self.assertEqual(self.request("PUT", "/api/navigation", navigation)[0], 409)

        navigation = self.existing_bookmark_links(shortcut["id"])
        navigation["groups"][-1]["shortcuts"][0]["label"] = "Ledger link"
        code, saved = self.request("PUT", "/api/navigation", navigation)
        self.assertEqual(code, 200)
        self.assertEqual(saved["groups"][-1], navigation["groups"][-1])

        updated = {**payload, "title": "Renamed ledger", "id": shortcut["id"]}
        self.assertEqual(self.request("PUT", endpoint, updated)[1]["shortcut"]["id"], shortcut["id"])
        self.server = self.launch()
        self.assertEqual(self.request("GET", endpoint)[1]["shortcuts"][0]["title"], "Renamed ledger")
        self.assertEqual(self.request("GET", "/api/navigation/dock")[1]["dock"], navigation["dock"])
        self.assertEqual(self.request("GET", "/api/navigation")[1]["groups"][-1], navigation["groups"][-1])
        self.assertEqual(self.request("PUT", endpoint, {"action": "remove", "id": shortcut["id"]})[1]["shortcuts"], [])

    def test_invalid_web_viewer_shortcuts_leave_the_modules_catalog_available(self):
        shortcut_path = self.server.websites.path
        shortcut_path.parent.mkdir(parents=True, exist_ok=True)
        shortcut_path.write_text("{", encoding="utf-8")
        self.assertEqual(self.request("GET", "/api/web-viewer")[0], 409)
        code, catalog = self.request("GET", "/api/module-catalog")
        self.assertEqual(code, 200)
        self.assertIn("webViewer", {entry["id"] for entry in catalog})

    def test_web_viewer_preserves_previous_shortcuts_when_json_escaping_exceeds_the_limit(self):
        websites = self.server.websites
        url = "http://localhost/"
        entry = {"action": "save", "title": "Fixture", "url": url + '"' * (2048 - len(url))}
        previous = []
        for _ in range(32):
            try:
                previous = websites.change(entry)["shortcuts"]
            except VoiceError as error:
                self.assertIn("storage limit", str(error))
                break
        else:
            self.fail("An oversized shortcut document was saved.")
        self.assertGreater(len(previous), 0)
        self.assertEqual(websites.read()["shortcuts"], previous)

    @unittest.skipIf(WorkspaceWindow is None, "Install the Monitor runtime to check the embedded window")
    def test_native_jevos_picker_publishes_selection_and_cancellation(self):
        if not self.app.arguments():
            self.skipTest("Run this module separately to initialize WebEngine with a program name")
        window = WorkspaceWindow(self.server.origin, self.server.token, self.app)
        self.addCleanup(sip.delete, window)
        page = window.web_view.page()
        request = Mock()
        request.requestedUrl.return_value = QUrl(self.server.origin + "/native/picker/jevos-folder")
        request.isUserInitiated.return_value = True
        selected = str(self.root / "Fixture JevOS directory")
        with (patch("voice_harness.workspace_window.QFileDialog.getExistingDirectory",
                    side_effect=[selected, ""]) as directory_picker,
              patch.object(page, "publish_selection") as publish):
            page.open_link(request)
            page.open_link(request)
        self.assertEqual(directory_picker.call_count, 2)
        self.assertEqual([call.args for call in publish.call_args_list],
                         [("jevos-folder", {"path": selected}), ("jevos-folder", {"path": ""})])

    @unittest.skipIf(WorkspaceWindow is None, "Install the Monitor runtime to check the embedded window")
    def test_native_web_viewer_loads_local_site_and_restores_pinned_shortcuts(self):
        if not self.app.arguments():
            self.skipTest("Run this module separately to initialize WebEngine with a program name")
        form_received = Event()
        unexpected = Event()

        class FixtureSite(BaseHTTPRequestHandler):
            def do_GET(handler):
                if handler.path == "/blocked":
                    unexpected.set()
                if handler.path == "/search?q=fixture":
                    form_received.set()
                if handler.path == "/redirect":
                    handler.send_response(302)
                    handler.send_header("Location", blocked_url)
                    handler.end_headers()
                    return
                body = (b'<!doctype html><title>Fixture site</title><form action="/search">'
                        b'<input name="q" value="fixture"><button>Submit fixture query</button></form>')
                handler.send_response(200)
                handler.send_header("Content-Type", "text/html")
                handler.send_header("Content-Length", str(len(body)))
                handler.end_headers()
                handler.wfile.write(body)

            def log_message(self, *_):
                pass

        site, other = (self.enterContext(ThreadingHTTPServer(("127.0.0.1", 0), FixtureSite)) for _ in range(2))
        for server in (site, other):
            Thread(target=server.serve_forever, kwargs={"poll_interval": .025}, daemon=True).start()
            self.addCleanup(server.shutdown)
        url = f"http://127.0.0.1:{site.server_port}/"
        blocked_url = f"http://127.0.0.1:{other.server_port}/blocked"
        pinned_url = url + "pinned"
        code, result = self.request("PUT", "/api/web-viewer",
                                    {"action": "save", "title": "Pinned site", "url": pinned_url})
        self.assertEqual(code, 200)
        pinned_site = result["shortcut"]
        self.existing_bookmark_links(pinned_site["id"])
        redirect_decisions = []

        def allow_web_frame(scheme, host, port):
            allowed = self.server.websites.allows_frame(scheme, host, port)
            if port == other.server_port:
                redirect_decisions.append(allowed)
            return allowed

        def open_window():
            window = WorkspaceWindow(self.server.origin, self.server.token, self.app,
                                     allow_web_frame=allow_web_frame)
            self.addCleanup(sip.delete, window)
            window.show()
            window.load_workspace()
            return window

        window = open_window()

        def javascript(source):
            return run_javascript(window.web_view.page(), source)

        def wait_for(condition, message):
            deadline = monotonic() + 6
            while not condition():
                self.assertLess(monotonic(), deadline, message)
                QTest.qWait(20)

        def wait_js(source):
            wait_for(lambda: javascript(source), source)

        def site_frame(address):
            return next((frame for frame in window.web_view.page().mainFrame().children()
                         if frame.url().toString() == address), None)

        wait_js("document.querySelector('#workspace-sidebar-toggle')?.disabled === false")
        javascript("document.querySelector('#workspace-sidebar-toggle').click()")
        launch = "document.querySelector('#workspace-sidebar [data-panel=webViewer]')"
        wait_js(f"!!{launch}")
        javascript(f"{launch}.click()")
        viewer = "document.querySelector('.web-viewer')"
        toolbar = f"{viewer}.querySelector('.web-viewer-toolbar')"
        bookmark = f"{viewer}.querySelector('.web-viewer-bookmark')"
        bookmarks = f"{toolbar}.querySelector('.web-viewer-bookmarks')"
        menu = f"{viewer}.querySelector('.web-viewer-bookmarks-popover')"
        toggle = "document.querySelector('.web-viewer-toolbar-toggle')"
        wait_js(f"!!{viewer}")
        self.assertEqual(javascript(f"{viewer}.querySelectorAll('.web-viewer-toolbar').length"), 1)
        self.assertFalse(javascript(f"!!{viewer}.querySelector('select')"))
        self.assertFalse(javascript(f"!!{toolbar}.querySelector('a')"))
        wait_js(f"{toggle}?.getAttribute('aria-expanded') === 'true'")

        def click(control):
            x, y = javascript(f"""(() => {{
                const box = {control}.getBoundingClientRect();
                return [box.x + box.width / 2, box.y + box.height / 2];
            }})()""")
            QTest.mouseClick(window.web_view.focusProxy(), Qt.MouseButton.LeftButton, pos=QPoint(round(x), round(y)))

        click(bookmarks)
        wait_js(f"{menu}.matches(':popover-open') && {menu}.querySelector('button').textContent === 'Pinned site'")
        click(f"{menu}.querySelector('button')")
        wait_for(lambda: site_frame(pinned_url), "The bookmark did not load in the blank viewer.")
        wait_js(f"!{menu}.matches(':popover-open')")
        self.assertEqual(javascript("document.querySelectorAll('.web-viewer').length"), 1)

        def enter(address):
            javascript(f"""(() => {{
                const panel = {viewer};
                panel.querySelector('input').value = {json.dumps(address)};
                panel.querySelector('form').requestSubmit();
            }})()""")

        enter(blocked_url.replace("127.0.0.1", "example.test"))
        wait_js(f"{viewer}.querySelector('[role=status]').dataset.kind === 'error'")
        enter(url + "redirect")
        wait_js(f"{viewer}.querySelector('iframe')?.getAttribute('src') === {json.dumps(url + 'redirect')}")
        wait_for(lambda: bool(redirect_decisions), "The redirect never reached the Web Viewer navigation policy.")
        self.assertEqual(redirect_decisions, [False])
        self.assertFalse(unexpected.is_set(), "The frame followed a redirect to a port that was never approved.")
        enter(url)
        wait_for(lambda: site_frame(url), "The approved local site did not load.")
        wait_for(lambda: run_javascript(site_frame(url), "!!document.querySelector('form')"),
                 "The framed site did not render its form.")
        site_frame(url).runJavaScript("document.querySelector('form').requestSubmit()")
        wait_for(form_received.is_set, "The framed site could not submit its own form.")

        height = javascript(f"""(() => {{
            window.webViewerFixtureFrame = {viewer}.querySelector('iframe');
            return window.webViewerFixtureFrame.getBoundingClientRect().height;
        }})()""")
        click(toggle)
        wait_js(f"{toolbar}.hidden && {toggle}.getAttribute('aria-expanded') === 'false'")
        self.assertGreater(javascript(f"{viewer}.querySelector('iframe').getBoundingClientRect().height"), height)
        click(toggle)
        wait_js(f"!{toolbar}.hidden && {toggle}.getAttribute('aria-expanded') === 'true'")
        self.assertTrue(javascript(f"{viewer}.querySelector('iframe') === window.webViewerFixtureFrame"))

        frame_width = javascript("webViewerFixtureFrame.getBoundingClientRect().width")
        submitted_url = url + "search?q=fixture"
        wait_for(lambda: site_frame(submitted_url), "The submitted page did not load.")
        viewport_width = run_javascript(site_frame(submitted_url), "innerWidth")
        wheel_over(window, ".web-viewer iframe", 120)
        wait_js(f"{viewer}.closest('.panel-content-zoom').style.zoom === '1.1'")
        wait_for(lambda: run_javascript(site_frame(submitted_url), "innerWidth") < viewport_width,
                 "The embedded site did not reflow to the zoomed viewport.")
        self.assertAlmostEqual(javascript("webViewerFixtureFrame.getBoundingClientRect().width"), frame_width, delta=1)
        self.assertTrue(javascript(f"{viewer}.querySelector('iframe') === window.webViewerFixtureFrame"))
        run_javascript(site_frame(submitted_url), "document.body.style.minHeight = '2000px'")
        wheel_over(window, ".web-viewer iframe", -120, Qt.KeyboardModifier.NoModifier)
        wait_for(lambda: run_javascript(site_frame(submitted_url), "scrollY > 0"), "The site did not scroll normally.")

        javascript(f"{bookmark}.click()")
        wait_js(f"{viewer}.querySelector('dialog').open")
        javascript(f"""{viewer}.querySelector('dialog input').value = 'Fixture site';
            {viewer}.querySelector('dialog form').requestSubmit();""")
        wait_js(f"!{viewer}.querySelector('dialog').open && {bookmark}.getAttribute('aria-label') === 'Edit bookmark'")
        saved = self.request("GET", "/api/web-viewer")[1]["shortcuts"]
        self.assertEqual([(site["title"], site["url"]) for site in saved],
                         [("Pinned site", pinned_url), ("Fixture site", url)])
        javascript(f"{bookmark}.click()")
        wait_js(f"{viewer}.querySelector('dialog[open] h2')?.textContent === 'Edit bookmark'")
        self.assertEqual(javascript(f"{viewer}.querySelector('dialog input').value"), "Fixture site")
        javascript(f"{viewer}.querySelector('dialog').close()")

        click(bookmarks)
        wait_js(f"{menu}.matches(':popover-open') && {menu}.querySelectorAll('button').length === 2")
        self.assertAlmostEqual(javascript(f"{menu}.getBoundingClientRect().top"),
                               javascript(f"{bookmarks}.getBoundingClientRect().bottom") + 4, delta=1)
        click(f"{menu}.querySelector('button')")
        wait_for(lambda: site_frame(pinned_url), "The bookmark did not replace the site in the current viewer.")
        wait_js(f"!{menu}.matches(':popover-open')")
        javascript("document.querySelector('#open-navigation').click()")
        wait_js("!!document.querySelector('.navigation-catalog [data-module=webViewer]')")
        self.assertFalse(javascript("""!!document.querySelector('.navigation-catalog [data-module^="web-site-"]')"""))
        dock = "document.querySelector('#workspace-dock [aria-label=\"Open Pinned site\"]')"
        sidebar = f"""document.querySelector('#workspace-sidebar [data-panel="{pinned_site["id"]}"]')"""
        wait_js(f"!!{dock} && !!{sidebar}")
        self.assertEqual(javascript(f"{dock}.title"), "Pinned site")
        self.assertIn("Pinned site", javascript(f"{sidebar}.textContent"))
        for control in (dock, sidebar):
            javascript(f"{control}.click()")
        self.assertEqual(javascript("document.querySelectorAll('.web-viewer').length"), 1)
        javascript(f"{toggle}.click()")

        def resume_saved():
            resume = self.request("GET", "/api/workspaces")[1]["resume"] or {}
            return any(params.get("shortcut") == pinned_site["id"] and params.get("addressBarHidden") is True
                       and params.get("contentZoom") == 110
                       for params in (view.get("params", {}) for view in resume.get("views", {}).values()))

        wait_for(resume_saved, "The working layout did not retain the bookmark, address bar, and zoom settings.")
        window = open_window()
        wait_js(f"!!{dock}")
        wait_for(lambda: site_frame(pinned_url), "The Web Viewer did not resume with the working layout.")
        wait_js(f"{toolbar}.hidden && {toggle}.getAttribute('aria-expanded') === 'false'")
        wait_js(f"{viewer}.closest('.panel-content-zoom').style.zoom === '1.1'")
        javascript(f"""(() => {{
            const tab = {viewer}.closest('[role=tabpanel]').getAttribute('aria-labelledby');
            document.getElementById(tab).querySelector('[data-trellis-part=tab-close]').click();
        }})()""")
        wait_js(f"!{viewer}")
        javascript(f"{dock}.click()")
        wait_for(lambda: site_frame(pinned_url), "The existing Dock link did not open a new viewer.")
        self.assertEqual(javascript("document.querySelectorAll('.web-viewer').length"), 1)

        javascript("""{
            const fetchSite = window.fetch;
            window.fetch = (path, options) => {
                if (path === '/api/web-viewer' && JSON.parse(options?.body ?? '{}').action === 'open') {
                    return Promise.resolve(new Response(JSON.stringify({error: 'Fixture opening failure'}), {status: 503}));
                }
                return fetchSite(path, options);
            };
            document.querySelector('#workspace-sidebar-toggle').click();
        }""")
        wait_js(f"!!{launch}")
        javascript(f"{launch}.click()")
        blank = "[...document.querySelectorAll('.web-viewer')].find(panel => !panel.querySelector('iframe'))"
        wait_js(f"!!{blank}")
        javascript(f"({blank}).querySelector('.web-viewer-bookmark').click()")
        javascript(f"""(() => {{
            const dialog = ({blank}).querySelector('dialog');
            const [name, address] = dialog.querySelectorAll('input');
            name.value = 'Fixture failing site';
            address.value = {json.dumps(url + 'unavailable')};
            dialog.querySelector('form').requestSubmit();
        }})()""")
        wait_js(f"({blank}).querySelector('[role=status]').textContent === 'Fixture opening failure'")

    @unittest.skipIf(WorkspaceWindow is None, "Install the Monitor runtime to check the embedded window")
    def test_native_agent_skills_panel_opens_a_definition_in_the_right_pane(self):
        if not self.app.arguments():
            self.skipTest("Run this module separately to initialize WebEngine with a program name")
        for name in ("fixture-skill", "disabled-skill"):
            directory = self.root / ".agents" / "skills" / name
            directory.mkdir(parents=True)
            (directory / "SKILL.md").write_text(
                f"---\nname: {name}\ndescription: Fixture skill.\nlicense: MIT\n---\n\nUse the **fixture**. <img src=x>\n",
                encoding="utf-8")
        fixture = Path(__file__).with_name("fixtures") / "codex_app_server.py"
        codex = self.enterContext(CodexServer(("127.0.0.1", 0), self.root, [sys.executable, str(fixture.resolve())]))
        Thread(target=codex.serve_forever, kwargs={"poll_interval": .025}, daemon=True).start()
        self.addCleanup(codex.shutdown)
        self.enterContext(patch("voice_harness.codex_bridge.PORT", codex.server_port))
        self.enterContext(patch.object(self.server.codex.startup, "ensure", return_value={"ready": True}))
        window = WorkspaceWindow(self.server.origin, self.server.token, self.app)
        self.addCleanup(sip.delete, window)
        window.show()
        window.load_workspace()

        def javascript(source):
            return run_javascript(window.web_view.page(), source)

        def wait_for(source):
            deadline = monotonic() + 6
            while not javascript(source):
                self.assertLess(monotonic(), deadline, source)
                QTest.qWait(20)

        wait_for("document.querySelector('#workspace-sidebar-toggle')?.disabled === false")
        javascript("document.querySelector('#workspace-sidebar-toggle').click()")
        launcher = "[...document.querySelectorAll('#workspace-sidebar .launcher')]" \
                   ".find(button => button.lastChild.textContent === 'Agent Skills')"
        wait_for(f"Boolean({launcher})")
        javascript(f"{launcher}.click()")
        wait_for("document.querySelectorAll('.agent-skills-list button').length === 2")
        javascript("""const search = document.querySelector('.agent-skills input');
            search.value = 'disabled';
            search.dispatchEvent(new Event('input'));
            document.querySelector('.agent-skills-list button').click();""")
        wait_for("document.querySelector('.agent-skills-detail h3')?.textContent === 'Fixture skill display name'")
        self.assertTrue(javascript("""(() => {
            const list = document.querySelector('.agent-skills-list');
            const detail = document.querySelector('.agent-skills-detail');
            return list.children.length === 1 && list.querySelector('[aria-pressed=true]') !== null
              && list.getBoundingClientRect().right <= detail.getBoundingClientRect().left
              && detail.querySelector('pre').textContent.includes('license: MIT')
              && detail.querySelector('.message-markdown strong').textContent === 'fixture'
              && detail.querySelector('.message-markdown').textContent.includes('<img src=x>')
              && !detail.querySelector('img');
        })()"""))

    @unittest.skipUnless(shutil.which("git"), "Git is required for the code graph fixture.")
    @unittest.skipIf(WorkspaceWindow is None, "Install the Monitor runtime to check the embedded window")
    def test_native_code_graph_indexes_commit_and_reads_import_site(self):
        if not self.app.arguments():
            self.skipTest("Run this module separately to initialize WebEngine with a program name")
        git(self.root, "init", "-q")
        module = self.root / "src" / "voice_harness"
        module.mkdir(parents=True)
        caller = module / "call.py"
        caller.write_text("from .helper import reply\nreply()\n", encoding="utf-8")
        (module / "helper.py").write_text("def reply(): pass\n", encoding="utf-8")
        git(self.root, "add", "--", "src")
        git(self.root, "-c", "user.name=Graph Fixture", "-c", "user.email=graph@example.invalid",
            "-c", "core.hooksPath=" + str(self.root / "no-hooks"), "commit", "-qm", "Synthetic source")
        caller.write_text("raise RuntimeError('uncommitted source')\n", encoding="utf-8")
        self.assertEqual(self.request("GET", "/api/code-graph", auth=False)[0], 403)
        layout = {"schema": 1, "version": 1, "floating": [], "hidden": [],
                  "root": {"kind": "panel", "id": "graph", "views": ["graph-view"], "selected": "graph-view"},
                  "views": {"graph-view": {"type": "codeGraph"}}}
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

        wait_for("Boolean(document.querySelector('.code-graph-controls button[type=submit]'))")
        javascript("document.querySelector('.code-graph-controls button[type=submit]').click()")
        wait_for("!document.querySelector('.code-graph input[type=search]')?.disabled && "
                 "document.querySelector('.code-graph select')?.value?.length === 40")
        wait_for("""(() => {
            const canvas = document.querySelector('.code-graph canvas');
            const pixels = canvas.getContext('2d').getImageData(0, 0, canvas.width, canvas.height).data;
            return pixels.some((value, index) => index % 4 === 3 && value > 0);
        })()""")
        javascript("""document.querySelector('.code-graph input[type=search]').value = 'voice_harness.call';
                      document.querySelectorAll('.code-graph button[type=submit]')[1].click()""")
        wait_for("document.querySelector('.code-graph-items button')?.textContent === 'voice_harness.call'")
        javascript("document.querySelector('.code-graph-items button').click()")
        wait_for("Boolean(document.querySelector('.code-graph-items button[title=\"Show source locations\"]'))")
        javascript("document.querySelector('.code-graph-items button[title=\"Show source locations\"]').click()")
        wait_for("document.querySelector('.code-graph-items button')?.textContent.endsWith('call.py:1')")
        javascript("document.querySelector('.code-graph-items button').click()")
        wait_for("document.querySelector('.code-graph-source mark')?.textContent.includes('from .helper import reply')")
        self.assertEqual(javascript("document.querySelectorAll('.code-graph canvas').length"), 1)
        self.assertFalse(javascript("document.querySelector('.code-graph-source').textContent.includes('uncommitted')"))

    @unittest.skipIf(WorkspaceWindow is None, "Install the Monitor runtime to check the embedded window")
    def test_native_bases_edits_notes_and_layout_and_shows_saved_views(self):
        if not self.app.arguments():
            self.skipTest("Run this module separately to initialize WebEngine with a program name")
        endpoint = "/api/bases"
        command = {"action": "add-root", "directory": str(self.root)}
        self.assertEqual(self.request("PUT", endpoint, command, auth=False)[0], 403)
        code, result = self.request("PUT", endpoint, command)
        self.assertEqual(code, 200, result)
        vault = result["root"]
        (self.root / "Tasks.base").write_text(
            """filters: file.hasTag("active")
formulas: {heading: 'file.asLink(note.title)'}
views:
  - type: table
    name: Tasks
    cardSize: 250
    order: [file.name, note.score, file.backlinks]
  - type: table
    name: Groups
    order: [formula.heading, note.score]
    groupBy: {property: note.section, direction: ASC}
    summaries: {note.score: Sum}
  - type: list
    name: Covers
    image: note.cover
    order: []
  - type: map
    name: Map
    order: [file.name, note.section]
    coordinates: note.coordinates
    mapTiles: []
""",
            encoding="utf-8",
        )
        (self.root / "a.md").write_text(
            '---\nscore: 10\ntags: [active]\ntitle: First title\nsection: Reading\ncover: "[[Badge.png]]"\n'
            'coordinates: [52, 13]\n---\n'
            "# First note\n[[b]]", encoding="utf-8",
        )
        (self.root / "b.md").write_text(
            "---\nscore: 2\ntitle: Second title\nsection: Reading\n---\n# Second note\n#ACTIVE/review\n\n"
            "![[Tasks.base#Groups]]\n\n```base\nfilters: 'file.path == this.file.path'\n"
            "views: [{order: [file.name]}]\n```\n",
            encoding="utf-8",
        )
        (self.root / "c.md").write_text("---\nscore: 1\nsection: In review\n---\nA code span `#active`", encoding="utf-8")
        image = QImage(8, 8, QImage.Format.Format_RGB32)
        image.fill(0x447799)
        self.assertTrue(image.save(str(self.root / "Badge.png"), "PNG"))
        store = self.server.bases
        runner = BasesRunner(store, Harness(State(store.local), admission=Admission(available=lambda: 16 * 1024**3)))
        runner.start()
        try:
            deadline = monotonic() + 6
            while not store.status(vault)["roots"][0]["checked"]:
                self.assertLess(monotonic(), deadline)
                QTest.qWait(20)
        finally:
            runner.close()
            runner.thread.join(3)
        self.assertTrue(runner.stopped)
        self.assertEqual(self.request("PUT", endpoint, {"action": "open-note", "root": vault,
                                                        "path": "../outside.md"})[0], 409)
        self.assertEqual(self.request("PUT", endpoint, {"action": "cover", "root": vault,
                                                        "path": "../Badge.png"})[0], 409)
        self.assertEqual(self.request("PUT", endpoint, {"action": "cover", "root": vault,
                                                        "path": "Badge.png"}, auth=False)[0], 403)
        layout = {"schema": 1, "version": 1, "floating": [], "hidden": [],
                  "root": {"kind": "panel", "id": "bases", "views": ["base-view"], "selected": "base-view"},
                  "views": {"base-view": {"type": "bases"}}}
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

        wait_for("document.querySelector('.bases tbody td button')?.textContent === 'a.md'")
        self.assertEqual(javascript("document.querySelectorAll('.bases tbody tr').length"), 2)
        self.assertTrue(javascript("document.querySelector('.bases [role=status]').textContent.includes('saved index')"))
        javascript("document.querySelectorAll('.bases th button')[1].click()")
        wait_for("document.querySelector('.bases tbody td button')?.textContent === 'b.md'")
        self.assertEqual(javascript("document.querySelector('.bases tbody tr td:last-child').textContent"), "a.md")
        javascript("[...document.querySelectorAll('.bases-controls button')].find(button => button.textContent === 'Properties').click()")
        wait_for("Boolean(document.querySelector('.bases-property-list input[value=\"note.section\"]'))")
        javascript("document.querySelector('.bases-property-list input[value=\"note.section\"]').click()")
        wait_for("[...document.querySelectorAll('.bases th button')].some(button => button.textContent === 'section')")
        javascript("document.querySelector('.bases-property-menu').hidePopover()")
        javascript("""{
          const headers = document.querySelectorAll('.bases thead th');
          const transfer = new DataTransfer();
          headers[3].dispatchEvent(new DragEvent('dragstart', { bubbles: true, cancelable: true, dataTransfer: transfer }));
          const bounds = headers[1].getBoundingClientRect();
          headers[1].dispatchEvent(new DragEvent('dragover', { bubbles: true, cancelable: true, dataTransfer: transfer,
            clientX: bounds.left + 2 }));
          headers[1].dispatchEvent(new DragEvent('drop', { bubbles: true, cancelable: true, dataTransfer: transfer,
            clientX: bounds.left + 2 }));
          headers[3].dispatchEvent(new DragEvent('dragend', { bubbles: true, dataTransfer: transfer }));
        }""")
        wait_for("document.querySelectorAll('.bases thead th button')[1]?.textContent === 'section'")
        x, y = javascript("""(() => {
          const bounds = document.querySelector('.bases [aria-label="Resize section"]').getBoundingClientRect();
          return [bounds.left + bounds.width / 2, bounds.top + bounds.height / 2];
        })()""")
        browser = window.web_view.focusProxy()
        start = QPoint(round(x), round(y))
        end = start + QPoint(24, 0)
        QTest.mousePress(browser, Qt.MouseButton.LeftButton, pos=start)
        QTest.mouseMove(browser, end, 30)
        QTest.mouseRelease(browser, Qt.MouseButton.LeftButton, pos=end)
        wait_for("""document.querySelectorAll('.bases col')[1]?.style.width === '188px' &&
          ![...document.querySelectorAll('.bases-controls button')].find(button => button.textContent === 'Properties').disabled""")
        javascript("""document.querySelector('.bases [aria-label="Resize section"]').dispatchEvent(
          new KeyboardEvent('keydown', { bubbles: true, cancelable: true, key: 'ArrowRight' }))""")
        wait_for("""document.querySelectorAll('.bases col')[1]?.style.width === '200px' &&
          document.querySelector('.bases-save-status').textContent === 'Column layout saved' &&
          ![...document.querySelectorAll('.bases-controls button')].find(button => button.textContent === 'Properties').disabled""")
        javascript("""document.querySelector('.bases tbody tr td:nth-child(2)').dispatchEvent(
          new MouseEvent('dblclick', { bubbles: true }))""")
        wait_for("document.querySelector('.bases-cell-editor input')?.value === 'Reading'")
        javascript("""{
          const input = document.querySelector('.bases-cell-editor input');
          input.value = 'irv';
          input.dispatchEvent(new Event('input'));
        }""")
        wait_for("document.querySelector('.bases-suggestion')?.textContent === 'In review'")
        javascript("""{
          const input = document.querySelector('.bases-cell-editor input');
          input.dispatchEvent(new KeyboardEvent('keydown', { bubbles: true, cancelable: true, key: 'ArrowDown' }));
          input.dispatchEvent(new KeyboardEvent('keydown', { bubbles: true, cancelable: true, key: 'Enter' }));
          [...document.querySelectorAll('.bases-cell-editor button')].find(button => button.textContent === 'Save').click();
        }""")
        wait_for("document.querySelector('.bases tbody tr td:nth-child(2)')?.textContent === 'In review'")
        self.assertIn('section: "In review"', (self.root / "b.md").read_text(encoding="utf-8"))
        javascript("""document.querySelector('.bases tbody tr td:nth-child(2)').dispatchEvent(
          new MouseEvent('dblclick', { bubbles: true }))""")
        wait_for("document.querySelector('.bases-cell-editor input')?.value === 'In review'")
        javascript("""{
          document.querySelector('.bases-cell-editor input').value = 'Finished';
          [...document.querySelectorAll('.bases-cell-editor button')].find(button => button.textContent === 'Save').click();
        }""")
        wait_for("document.querySelector('.bases tbody tr td:nth-child(2)')?.textContent === 'Finished'")
        javascript("""document.activeElement.dispatchEvent(new KeyboardEvent('keydown', {
          key: 'z', ctrlKey: true, bubbles: true, cancelable: true
        }))""")
        wait_for("document.querySelector('.bases tbody tr td:nth-child(2)')?.textContent === 'In review'")
        javascript("""document.activeElement.dispatchEvent(new KeyboardEvent('keydown', {
          key: 'z', ctrlKey: true, shiftKey: true, bubbles: true, cancelable: true
        }))""")
        wait_for("document.querySelector('.bases tbody tr td:nth-child(2)')?.textContent === 'Finished'")
        javascript("""{
          window.originalBasesFetch = window.fetch;
          window.savedCell = document.querySelector('.bases tbody tr td:nth-child(2)');
          window.fetch = async (path, options) => {
            const response = await window.originalBasesFetch(path, options);
            if (path === '/api/bases' && JSON.parse(options.body).action === 'query') {
              const rows = await response.json();
              rows.rows[0].values[1] = 'In review';
              return new Response(JSON.stringify(rows));
            }
            return response;
          };
          [...document.querySelectorAll('.bases-controls button')]
            .find(button => button.textContent === 'Refresh view').click();
        }""")
        wait_for("!window.savedCell.isConnected")
        self.assertEqual(javascript("document.querySelector('.bases tbody tr td:nth-child(2)').textContent"), "Finished")
        javascript("""{
          window.fetch = window.originalBasesFetch;
          document.querySelector('.bases tbody tr td:nth-child(2)').dispatchEvent(
            new MouseEvent('dblclick', { bubbles: true }));
        }""")
        wait_for("document.querySelector('.bases-cell-editor input')?.value === 'Finished'")
        javascript("[...document.querySelectorAll('.bases-cell-editor button')].find(button => button.textContent === 'Cancel').click()")
        wait_for("!document.querySelector('.bases-cell-editor')")
        self.assertIn('section: "Finished"', (self.root / "b.md").read_text(encoding="utf-8"))
        self.assertEqual(javascript("document.querySelector('.bases tbody tr td:nth-child(2)').textContent"), "Finished")
        javascript("""{
          const cell = document.querySelector('.bases tbody tr td:nth-child(2)');
          cell.click();
          const clipboardData = new DataTransfer();
          clipboardData.setData('text/plain', 'Pasted');
          cell.dispatchEvent(new ClipboardEvent('paste', { bubbles: true, cancelable: true, clipboardData }));
        }""")
        wait_for("document.querySelector('.bases tbody tr td:nth-child(2)')?.textContent === 'Pasted'")
        javascript("""document.activeElement.dispatchEvent(new KeyboardEvent('keydown', {
          key: 'z', ctrlKey: true, bubbles: true, cancelable: true
        }))""")
        wait_for("document.querySelector('.bases tbody tr td:nth-child(2)')?.textContent === 'Finished'")
        javascript("""document.activeElement.dispatchEvent(new KeyboardEvent('keydown', {
          key: 'z', ctrlKey: true, bubbles: true, cancelable: true
        }))""")
        wait_for("document.querySelector('.bases tbody tr td:nth-child(2)')?.textContent === 'In review'")
        javascript("""document.activeElement.dispatchEvent(new KeyboardEvent('keydown', {
          key: 'z', ctrlKey: true, shiftKey: true, bubbles: true, cancelable: true
        }))""")
        wait_for("document.querySelector('.bases tbody tr td:nth-child(2)')?.textContent === 'Finished'")
        javascript("[...document.querySelectorAll('.bases-controls button')].find(button => button.textContent === 'Properties').click()")
        wait_for("document.querySelector('.bases-property-list input[value=\"note.section\"]')?.checked")
        javascript("document.querySelector('.bases-property-list input[value=\"note.section\"]').click()")
        wait_for("document.querySelectorAll('.bases th button').length === 3")
        javascript("document.querySelector('.bases-property-menu').hidePopover()")
        javascript("document.querySelector('.bases tbody td button').click()")
        wait_for("document.querySelector('.file-editor textarea')?.value.includes('# Second note')")
        javascript("""{
          const select = document.querySelectorAll('.bases select')[2];
          select.value = '1';
          select.dispatchEvent(new Event('change'));
        }""")
        wait_for("document.querySelector('.bases-group')?.textContent === 'Reading'")
        self.assertIn("Sum 12", javascript("document.querySelector('.bases-summary').textContent"))
        self.assertEqual(javascript("document.querySelector('.bases tbody td button').textContent"), "First title")
        javascript("""{
          const select = document.querySelectorAll('.bases select')[2];
          select.value = '2';
          select.dispatchEvent(new Event('change'));
        }""")
        wait_for("document.querySelector('.bases-items img')?.complete && document.querySelector('.bases-items img').naturalWidth > 0")
        javascript("""{
          const select = document.querySelectorAll('.bases select')[2];
          select.value = '3';
          select.dispatchEvent(new Event('change'));
        }""")
        wait_for("Boolean(document.querySelector('.bases-map-frame[data-state]'))")
        map_frame, = window.web_view.page().mainFrame().children()
        self.assertEqual(run_javascript(map_frame, """(() => {
          const pin = document.querySelector('.map-pin');
          return pin ? pin.title + ' (' + pin.dataset.coordinates + ')' :
            document.querySelector('#locations li')?.firstChild?.textContent.trim();
        })()"""), "a.md (52, 13)")
        csv = self.root / "fixture.csv"
        with patch("voice_harness.workspace_window.QFileDialog.getSaveFileName", return_value=(str(csv), "")) as picker:
            javascript("""[...document.querySelectorAll('.bases-controls button')]
              .find(button => button.textContent === 'Results').click()""")
            javascript("""[...document.querySelectorAll('.bases-results-menu button')]
              .find(button => button.textContent === 'Export CSV').click()""")
            deadline = monotonic() + 8
            while not csv.exists() or "a.md,Reading" not in csv.read_text(encoding="utf-8"):
                self.assertLess(monotonic(), deadline)
                QTest.qWait(20)
            picker.assert_called_once()
        javascript("""[...document.querySelectorAll('.bases-controls button')]
          .find(button => button.textContent === 'View settings').click()""")
        wait_for("Boolean(document.querySelector('.bases-dialog[open]'))")
        self.assertTrue(javascript("""(() => {
          const dialog = document.querySelector('.bases-dialog');
          const name = [...dialog.querySelectorAll('label')]
            .find(label => label.firstChild.textContent === 'View name').querySelector('input');
          const layout = dialog.querySelector('select');
          name.value = 'Draft view';
          layout.value = 'list';
          layout.dispatchEvent(new Event('change'));
          return name.isConnected && name.value === 'Draft view';
        })()"""))
        javascript("""[...document.querySelectorAll('.bases-dialog button')]
          .find(button => button.textContent === 'Close').click()""")
        javascript("document.querySelector('.file-editor [aria-label=\"Rendered preview\"]').click()")
        wait_for("document.querySelectorAll('.file-editor-base .bases tbody').length === 2")
        self.assertIn("b.md", javascript("document.querySelectorAll('.file-editor-base')[1].textContent"))

    @unittest.skipIf(WorkspaceWindow is None, "Install the Monitor runtime to check the embedded window")
    def test_native_bases_renders_formula_values_and_opens_linked_blocks(self):
        if not self.app.arguments():
            self.skipTest("Run this module separately to initialize WebEngine with a program name")
        endpoint = "/api/bases"
        code, result = self.request("PUT", endpoint, {"action": "add-root", "directory": str(self.root)})
        self.assertEqual(code, 200, result)
        vault = result["root"]
        (self.root / "Tasks.base").write_text(json.dumps({
            "filters": 'file.basename == "entry"',
            "formulas": {
                "status": "lead.asFile().properties.status",
                "markup": 'html("<strong>Safe</strong><script>hidden</script>")',
                "badge": 'icon("arrow-right")',
                "cover": 'image("[[Badge.png]]")',
                "attachment": 'link("Plan + draft.pdf")',
            },
            "views": [{"order": ["file.name", "note.lead", "formula.status", "formula.markup",
                                  "formula.badge", "formula.cover", "formula.attachment"]}],
        }), encoding="utf-8")
        (self.root / "entry.md").write_text('---\nlead: "[[Team#^block|Lead]]"\n---\n', encoding="utf-8")
        (self.root / "Team.md").write_text("---\nstatus: Active\n---\n# Team\n\nIntro\n\n- ^item\n- Keep me\n\nLinked details ^block\n",
                                           encoding="utf-8")
        (self.root / "Plan + draft.pdf").write_bytes(b"fixture")
        image = QImage(8, 8, QImage.Format.Format_RGB32)
        image.fill(0x447799)
        self.assertTrue(image.save(str(self.root / "Badge.png"), "PNG"))
        store = self.server.bases
        runner = BasesRunner(store, Harness(State(store.local), admission=Admission(available=lambda: 16 * 1024**3)))
        runner.start()
        try:
            deadline = monotonic() + 6
            while not store.status(vault)["roots"][0]["checked"]:
                self.assertLess(monotonic(), deadline)
                QTest.qWait(20)
        finally:
            runner.close()
            runner.thread.join(3)
        layout = {"schema": 1, "version": 1, "floating": [], "hidden": [],
                  "root": {"kind": "panel", "id": "bases", "views": ["base-view"], "selected": "base-view"},
                  "views": {"base-view": {"type": "bases"}}}
        self.assertEqual(self.request("PUT", "/api/workspaces", {"revision": 0, "layout": layout})[0], 200)
        window = WorkspaceWindow(self.server.origin, self.server.token, self.app, bases=store)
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

        wait_for("document.querySelector('.bases tbody td:nth-child(3)')?.textContent === 'Active'")
        self.assertEqual(javascript("document.querySelector('.bases tbody strong')?.textContent"), "Safe")
        self.assertFalse(javascript("document.querySelector('.bases tbody')?.textContent.includes('hidden')"))
        wait_for("document.querySelector('.bases-formula-icon use')?.getBBox().width > 0")
        wait_for("document.querySelector('.bases-formula-image')?.naturalWidth > 0")
        javascript("""{
          const open = window.open;
          window.open = url => { window.fixtureAttachment = url; };
          document.querySelector('.bases tbody button[title="Plan + draft.pdf"]').click();
          window.open = open;
        }""")
        native_url = javascript("window.fixtureAttachment")
        self.assertIn("Plan%20%2B%20draft.pdf", native_url)
        path = QUrlQuery(QUrl("http://127.0.0.1" + native_url)).queryItemValue(
            "path", QUrl.ComponentFormattingOption.FullyDecoded)
        self.assertEqual(path, "Plan + draft.pdf")
        javascript("document.querySelector('.bases tbody button[title=\"Team.md#^block\"]').focus()")
        wait_for("document.querySelector('.bases-note-preview:popover-open')?.textContent.includes('Linked details')")
        javascript("document.querySelector('.bases tbody button[title=\"Team.md#^block\"]').click()")
        wait_for("""document.querySelector('.file-editor [data-block="block"][tabindex="-1"]')?.textContent === 'Linked details'""")
        self.assertTrue(javascript("""Boolean(document.querySelector('.file-editor li[data-block="item"]'))"""))

    def test_task_inbox_and_managed_documents_use_local_workspace_contract(self):
        endpoint = "/api/tasks"
        self.assertEqual(self.request("GET", endpoint, auth=False)[0], 403)
        self.assertEqual(self.request("PUT", endpoint, {"action": "open-inbox"}, auth=False)[0], 403)
        code, inbox = self.request("PUT", endpoint, {"action": "open-inbox"})
        self.assertEqual(code, 200, inbox)
        self.assertEqual(inbox["name"], "inbox.md")
        edit = {"action": "save", "document": inbox["document"], "revision": inbox["revision"],
                "text": "Record a reconnect idea.\n\nPrepare a report."}
        self.assertEqual(self.request("PUT", "/api/editor", edit)[0], 200)
        self.assertEqual(self.request("PUT", endpoint, {"action": "process-inbox"}), (200, {"added": 2}))
        self.assertEqual(self.server.tasks.inbox.read_bytes(), b"")
        self.assertEqual(self.request("PUT", endpoint, {"action": "process-inbox"}), (200, {"added": 0}))
        first, second = self.request("GET", endpoint)[1]["tasks"]
        self.assertNotIn("source", first)
        code, _ = self.request("PUT", endpoint, {"action": "dependency", "id": second["id"],
                               "revision": second["revision"], "dependency": first["id"], "add": True})
        self.assertEqual(code, 200)
        code, document = self.request("PUT", endpoint, {"action": "open-task", "id": second["id"]})
        self.assertEqual(code, 200, document)
        self.assertTrue(document["readOnly"])
        self.assertIn(f"{first['id']}.md", document["text"])
        self.assertEqual(self.request("PUT", "/api/editor", {"action": "save", "document": document["document"],
            "revision": document["revision"], "text": "An untracked edit"})[0], 409)
        fresh = self.launch()
        self.server = fresh
        self.assertEqual(len(self.request("GET", endpoint)[1]["tasks"]), 2)

    def test_process_inbox_reports_saved_count_when_markdown_publication_fails(self):
        endpoint = "/api/tasks"
        self.request("PUT", endpoint, {"action": "open-inbox"})
        self.server.tasks.inbox.write_text("Capture this once", encoding="utf-8")
        with patch("voice_harness.workspace_app.publish_documents", side_effect=OSError("Fixture output error")):
            code, result = self.request("PUT", endpoint, {"action": "process-inbox"})
        self.assertEqual((code, result["added"]), (200, 1))
        self.assertIn("Markdown", result["warning"])
        self.assertEqual(self.server.tasks.inbox.read_bytes(), b"")
        self.assertEqual(self.request("PUT", endpoint, {"action": "process-inbox"}), (200, {"added": 0}))
        self.assertEqual(len(self.request("GET", endpoint)[1]["tasks"]), 1)

    def test_hannah_tasks_workspace_uses_operator_auth_and_an_independent_list(self):
        endpoint = "/api/hannah-tasks"
        request = {"action": "add", "title": "Bring a spare cable", "requestId": "a" * 32}
        self.assertEqual(self.request("GET", endpoint, auth=False)[0], 403)
        self.assertEqual(self.request("PUT", endpoint, request, auth=False)[0], 403)
        status, result = self.request("PUT", endpoint, request)
        self.assertEqual(status, 200)
        self.assertEqual(self.request("GET", endpoint)[1]["groups"]["No date"], [result["task"]])
        self.assertEqual(self.request("GET", "/api/tasks")[1]["tasks"], [])
        self.assertIn("hannahTasks", [panel["id"] for panel in self.request("GET", "/api/module-catalog")[1]])

    @unittest.skipIf(WorkspaceWindow is None, "Install the Monitor runtime to check the embedded window")
    def test_native_hannah_tasks_displays_literal_text_and_marks_done(self):
        if not self.app.arguments():
            self.skipTest("Run this module separately to initialize WebEngine with a program name")
        title = 'Check <img src=x onerror="alert(1)"> cable'
        self.server.hannah_tasks.change({"action": "add", "title": title, "requestId": "d" * 32}, source="Hannah")
        layout = {"schema": 1, "version": 1, "floating": [], "hidden": [],
                  "root": {"kind": "panel", "id": "planning", "views": ["hannah"], "selected": "hannah"},
                  "views": {"hannah": {"type": "hannahTasks"}}}
        self.assertEqual(self.request("PUT", "/api/workspaces", {"revision": 0, "layout": layout})[0], 200)
        window = WorkspaceWindow(self.server.origin, self.server.token, self.app, explorer=self.server.explorer)
        self.addCleanup(sip.delete, window)
        window.show()
        window.load_workspace()
        page = window.web_view.page()

        def wait_for(source):
            deadline = monotonic() + 8
            while not run_javascript(page, source):
                self.assertLess(monotonic(), deadline, source)
                QTest.qWait(20)

        wait_for(f"document.querySelector('.hannah-task-copy strong')?.textContent === {json.dumps(title)}")
        self.assertEqual(run_javascript(page, "document.querySelectorAll('.hannah-task-list img').length"), 0)
        run_javascript(page, "document.querySelector('.hannah-task-list button[aria-label^=Done]').click()")
        wait_for("!!document.querySelector('.hannah-task-list button[aria-label^=Reopen]')")
        self.assertTrue(self.server.hannah_tasks.snapshot()["groups"]["Done"][0]["done"])

    @unittest.skipIf(WorkspaceWindow is None, "Install the Monitor runtime to check the embedded window")
    def test_native_planning_workspace_opens_inbox_tasks_subtasks_and_progress(self):
        if not self.app.arguments():
            self.skipTest("Run this module separately to initialize WebEngine with a program name")
        layout = {"schema": 1, "version": 1, "floating": [], "hidden": [],
                  "root": {"kind": "panel", "id": "planning", "views": ["inbox", "tasks"], "selected": "tasks"},
                  "views": {"inbox": {"type": "taskInbox"}, "tasks": {"type": "tasks"}}}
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

        def click(label, selector="button"):
            return javascript(f"[...document.querySelectorAll({json.dumps(selector)})]"
                              f".find(button => button.textContent.trim() === {json.dumps(label)})?.click()")

        wait_for("!!document.querySelector('.task-panel')")
        click("Open inbox")
        inbox = '.file-editor-source[aria-label="Edit inbox.md"]'
        wait_for(f"!!document.querySelector({json.dumps(inbox)})")

        def write_inbox(text):
            javascript(f"""(() => {{ const editor = document.querySelector({json.dumps(inbox)});
                editor.value = {json.dumps(text)}; editor.dispatchEvent(new Event('input')); }})()""")
            wait_for("document.querySelector('.file-editor-status')?.textContent === 'Saved'")
            self.assertEqual(self.server.tasks.inbox.read_text("utf-8"), text)

        write_inbox("Investigate reconnect")
        javascript("""{
            const send = window.fetch;
            window.fetch = (url, options) => {
                if (url !== '/api/editor' || JSON.parse(options?.body ?? '{}').action !== 'read')
                    return send(url, options);
                window.fetch = send;
                return new Promise(resolve => {
                    window.releaseInboxRead = () => resolve({ ok: true, json() {
                        window.staleInboxReadDelivered = true;
                        return { text: 'Intermediate inbox edit', revision: 'intermediate-revision' };
                    } });
                });
            };
        }""")
        wait_for("!!window.releaseInboxRead")
        write_inbox("Intermediate inbox edit")
        write_inbox("Investigate reconnect")
        javascript("window.releaseInboxRead()")
        wait_for("window.staleInboxReadDelivered === true")
        self.assertEqual(javascript(f"document.querySelector({json.dumps(inbox)}).value"), "Investigate reconnect")

        click("Tasks")
        click("Process inbox", ".task-toolbar button")
        wait_for("document.querySelector('.task-title')?.textContent === 'Investigate reconnect'")
        wait_for(f"document.querySelector({json.dumps(inbox)})?.value === ''")
        self.assertEqual(self.server.tasks.inbox.read_bytes(), b"")

        click("Add task", ".task-toolbar button")
        wait_for("!!document.querySelector('dialog[open][aria-label=\"Add task\"]')")
        javascript("document.querySelector('dialog[open] input').value = 'Manual fixture task';"
                   "document.querySelector('dialog[open] form').requestSubmit()")
        wait_for("document.querySelector('.task-detail-heading h3')?.textContent === 'Manual fixture task'")
        click("Delete task", ".task-actions button")
        wait_for("!!document.querySelector('dialog[open][aria-label=\"Delete task\"]')")
        click("Cancel", "dialog[open] button")
        self.assertEqual(javascript("document.querySelector('.task-detail-heading h3').textContent"), "Manual fixture task")
        click("Delete task", ".task-actions button")
        click("Delete task", "dialog[open] button")
        wait_for("!document.querySelector('.task-detail-heading') && document.querySelectorAll('.task-title').length === 1")

        click("Investigate reconnect", ".task-title")
        wait_for("document.querySelector('.task-detail-heading h3')?.textContent === 'Investigate reconnect'")
        click("Add subtask", ".task-actions button")
        javascript("document.querySelector('dialog[open] input').value = 'Measure startup';"
                   "document.querySelector('dialog[open] form').requestSubmit()")
        wait_for("document.querySelector('.task-links button')?.textContent === 'Measure startup'")
        click("Measure startup", ".task-links button")
        wait_for("document.querySelector('.task-detail-heading h3')?.textContent === 'Measure startup'")
        click("Add note", ".task-actions button")
        javascript("document.querySelector('dialog[open] textarea').value = 'Fixture progress';"
                   "document.querySelector('dialog[open] form').requestSubmit()")
        wait_for("document.querySelector('.task-details')?.textContent.includes('Fixture progress')")
        with patch.object(self.server.tasks, "snapshot", side_effect=OSError("Fixture read error")):
            click("Refresh", ".task-toolbar button")
            wait_for("document.querySelector('.task-panel > [role=status]')?.textContent.includes('unavailable')")
        click("Refresh", ".task-toolbar button")
        wait_for("!document.querySelector('.task-panel > [role=status]')?.textContent.includes('unavailable')")
        click("Open Markdown", ".task-actions button")
        wait_for("[...document.querySelectorAll('.file-editor-preview')].some(item => "
                 "item.textContent.includes('Fixture progress'))")
        offer = {"kind": "completion", "model": "Office fixture", "backend": "cpu",
                 "preset": "", "voice_version": ""}
        self.monitor.operator = {"session": {"controls": {}}, "completion": {
            "network_models": [{"offer": offer, "locations": ["Office PC"]}],
        }}
        click("Task Settings", ".task-toolbar button")
        model = "document.querySelector('.task-settings fieldset > label select')"
        wait_for(f"{model}?.textContent.includes('Office PC')")
        start = str(self.root / "Old + Folder")
        javascript(f"document.querySelector('.task-settings-path input').value = {json.dumps(start)};"
                   f"{model}.selectedIndex = 1")
        def open_picker(index):
            browser = window.web_view.focusProxy() or window.web_view
            browser.setFocus()
            picker = f"document.querySelectorAll('.task-settings-path button')[{index}]"
            javascript(f"{picker}.focus()")
            wait_for(f"document.activeElement === {picker}")
            QTest.keyClick(browser, Qt.Key.Key_Space)

        repository, config = str(self.root / "Approved repo"), str(self.root / "Office review.json")
        with patch("PyQt6.QtWidgets.QFileDialog.getExistingDirectory", return_value=repository) as folder:
            open_picker(0)
            wait_for(f"document.querySelector('.task-settings-path input').value === {json.dumps(repository)}")
            self.assertEqual(folder.call_args.args[2], start)
        with patch("PyQt6.QtWidgets.QFileDialog.getOpenFileName", return_value=(config, "")):
            open_picker(1)
            wait_for(f"document.querySelectorAll('.task-settings-path input')[1].value === {json.dumps(config)}")
        self.assertEqual(self.request("GET", "/api/tasks")[1]["rules"]["repository"], "")
        self.monitor.operator["completion"]["network_models"] = []
        wait_for(f"{model}.selectedOptions[0].text.includes('unavailable')")
        javascript("document.querySelector('.task-settings').requestSubmit()")
        wait_for("document.querySelector('.task-settings > [role=status]').textContent === 'Task settings saved.'")
        rules = self.request("GET", "/api/tasks")[1]["rules"]
        self.assertEqual((rules["model"], rules["repository"], rules["officeConfig"]), (offer, repository, config))

        wait_for("!!document.querySelector('.task-prompt-editor textarea[aria-label=\"Edit task-planning.md\"]')")
        alternative = self.root / "var" / "tasks" / "prompts" / "alternate.md"
        original = "---\nkind: prompt\nscope: task-manager\n---\n# Alternate planner\n"
        alternative.write_text(original, "utf-8")
        click("Refresh prompt files", ".task-prompt-actions button")
        wait_for("!!document.querySelector('.task-prompt-actions option[value=\"alternate.md\"]')")
        javascript("""(() => {
            const picker = document.querySelector('.task-prompt-actions select');
            picker.value = 'alternate.md';
            picker.dispatchEvent(new Event('change'));
        })()""")
        wait_for("!!document.querySelector('.task-prompt-editor textarea[aria-label=\"Edit alternate.md\"]')")
        toggle = '.task-prompt-editor button[aria-label="Rendered preview"]'
        javascript(f"document.querySelector({json.dumps(toggle)}).click()")
        wait_for("document.querySelector('.task-prompt-editor .file-editor-preview h1')?.textContent === 'Alternate planner'")
        javascript(f"document.querySelector({json.dumps(toggle)}).click()")
        changed = original + "An edited task-specific instruction.\n"
        javascript(f"""(() => {{
            const editor = document.querySelector('.task-prompt-editor textarea');
            editor.value = {json.dumps(changed)};
            editor.dispatchEvent(new Event('input'));
        }})()""")
        wait_for("document.querySelector('.task-prompt-editor .file-editor-status')?.textContent === 'Saved'")
        self.assertEqual(alternative.read_text("utf-8"), changed)
        endpoint = "/api/tasks"
        self.assertEqual(self.request("PUT", endpoint, {"action": "prompt-list"})[1]["active"], "task-planning.md")
        click("Use this prompt", ".task-prompt-actions button")
        wait_for("document.querySelector('.task-prompt-settings')?.textContent.includes('Prompt activated for future planning jobs.')")
        self.assertEqual(self.request("PUT", endpoint, {"action": "prompt-list"})[1]["active"], alternative.name)

    def test_file_explorer_discovers_one_folder_under_the_selected_root(self):
        project = self.root / "project"
        project.mkdir()
        (project / "nested").mkdir()
        (project / "alpha.txt").touch()
        (project / "Zebra.txt").touch()
        (project / "nested" / "hidden-at-this-level.txt").touch()
        self.assertEqual(self.request("GET", "/api/explorer", auth=False)[0], 403)
        code, root = self.request("GET", "/api/explorer")
        self.assertEqual(code, 200)
        self.assertEqual(root["tree"]["path"], [])
        entry = {"root": root["root"], "action": "select", "path": ["project"]}
        self.assertEqual(self.request("PUT", "/api/explorer", entry, auth=False)[0], 403)
        code, result = self.request("PUT", "/api/explorer", entry)
        self.assertEqual(code, 200)
        self.assertEqual(result["path"], ["project"])
        self.assertTrue(result["checking"])
        while result["checking"]:
            code, result = self.request("PUT", "/api/explorer", {
                "action": "wait", "revision": result["revision"],
            })
            self.assertEqual(code, 200)
        self.assertEqual(result["files"], ["alpha.txt", "Zebra.txt"])
        for path in ([".."], [str(project)], ["project/nested"]):
            self.assertEqual(self.request("PUT", "/api/explorer", {**entry, "path": path})[0], 409)
        with self.assertRaises(VoiceError):
            self.server.explorer.file({"root": root["root"], "path": ["project", "missing"]})
        self.server.explorer.select_root(project)
        self.assertEqual(self.request("PUT", "/api/explorer", entry)[0], 409)

    def test_file_explorer_creates_exact_names_only_in_the_selected_folder(self):
        project = self.root / "project"
        project.mkdir()
        (project / "existing.md").write_bytes(b"keep this")
        (project / "existing-folder").mkdir()
        root = self.server.explorer.selection[0]
        selection = {"root": root, "view": "explorer", "path": ["project"]}
        self.assertEqual(self.request("PUT", "/api/explorer", {**selection, "action": "select"})[0], 200)
        create = {**selection, "action": "createFile"}
        self.assertEqual(self.request("PUT", "/api/explorer", {**create, "name": "hello.md"}, auth=False)[0], 403)
        for name in ("hello.md", "youm.csv", "notes", "Meeting Notes.v2.md"):
            self.assertEqual(self.request("PUT", "/api/explorer", {**create, "name": name}), (200, {"created": name}))
            self.assertEqual((project / name).read_bytes(), b"")
        for name in ("", "..", "../escape.md", "nested\\escape.md", "alt:stream", "trailing. ",
                     "NUL.txt", "COM¹", "control\t.txt", "existing.md", "existing-folder"):
            self.assertEqual(self.request("PUT", "/api/explorer", {**create, "name": name})[0], 409, name)
        self.assertEqual((project / "existing.md").read_bytes(), b"keep this")
        self.assertEqual(self.request("PUT", "/api/explorer", {**create, "path": [], "name": "misplaced.md"})[0], 409)
        self.server.explorer.select_root(project)
        self.assertEqual(self.request("PUT", "/api/explorer", {**create, "name": "stale.md"})[0], 409)
        self.assertEqual(sorted(path.name for path in project.iterdir()),
                         ["Meeting Notes.v2.md", "existing-folder", "existing.md", "hello.md", "notes", "youm.csv"])

    def test_file_editor_saves_within_its_opened_root_and_detects_conflicts(self):
        project = self.root / "project"
        project.mkdir()
        note = project / "note.md"
        note.write_bytes(b"\xef\xbb\xbf# First\r\n")
        (project / "other.pdf").touch()
        self.server.explorer.select_root(project)
        root = self.server.explorer.selection[0]
        open_note = {"action": "open", "entry": {"root": root, "path": ["note.md"]}}
        self.assertEqual(self.request("PUT", "/api/editor", open_note, auth=False)[0], 403)
        for path in (["..", "note.md"], ["other.pdf"]):
            entry = {"root": root, "path": path}
            self.assertEqual(self.request("PUT", "/api/editor", {"action": "open", "entry": entry})[0], 409)
        status, opened = self.request("PUT", "/api/editor", open_note)
        self.assertEqual(status, 200)
        self.assertEqual((opened["kind"], opened["text"]), ("markdown", "# First\n"))
        self.server.explorer.select_root(self.root)
        self.assertEqual(self.request("PUT", "/api/editor", open_note)[0], 409)
        save = {"action": "save", "document": opened["document"], "revision": opened["revision"],
                "text": "# Second\n"}
        status, saved = self.request("PUT", "/api/editor", save)
        self.assertEqual(status, 200)
        self.assertEqual(note.read_bytes(), b"\xef\xbb\xbf# Second\r\n")
        self.assertEqual(self.request("PUT", "/api/editor", save), (200, saved))
        note.write_bytes(b"External edit\n")
        status, conflict = self.request("PUT", "/api/editor", {**save, "revision": saved["revision"], "text": "Draft"})
        self.assertEqual((status, conflict["code"]), (409, "file-changed"))
        self.assertEqual(note.read_bytes(), b"External edit\n")

    def test_file_editor_serializes_writes_across_monitor_instances(self):
        project = self.root / "project"
        project.mkdir()
        note = project / "note.md"
        note.write_text("Original", encoding="utf-8")
        explorer = self.server.explorer
        explorer.select_root(project)
        opening = {"action": "open", "entry": {"root": explorer.selection[0], "path": ["note.md"]}}
        first = self.server.documents
        second = WorkspaceDocuments(explorer)
        one, two = first.change(opening), second.change(opening)
        writing, release = Event(), Event()

        def held_replace(*args):
            writing.set()
            self.assertTrue(release.wait(2))
            return replace_document(*args)

        def save(editor, opened, text):
            return editor.change({"action": "save", "document": opened["document"],
                                  "revision": opened["revision"], "text": text})

        with patch("voice_harness.workspace_documents.replace_document", side_effect=held_replace), ThreadPoolExecutor(1) as pool:
            write = pool.submit(save, first, one, "First draft")
            try:
                self.assertTrue(writing.wait(2))
                with self.assertRaisesRegex(VoiceError, "Another operation"):
                    save(second, two, "Second draft")
            finally:
                release.set()
            write.result(2)
        with self.assertRaises(DocumentChanged):
            save(second, two, "Second draft")
        self.assertEqual(note.read_text(encoding="utf-8"), "First draft")

    def test_file_editor_resolves_relative_links_and_returns_viewer_routes(self):
        project = self.root / "project"
        nested = project / "nested"
        nested.mkdir(parents=True)
        (nested / "start.md").write_text("# Start", encoding="utf-8")
        (project / "guide note.md").write_text("# Target", encoding="utf-8")
        (project / "notes.txt").write_text("Notes", encoding="utf-8")
        (project / "report.pdf").touch()
        (self.root / "outside.txt").touch()
        self.server.explorer.select_root(project)
        root = self.server.explorer.selection[0]
        code, source = self.request("PUT", "/api/editor", {
            "action": "open", "entry": {"root": root, "path": ["nested", "start.md"]},
        })
        self.assertEqual(code, 200)
        direct = self.request("PUT", "/api/editor", {
            "action": "open", "entry": {"root": root, "path": ["guide note.md"]},
        })[1]
        self.server.explorer.select_root(nested)

        def follow(destination):
            return self.request("PUT", "/api/editor", {
                "action": "follow", "document": source["document"], "destination": destination,
            })

        code, note = follow("../guide%20note.md#target")
        self.assertEqual(code, 200)
        self.assertEqual(note, {**direct, "route": "editor", "fragment": "target"})
        self.assertEqual(follow("../notes.txt")[1]["text"], "Notes")
        self.assertEqual(follow("#start"), (200, {"route": "anchor", "fragment": "start"}))
        self.assertEqual(follow("https://example.test/read#top"),
                         (200, {"route": "web", "url": "https://example.test/read#top"}))
        code, pdf = follow("../report.pdf")
        self.assertEqual(code, 200)
        self.assertEqual((pdf["route"], pdf["extension"], pdf["name"]), ("document", ".pdf", "report.pdf"))
        self.assertEqual(self.request("PUT", "/api/editor", {"action": "read", "document": pdf["document"]})[0], 409)
        for target in ("../../outside.txt", "../%2e%2e/outside.txt", "/notes.txt", "../missing.txt",
                       "file:///C:/test.md", "//example.test/note.md", "javascript:alert(1)"):
            self.assertEqual(follow(target)[0], 409, target)

    @unittest.skipIf(WorkspaceWindow is None, "Install the Monitor runtime to check the embedded window")
    def test_native_file_explorer_navigates_stacked_panes_and_opens_local_files(self):
        if not self.app.arguments():
            self.skipTest("Run this module separately to initialize WebEngine with a program name")
        project = self.root / "Project"
        project.mkdir()
        (project / "Nested").mkdir()
        (project / "draft + 50%.pdf").touch()
        (project / "README").touch()
        chosen = Path(self.enterContext(TemporaryDirectory()))
        (chosen / "chosen.txt").touch()
        change = self.server.explorer.change
        open_attempts = []
        wait_revisions = []

        def interrupted_watch(data):
            if data["action"] == "open":
                open_attempts.append(data)
                if len(open_attempts) == 1:
                    raise VoiceError("Temporary explorer open error.")
            if data["action"] == "wait":
                wait_revisions.append(data["revision"])
                if len(wait_revisions) == 1:
                    raise VoiceError("Temporary explorer watch error.")
            return change(data)

        self.enterContext(patch.object(self.server.explorer, "change", side_effect=interrupted_watch))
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

        notice = "document.querySelector('.explorer-toolbar p')?.textContent"
        wait_for(f"{notice} === 'Temporary explorer open error.'")
        wait_for(f"{notice} === 'Temporary explorer watch error.'")
        wait_for("[...document.querySelectorAll('.explorer-tree button')].some(button => button.textContent === 'Project')")
        self.assertEqual(wait_revisions[:2], [wait_revisions[0]] * 2)
        wait_for("""[...document.querySelectorAll('.explorer-folder')].some(row =>
            row.querySelector('.explorer-name').textContent === 'Project' &&
            row.querySelector('.explorer-count').textContent === '2' &&
            !row.querySelector('.explorer-count').hidden &&
            row.querySelector('.explorer-name').getAttribute('aria-current') === 'false')""")
        self.assertTrue(javascript("""(() => {
            const [folders, files] = document.querySelectorAll('.explorer-pane');
            return folders.getBoundingClientRect().bottom < files.getBoundingClientRect().top;
        })()"""))
        javascript("[...document.querySelectorAll('.explorer-tree .explorer-name')]"
                   ".find(button => button.textContent === 'Project').click()")
        wait_for("document.querySelector('.explorer-files button')?.title === 'draft + 50%.pdf'")
        self.assertTrue(javascript("""(() => {
            const file = document.querySelector('.explorer-file');
            const folder = document.querySelector('.explorer-name[aria-current=true]').parentElement;
            return document.querySelector('.explorer-location').textContent === 'Project'
                && folder.querySelector('.explorer-count').textContent === '2'
                && !!folder.querySelector('.explorer-icon-folder')
                && !!file.querySelector('.explorer-icon-file')
                && file.querySelector('.explorer-name').textContent === 'draft + 50%'
                && file.querySelector('.explorer-extension').textContent === 'PDF'
                && document.querySelector('.explorer-file[title=README] .explorer-name').textContent === 'README'
                && document.querySelector('.explorer-file[title=README] .explorer-extension').textContent === '';
        })()"""))
        javascript("document.querySelector('.explorer-file').click()")
        self.assertTrue(javascript("document.querySelector('.explorer-file').getAttribute('aria-current') === 'true'"))
        self.assertNotIn("draft + 50%.pdf", javascript("document.querySelector('.explorer-tree').textContent"))
        javascript("""document.querySelector('[aria-label="Toggle folders in Project"]').click()""")
        wait_for("[...document.querySelectorAll('.explorer-tree button')].some(button => button.textContent === 'Nested')")
        wait_for("""document.querySelector('[aria-label="Toggle folders in Nested"]').dataset.children === 'leaf'""")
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
            self.assertTrue(javascript(f"!!document.elementFromPoint({point.x()}, {point.y()})?.closest('.explorer-files button')"))
            javascript("document.querySelector('.explorer-files button').focus()")
            QTest.keyClick(browser, Qt.Key.Key_Return)
            deadline = monotonic() + 3
            while not open_url.called and monotonic() < deadline:
                QTest.qWait(20)
            self.assertEqual(open_url.call_count, 1, javascript("document.querySelector('.explorer-toolbar p').textContent"))
            expected = QUrl.fromLocalFile(str((project / "draft + 50%.pdf").resolve()))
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
            create_button = '.explorer-pane[aria-label="Files"] [aria-label="Create file"]'
            QTest.mouseClick(browser, Qt.MouseButton.LeftButton, pos=point_for(create_button))
            wait_for("document.activeElement === document.querySelector('.explorer-create-dialog[open] input')")
            QTest.keyClicks(browser, "cancelled.md")
            QTest.keyClick(browser, Qt.Key.Key_Escape)
            wait_for("!document.querySelector('.explorer-create-dialog[open]')")
            self.assertFalse((project / "cancelled.md").exists())

            QTest.mouseClick(browser, Qt.MouseButton.LeftButton, pos=point_for(create_button))
            wait_for("document.activeElement === document.querySelector('.explorer-create-dialog[open] input')")
            QTest.keyClicks(browser, "README")
            QTest.keyClick(browser, Qt.Key.Key_Return)
            wait_for("document.querySelector('.explorer-create-dialog[open] [data-kind=error]')"
                     "?.textContent.includes('already exists')")
            QTest.keyClick(browser, Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier)
            QTest.keyClicks(browser, "hello.md")
            QTest.keyClick(browser, Qt.Key.Key_Return)
            wait_for("!document.querySelector('.explorer-create-dialog[open]')")
            wait_for("""!!document.querySelector('.explorer-file[title="hello.md"]')""")
            self.assertTrue(javascript("!document.querySelector('.file-editor-source')"))
            self.assertEqual((project / "hello.md").read_bytes(), b"")
            open_url.assert_called_once_with(expected)
        with patch("PyQt6.QtWidgets.QFileDialog.getExistingDirectory", return_value=str(chosen)):
            QTest.mouseClick(browser, Qt.MouseButton.LeftButton, pos=point_for(".explorer-toolbar button"))
            wait_for("document.querySelector('.explorer-files button')?.title === 'chosen.txt'")

    @unittest.skipIf(WorkspaceWindow is None, "Install the Monitor runtime to check the embedded window")
    def test_native_file_editors_preview_autosave_and_flush_on_close(self):
        if not self.app.arguments():
            self.skipTest("Run this module separately to initialize WebEngine with a program name")
        note = self.root / "note.md"
        note.write_text("# Original\n", encoding="utf-8")
        plain = self.root / "plain.txt"
        plain.write_text("Plain text", encoding="utf-8")
        (self.root / "linked note.md").write_text("# Target\n", encoding="utf-8")
        (self.root / "report.pdf").touch()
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

        def edit(selector, value):
            return javascript(f"""(() => {{
                const editor = document.querySelector({json.dumps(selector)});
                editor.value = {json.dumps(value)};
                editor.dispatchEvent(new Event('input'));
                return editor.parentElement.querySelector('.file-editor-status').textContent;
            }})()""")

        wait_for("""!!document.querySelector('.explorer-file[title="note.md"]')""")
        javascript("""document.querySelector('.explorer-file[title="note.md"]').click()""")
        note_editor = '.file-editor-source[aria-label="Edit note.md"]'
        wait_for(f"document.querySelector({json.dumps(note_editor)})?.value === '# Original\\n'")
        content = (
            '---\ntitle: Fixture\nnote: <img src="metadata">\n---\n'
            '# Updated\n\n**bold** and <img src="x">\n\n'
            '| Name | Amount | Status |\n| :--- | ---: | :---: |\n'
            '| `left\\|right` | 12 | **Ready** |\n\n'
            '## After the table\n'
        )
        self.assertEqual(edit(note_editor, content), "Unsaved changes")
        wait_for("document.querySelector('.file-editor-status').textContent === 'Saved'")
        self.assertEqual(note.read_text(encoding="utf-8"), content)
        mode = '.file-editor-modes button[aria-label="Rendered preview"]'
        metadata = '.file-editor-modes button[aria-label="Show frontmatter"]'
        javascript(f"document.querySelector({json.dumps(mode)}).click()")
        self.assertTrue(javascript("""(() => {
            const preview = document.querySelector('.file-editor-preview');
            const table = preview.querySelector('table');
            return !preview.hidden && preview.querySelector('h1').textContent === 'Updated'
                && preview.querySelector('strong').textContent === 'bold'
                && preview.textContent.includes('<img src="x">') && !preview.querySelector('img')
                && !preview.innerText.includes('title: Fixture')
                && table.querySelector('thead th').textContent === 'Name'
                && table.querySelector('tbody code').textContent === 'left|right'
                && table.querySelector('tbody strong').textContent === 'Ready'
                && getComputedStyle(table.querySelectorAll('tbody td')[1]).textAlign === 'right'
                && getComputedStyle(table.querySelectorAll('tbody td')[2]).textAlign === 'center'
                && preview.querySelector('h2').textContent === 'After the table';
        })()"""))
        self.assertEqual(javascript(f"document.querySelector({json.dumps(mode)}).getAttribute('aria-pressed')"), "true")
        javascript(f"document.querySelector({json.dumps(metadata)}).click()")
        self.assertTrue(javascript("""(() => {
            const frontmatter = document.querySelector('.file-editor-frontmatter');
            return !frontmatter.hidden && frontmatter.innerText.includes('title: Fixture')
                && frontmatter.innerText.includes('<img src="metadata">') && !frontmatter.querySelector('img');
        })()"""))
        javascript(f"document.querySelector({json.dumps(metadata)}).click()")
        self.assertTrue(javascript("document.querySelector('.file-editor-frontmatter').hidden"))
        javascript(f"document.querySelector({json.dumps(mode)}).click()")
        self.assertEqual(javascript(f"document.querySelector({json.dumps(note_editor)}).value"), content)

        original_bytes = note.read_bytes()
        external = (
            '---\n# External edit\n---\n\n' + 'Long preview paragraph.\n\n' * 12 +
            '## Section to jump to\n\n' + 'Long preview paragraph.\n\n' * 28 +
            '[Jump](#section-to-jump-to) [**Linked note**](<linked note.md#target>) '
            '[Plain](plain.txt) [Report](report.pdf) <https://example.test/>\n\n'
            '`[Literal](plain.txt)`\n'
        )
        note.write_text(external, encoding="utf-8")
        self.assertEqual(edit(note_editor, "# Keep my draft\n"), "Unsaved changes")
        wait_for("document.querySelector('.file-editor-status').textContent.includes('changed on disk')")
        self.assertEqual(note.read_text(encoding="utf-8"), external)
        self.assertEqual(javascript(f"document.querySelector({json.dumps(note_editor)}).value"), "# Keep my draft\n")
        change_document = self.server.documents.change
        retry_actions = []

        def interrupted_reload(data):
            retry_actions.append(data["action"])
            if data["action"] == "read":
                raise VoiceError("Temporary read error.")
            if data["action"] == "save" and retry_actions.count("save") == 1:
                raise VoiceError("Temporary save error.")
            return change_document(data)

        def click_editor_button(label):
            javascript(f"""[...document.querySelectorAll('.file-editor-toolbar button')]
                .find(button => button.textContent === {json.dumps(label)}).click()""")

        javascript("window.confirm = () => true")
        editor_status = "document.querySelector('.file-editor-status').textContent"
        with patch.object(self.server.documents, "change", side_effect=interrupted_reload):
            click_editor_button("Reload from disk")
            wait_for(f"{editor_status} === 'Temporary read error.'")
            click_editor_button("Retry")
            wait_for(f"{editor_status} === 'Temporary read error.'")
            self.assertEqual(retry_actions, ["read", "read"])
            note.write_bytes(original_bytes)
            self.assertEqual(edit(note_editor, external), "Unsaved changes")
            wait_for(f"{editor_status} === 'Temporary save error.'")
            click_editor_button("Retry")
            wait_for(f"{editor_status} === 'Saved'")
            self.assertEqual(retry_actions, ["read", "read", "save", "save"])
        self.assertEqual(note.read_text(encoding="utf-8"), external)
        javascript(f"document.querySelector({json.dumps(mode)}).click()")
        self.assertTrue(javascript(f"""document.querySelector({json.dumps(metadata)}).disabled
            && document.querySelector('.file-editor-preview h1').textContent === 'External edit'
            && document.querySelectorAll('.file-editor-preview hr').length === 2"""))
        self.assertTrue(javascript("""(() => {
            const links = [...document.querySelectorAll('.file-editor-preview a[role=link]')];
            return links.length === 5 && links.every(link => !link.hasAttribute('href'))
                && links[1].querySelector('strong').textContent === 'Linked note';
        })()"""))

        def click_link(name):
            javascript(f"""[...document.querySelectorAll('.file-editor-preview a[role=link]')]
                .find(link => link.textContent === {json.dumps(name)}).click()""")

        self.assertGreater(javascript("""(() => {
            const preview = document.querySelector('.file-editor-preview');
            preview.scrollTop = preview.scrollHeight;
            return window.explorerFixtureScroll = preview.scrollTop;
        })()"""), 0)
        click_link("Report")
        wait_for("document.querySelector('.file-editor-link-status').textContent.includes('report.pdf')")
        self.assertTrue(javascript("""(() => {
            const preview = document.querySelector('.file-editor-preview');
            const status = preview.querySelector('.file-editor-link-status').getBoundingClientRect();
            const area = preview.getBoundingClientRect();
            return preview.scrollTop === window.explorerFixtureScroll
                && status.top >= area.top && status.bottom <= area.bottom;
        })()"""))
        click_link("https://example.test/")
        wait_for("document.querySelector('.file-editor-link-status').textContent.includes('A web viewer')")
        wheel_over(window, ".file-editor-preview", 120)
        wait_for("document.querySelector('.file-editor-preview').currentCSSZoom > 1")
        click_link("Jump")
        wait_for("document.activeElement?.textContent === 'Section to jump to'")
        self.assertAlmostEqual(javascript("document.activeElement.getBoundingClientRect().top"),
                               javascript("document.querySelector('.file-editor-preview').getBoundingClientRect().top"),
                               delta=2)
        click_link("Linked note")
        wait_for("""document.querySelector('[aria-label="Rendered linked note.md"] h1')?.textContent === 'Target'""")
        click_link("Linked note")
        wait_for("document.activeElement?.textContent === 'Target'")
        self.assertEqual(javascript("""document.querySelectorAll('[aria-label="Rendered linked note.md"]').length"""), 1)

        javascript("document.querySelector('#save-current-workspace').click()")
        wait_for("document.querySelector('#workspace-save-status').textContent === 'Workspace saved.'")
        saved = self.request("GET", "/api/workspaces")[1]["layout"]
        self.assertEqual({view["type"] for view in saved["views"].values()}, {"fileExplorer"})

        click_link("Plain")
        plain_editor = '.file-editor-source[aria-label="Edit plain.txt"]'
        wait_for(f"document.querySelector({json.dumps(plain_editor)})?.value === 'Plain text'")
        self.assertTrue(javascript(f"""document.querySelector({json.dumps(plain_editor)})
            .parentElement.querySelector('.file-editor-modes').hidden"""))
        self.assertEqual(edit(plain_editor, "Last keystrokes\n"), "Unsaved changes")
        window.close()
        deadline = monotonic() + 8
        while window.isVisible():
            self.assertLess(monotonic(), deadline, "Monitor did not finish saving before close")
            QTest.qWait(20)
        self.assertEqual(plain.read_text(encoding="utf-8"), "Last keystrokes\n")

    @unittest.skipIf(WorkspaceWindow is None, "Qt WebEngine is not installed")
    def test_native_supernote_recovers_a_lost_pull_response_and_renders_pages_and_plain_text(self):
        if not self.app.arguments():
            self.skipTest("Run this module separately to initialize WebEngine with a program name")
        png = b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=")
        device = Mock()
        device.list_folder.side_effect = lambda _address, folder, _check, **_options: (
            [DeviceEntry("Sample.note", ("Note", "Sample.note"), False)] if folder else
            [DeviceEntry("Note", ("Note",), True)])
        device.download.return_value = b"fixture"
        self.server.supernote.device = device
        finish_render = Event()
        self.addCleanup(finish_render.set)

        def render(_data, page, check):
            finish_render.wait(7)
            check()
            return RenderedPage(2, png, f"<img> Synthetic page {page + 1}")

        self.server.supernote.renderer = Mock(side_effect=render)
        self.assertEqual(self.request("GET", "/api/supernote", auth=False)[0], 403)
        self.assertEqual(self.request("PUT", "/api/supernote", {"action": "browse", "address": "192.168.10.2"},
                                      auth=False)[0], 403)
        layout = {"schema": 1, "version": 1, "floating": [], "hidden": [],
                  "root": {"kind": "panel", "id": "reader", "views": ["notes"], "selected": "notes"},
                  "views": {"notes": {"type": "supernote"}}}
        self.assertEqual(self.request("PUT", "/api/workspaces", {"revision": 0, "layout": layout})[0], 200)
        window = WorkspaceWindow(self.server.origin, self.server.token, self.app)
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

        wait_for("document.querySelector('.supernote-browse button')?.disabled === false")
        device.list_folder.assert_not_called()
        javascript("""{
            const form = document.querySelector('.supernote-browse');
            form.querySelector('input').value = '192.168.10.2';
            form.requestSubmit();
            const fetchPage = window.fetch;
            window.fetch = async (...args) => {
                const response = await fetchPage(...args);
                if (args[0] === '/api/supernote' && JSON.parse(args[1]?.body ?? '{}').action === 'import') {
                    window.fetch = fetchPage;
                    throw new TypeError('Fixture lost the import response.');
                }
                return response;
            };
        }""")
        selector = ".supernote-section select"
        for label in ("Note/", "Sample.note"):
            wait_for(f"document.querySelector('{selector}')?.options[1]?.text === {json.dumps(label)}"
                     f" && !document.querySelector('{selector}').disabled")
            javascript(f"""{{
                const list = document.querySelector('{selector}');
                list.selectedIndex = 1;
                list.dispatchEvent(new Event('change'));
                document.querySelector('.supernote-section .primary').click();
            }}""")
        try:
            wait_for("document.querySelector('.supernote-progress button')?.hidden === false"
                     " && document.querySelector('.supernote-progress p').textContent.includes('Rendering')")
        finally:
            finish_render.set()
        wait_for("document.querySelector('.supernote-page')?.naturalWidth === 1"
                 " && document.querySelector('.supernote-recognition p').textContent === '<img> Synthetic page 1'")
        self.assertFalse(javascript("!!document.querySelector('.supernote-recognition img')"))
        preview = self.request("GET", "/api/supernote")[1]["preview"]
        endpoint = f"/api/supernote/page/{preview['id']}/{preview['revision']}/0"
        self.assertEqual(self.request("GET", endpoint, auth=False)[0], 403)
        self.assertEqual(self.request("GET", endpoint)[1]["text"], "<img> Synthetic page 1")
        javascript("document.querySelector('.supernote-reader button:last-child').click()")
        wait_for("document.querySelector('.supernote-recognition p').textContent === '<img> Synthetic page 2'")
        self.assertEqual(self.server.supernote.renderer.call_count, 2)
        self.assertEqual(device.download.call_count, 1)

    @unittest.skipIf(WorkspaceWindow is None, "Install the Monitor runtime to check the embedded window")
    def test_native_close_watchdog_prompts_without_a_renderer_result(self):
        if not self.app.arguments():
            self.skipTest("Run this module separately to initialize WebEngine with a program name")
        window = WorkspaceWindow(self.server.origin, self.server.token, self.app)
        self.addCleanup(sip.delete, window)
        window.show()
        callbacks = []

        def cancel(*_):
            callbacks[0]("ready")
            return QMessageBox.StandardButton.Cancel

        with (patch("voice_harness.workspace_window.CLOSE_SAVE_TIMEOUT", .05),
              patch.object(window.web_view.page(), "runJavaScript", side_effect=lambda _, reply: callbacks.append(reply)),
              patch.object(QMessageBox, "warning", side_effect=cancel) as warning):
            window.close()
            deadline = monotonic() + 2
            while not warning.called:
                self.assertLess(monotonic(), deadline, "The hung renderer blocked the discard prompt")
                QTest.qWait(20)
            self.assertTrue(window.isVisible())
            self.assertTrue(window.web_view.isEnabled())
            self.assertFalse(window._close_watchdog.isActive())
            window.close()
            callbacks[0]("ready")
            self.assertTrue(window.isVisible())
            callbacks[1]("ready")
            self.assertFalse(window.isVisible())
            warning.assert_called_once()

    @unittest.skipIf(WorkspaceWindow is None, "Install the Monitor runtime to check the embedded window")
    def test_native_shift_wheel_changes_only_the_hovered_tabs_content_size(self):
        if not self.app.arguments():
            self.skipTest("Run this module separately to initialize WebEngine with a program name")
        fixture = {"schema": 1, "version": 1, "floating": [], "hidden": []}
        layout = {
            **fixture,
            "root": {"kind": "split", "id": "row", "axis": "x", "weights": [.5, .5], "children": [
                {"kind": "panel", "id": "nodes", "views": ["nodes"], "selected": "nodes"},
                {"kind": "panel", "id": "activity", "views": ["activity"], "selected": "activity"},
            ]},
            "views": {"nodes": {"type": "nodes"}, "activity": {"type": "window-group", "title": "Activity"}},
            "monitorGroups": {"activity": {
                **fixture, "root": {"kind": "panel", "id": "logs", "views": ["log", "timeline"], "selected": "log"},
                "views": {"log": {"type": "log"}, "timeline": {"type": "timeline"}},
            }},
        }
        self.assertEqual(self.request("PUT", "/api/workspaces", {"revision": 0, "layout": layout})[0], 200)
        window = WorkspaceWindow(self.server.origin, self.server.token, self.app)
        self.addCleanup(sip.delete, window)
        window.show()
        window.load_workspace()

        def javascript(source):
            return run_javascript(window.web_view.page(), source)

        def wait_for(source):
            deadline = monotonic() + 6
            while not javascript(source):
                self.assertLess(monotonic(), deadline, source)
                QTest.qWait(20)

        log_text = '[role="tabpanel"][data-view="log"] .empty'
        text_height = f"document.querySelector({json.dumps(log_text)})?.getBoundingClientRect().height"
        wait_for(f"{text_height} > 0")
        initial_height = javascript(text_height)
        panels = "[...document.querySelectorAll('[data-trellis-part=panel]')].map(el => el.getBoundingClientRect().toJSON())"
        initial_panels = javascript(panels)
        wheel_over(window, log_text, 120)
        wait_for(f"{text_height} > {initial_height}")
        self.assertEqual(javascript(panels), initial_panels)
        self.assertEqual(javascript("document.querySelector('[data-view=nodes] .panel-content-zoom').style.zoom"), "")

        javascript("document.querySelector('[role=tab][data-view=timeline]').click()")
        self.assertEqual(javascript("document.querySelector('[data-view=timeline] .panel-content-zoom').style.zoom"), "")
        javascript("document.querySelector('[role=tab][data-view=log]').click()")
        wait_for(f"{text_height} > {initial_height}")
        wheel_over(window, '[role="tab"][data-view="log"]', -120)
        wait_for(f"{text_height} === {initial_height}")
        wheel_over(window, log_text, -120)
        wait_for(f"{text_height} < {initial_height}")
        self.assertEqual(javascript(panels), initial_panels)
        javascript("""document.addEventListener('wheel', event => {
            if (event.target.closest('#workspace-sidebar-toggle'))
                window.outsidePanelWheel = event.shiftKey && !!(event.deltaX || event.deltaY);
        }, {capture: true});
        requestAnimationFrame(() => { window.outsideWheelListenerReady = true; });""")
        wait_for("window.outsideWheelListenerReady === true")
        wheel_over(window, "#workspace-sidebar-toggle", 120)
        wait_for("window.outsidePanelWheel === true")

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

    def test_working_layout_reopens_alongside_explicit_workspace_and_map_saves(self):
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
            "previews": {"Default": preview}, "map": None, "resume": None,
        }))
        self.assertEqual(self.request("PUT", endpoint, {"revision": 0, "name": "  Calls  ", "layout": layout}), (
            200, {"active": "Calls", "revision": 1, "layout": layout, "names": ["Default", "Calls"],
                  "previews": {"Default": preview, "Calls": preview}, "map": None, "resume": None}))
        self.assertEqual(self.request("PUT", endpoint, {"revision": 1, "layout": revised})[1]["layout"], revised)
        working = {**revised, "root": {**layout["root"], "id": "working"}}
        checkpoint = {"revision": 2, "resume": working}
        self.assertEqual(self.request("PUT", endpoint, checkpoint, auth=False)[0], 403)
        self.assertEqual(self.request("PUT", endpoint, checkpoint), (200, {}))
        self.assertEqual(self.request("PUT", endpoint, {"revision": 2, "map": map_layout})[0], 400)
        self.assertEqual(self.request("PUT", endpoint, {"revision": 2, "save_map": map_layout})[1]["map"], map_layout)
        self.server.shutdown()
        self.server = self.launch()
        self.assertEqual(self.request("GET", endpoint)[1], {
            "active": "Calls", "revision": 3, "layout": revised, "names": ["Default", "Calls"],
            "previews": {"Default": preview, "Calls": preview}, "map": map_layout, "resume": working,
        })
        self.assertEqual(self.request("PUT", endpoint, checkpoint)[0], 409)
        self.assertEqual(self.request("PUT", endpoint, {"revision": 3, "name": "calls", "layout": revised})[0], 409)
        self.assertIsNone(self.request("PUT", endpoint, {"revision": 3, "select": "Calls"})[1]["resume"])
        self.assertEqual(self.request("PUT", endpoint, {"revision": 4, "name": "Monitor", "layout": layout})[0], 200)
        self.assertEqual(self.request("PUT", endpoint, {"revision": 5, "select": "Calls"}), (200, {
            "active": "Calls", "revision": 6, "layout": revised, "names": ["Default", "Calls", "Monitor"],
            "previews": {"Default": preview, "Calls": preview, "Monitor": preview}, "map": map_layout, "resume": None,
        }))
        self.assertEqual(self.request("PUT", endpoint, {"revision": 4, "layout": layout})[0], 409)
        self.assertEqual(self.request("PUT", endpoint, {"revision": 4, "save_map": layout})[0], 409)
        self.assertEqual(self.request("GET", "/api/layout"), (200, {"layout": revised}))
        self.assertEqual(self.request("PUT", endpoint, {"revision": 6, "select": "Monitor"})[1]["layout"], layout)
        self.assertEqual(self.request("PUT", endpoint, {"revision": 7, "select": "Default"})[1]["layout"], layout)
        self.assertEqual(json.loads(legacy.read_text(encoding="utf-8"))["layouts"]["Calls"], revised)
        self.assertTrue(self.monitor.active)
        self.assertEqual(self.monitor.commands, [])

    def test_existing_named_layouts_ignore_retired_drafts_when_migrating(self):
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
                self.assertIsNone(saved["resume"])
                self.assertEqual(saved["map"], fields.get("map"))
                self.assertIsNone(self.request("PUT", endpoint, {"revision": 5, "select": "Default"})[1]["layout"])
                self.assertEqual(self.request("PUT", endpoint, {"revision": 6, "select": "Calls"})[1]["layout"], layout)
                self.assertNotIn("drafts", json.loads(legacy.read_text(encoding="utf-8")))

    def test_monitor_preferences_persist_separate_edits_without_call_commands(self):
        endpoint = "/api/ui-settings"
        initial = {"quick": ["dark", "light"], "colors": {}, "theme": "dark"}
        self.assertEqual(self.request("GET", endpoint), (200, initial))
        self.assertEqual(self.request("PUT", endpoint, {"zoom": "direct"}, auth=False)[0], 403)
        self.assertEqual(self.request("PUT", endpoint, {"zoom": "fast"})[0], 400)
        self.assertEqual(self.request("PUT", endpoint, {"theme": "midnight", "colors": {
            "surface": "url(https://example.test)",
        }})[0], 400)
        self.assertEqual(self.request("PUT", endpoint, {"zoom": "direct"})[0], 400)
        self.assertEqual(self.request("PUT", endpoint, {"theme": "midnight", "quick": True})[0], 200)
        self.assertEqual(self.request("PUT", endpoint, {"theme": "dark", "quick": False})[0], 200)
        self.assertEqual(self.request("PUT", endpoint, {"theme": "midnight", "colors": {"surface": "#102030"}})[0], 200)
        self.server.shutdown()
        self.server = self.launch()
        self.assertEqual(self.request("GET", endpoint), (200, {
            "quick": ["light", "midnight"], "colors": {"midnight": {"surface": "#102030"}},
            "theme": "midnight",
        }))
        self.assertEqual(self.request("PUT", endpoint, {"theme": "midnight", "colors": {}})[1]["colors"], {})
        self.assertEqual(self.monitor.commands, [])

    def test_sidebar_uses_an_explicit_versioned_save_and_packaged_catalog(self):
        endpoint = "/api/navigation"
        self.assertEqual(self.request("GET", endpoint, auth=False)[0], 403)
        self.assertEqual(self.request("GET", "/api/module-catalog", auth=False)[0], 403)
        self.assertEqual(self.request("PUT", endpoint, {}, auth=False)[0], 403)

        code, catalog = self.request("GET", "/api/module-catalog")
        self.assertEqual(code, 200)
        panels = {panel["id"]: panel for panel in catalog}
        self.assertEqual(len(panels), len(catalog))
        self.assertIn("microphone", panels["dbMeters"]["tags"])
        self.assertEqual(panels["fileEditor"]["openFrom"], "fileExplorer")
        self.assertTrue(panels["navigation"]["fixed"])
        self.assertNotIn("modules", panels)

        code, initial = self.request("GET", endpoint)
        self.assertEqual(code, 200)
        self.assertEqual(initial["revision"], 0)
        self.assertLessEqual({entry["panel"] for group in initial["groups"] for entry in group["shortcuts"]},
                             {panel["id"] for panel in catalog if not (panel.get("fixed") or panel.get("openFrom"))})
        self.assertFalse(self.server.navigation.path.exists())

        path = self.server.navigation.path
        path.parent.mkdir(exist_ok=True)
        legacy = {"schema": 1, "revision": 3, "groups": [
            {"id": "focus", "name": "My tools", "panels": ["dbMeters", "sessions", "retired"]},
        ]}
        path.write_text(json.dumps(legacy), encoding="utf-8")
        previous = [
            {"id": "dbMeters", "panel": "dbMeters"}, {"id": "sessions", "panel": "sessions"},
            {"id": "retired", "panel": "retired"},
        ]
        group = {"id": "focus", "name": "My tools", "shortcuts": previous}
        self.assertEqual(self.request("GET", endpoint), (200, {"revision": 3, "groups": [group]}))
        self.assertEqual(json.loads(path.read_text(encoding="utf-8")), legacy)

        invalid_entries = (
            [{"id": "new", "panel": panel}] for panel in ("notInstalled", "modules", "fileEditor", "retired")
        )
        for shortcuts in (*invalid_entries, [previous[0], previous[0]], [{**previous[0], "label": "x" * 81}]):
            self.assertEqual(self.request("PUT", endpoint, {
                "revision": 3, "groups": [{**group, "shortcuts": shortcuts}],
            })[0], 409)
        self.assertEqual(json.loads(path.read_text(encoding="utf-8")), legacy)

        renamed = {"id": "second-meter", "panel": "dbMeters", "label": "Mic levels"}
        groups = [{**group, "shortcuts": [previous[0], renamed, previous[1], previous[2]]},
                  {"id": "watch", "name": "Watch", "shortcuts": [{"id": "watch-meter", "panel": "dbMeters"}]}]
        draft = {"revision": 3, "groups": groups}
        saved = {"revision": 4, "groups": groups}
        self.assertEqual(self.request("PUT", endpoint, draft), (200, saved))
        self.assertEqual(self.request("PUT", endpoint, draft), (200, saved))
        self.assertEqual(json.loads(path.read_text(encoding="utf-8")), {"schema": 2, **saved})
        code, conflict = self.request("PUT", endpoint, {"revision": 3, "groups": []})
        self.assertEqual((code, conflict["code"]), (409, "navigation-changed"))
        self.assertEqual(self.request("GET", endpoint), (200, saved))
        self.assertIsNone(self.request("GET", "/api/layout")[1]["layout"])
        self.server = self.launch()
        self.assertEqual(self.request("GET", endpoint), (200, saved))
        self.assertEqual(self.request("PUT", endpoint, {"revision": 4, "groups": []}),
                         (200, {"revision": 5, "groups": []}))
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
            "quick": ["dark", "midnight"], "colors": {"midnight": {"surface": "#102030"}},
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

    def test_workspace_wallpaper_dock_and_presentation_preferences_have_independent_saves(self):
        images = "/api/workspace-images"
        workspaces = "/api/workspaces"
        navigation = "/api/navigation"
        preferences = "/api/ui-settings"
        for kind, file in (("wallpaper", "fixture.jpg"), ("icon", "fixture.png")):
            data = self.fixture_image(file).read_bytes()
            request = {"kind": kind, "image": b64encode(data).decode()}
            self.assertEqual(self.request("PUT", images, request, auth=False)[0], 403)
            code, saved = self.request("PUT", images, request)
            self.assertEqual(code, 200)
            self.assertEqual(self.request("PUT", images, request), (200, saved))
            self.assertEqual(self.request("GET", f"{images}/{saved['id']}", auth=False)[0], 403)
            code, rendered = self.request("GET", f"{images}/{saved['id']}")
            self.assertEqual(code, 200)
            self.assertEqual(b64decode(rendered["image"].split(",")[1]), data)
            if kind == "wallpaper":
                wallpaper = saved["id"]
            else:
                icon = saved["id"]

        self.assertEqual(self.request("GET", f"{images}/icon-missing")[0], 404)
        self.assertEqual(self.request("PUT", images, {"kind": "icon", "image": "not-base64"})[0], 400)
        self.assertEqual(self.request("PUT", images, {
            "kind": "icon", "image": b64encode(b"not an image").decode(),
        })[0], 409)

        layout = {"schema": 1, "version": 1, "monitorWallpaper": wallpaper}
        self.assertEqual(self.request("PUT", workspaces, {
            "revision": 0, "name": "Desktop", "layout": {**layout, "monitorWallpaper": icon},
        })[0], 400)
        self.assertEqual(self.request("PUT", workspaces, {
            "revision": 0, "name": "Desktop", "layout": {**layout, "monitorDesktop": 0},
        })[0], 400)
        self.assertEqual(self.request("PUT", workspaces, {
            "revision": 0, "name": "Desktop", "layout": layout,
        })[1]["layout"], layout)
        self.assertIsNone(self.request("PUT", workspaces, {"revision": 1, "select": "Default"})[1]["layout"])
        self.assertEqual(self.request("PUT", workspaces, {"revision": 2, "select": "Desktop"})[1]["layout"], layout)

        initial = self.request("GET", navigation)[1]
        pin = {"panel": "nodes", "icon": icon}
        self.assertFalse(any(panel["id"] == "desktopTile" for panel in self.request("GET", "/api/module-catalog")[1]))
        self.assertEqual(self.request("GET", f"{navigation}/dock", auth=False)[0], 403)
        self.assertEqual(self.request("GET", f"{navigation}/dock"), (200, {"dock": []}))
        self.assertEqual(self.request("PUT", navigation, {**initial, "dock": [pin, pin]})[0], 409)
        self.assertEqual(self.request("PUT", navigation, {**initial, "dock": [{"panel": "desktopTile"}]})[0], 409)
        self.assertEqual(self.request("PUT", navigation, {**initial, "dock": [{"panel": "fileEditor"}]})[0], 409)
        self.assertEqual(self.request("PUT", navigation, {**initial, "dock": [{**pin, "icon": wallpaper}]})[0], 400)
        saved = self.request("PUT", navigation, {**initial, "dock": [pin]})[1]
        self.assertEqual(saved, {**initial, "revision": 1, "dock": [pin]})
        self.assertEqual(self.request("PUT", navigation, {**initial, "dock": []})[1]["code"], "navigation-changed")
        # A sidebar-only client can still edit the groups without replacing the Dock.
        self.assertEqual(self.request("PUT", navigation, {"revision": 1, "groups": []})[1]["dock"], [pin])
        self.server.navigation.path.write_text(json.dumps({
            "schema": 3, "revision": 3, "dock": [{"panel": "desktopTile"}, pin],
            "groups": [{"id": "ui", "name": "UI", "shortcuts": [
                {"id": "desktop", "panel": "desktopTile"}, {"id": "theme", "panel": "colorThemes"},
            ]}],
        }), encoding="utf-8")
        restored = self.request("GET", navigation)[1]
        self.assertEqual(restored["dock"], [pin])
        self.assertEqual(restored["groups"][0]["shortcuts"], [{"id": "theme", "panel": "colorThemes"}])

        for bad in ({"minimap": 1}, {"navigationSplit": True}, {"navigationSplit": 100}):
            self.assertEqual(self.request("PUT", preferences, bad)[0], 400)
        self.assertEqual(self.request("PUT", preferences, {"navigationSplit": 42})[0], 200)
        self.assertEqual(self.request("PUT", preferences, {"minimap": True})[0], 200)
        self.server.shutdown()
        self.server = self.launch()
        self.assertEqual(self.request("GET", f"{navigation}/dock"), (200, {"dock": [pin]}))
        self.assertEqual(self.request("GET", workspaces)[1]["layout"], layout)
        settings = self.request("GET", preferences)[1]
        self.assertEqual((settings["navigationSplit"], settings["minimap"]), (42, True))
        self.assertEqual(self.monitor.commands, [])

    @unittest.skipIf(WorkspaceWindow is None, "Install the Monitor runtime to check the embedded window")
    def test_native_desktop_tile_minimap_dock_and_navigation_divider(self):
        if not self.app.arguments():
            self.skipTest("Run this module separately to initialize WebEngine with a program name")
        layout = {"schema": 1, "version": 1, "floating": [], "hidden": [],
                  "root": {"kind": "split", "id": "columns", "axis": "x", "weights": [3, 1], "children": [
                      {"kind": "panel", "id": "nav", "views": ["navigation"], "selected": "navigation"},
                      {"kind": "panel", "id": "legacy", "views": ["desktopTile"], "selected": "desktopTile"},
                  ]},
                  "views": {"navigation": {"type": "navigation"}, "desktopTile": {"type": "desktopTile"}}}
        self.assertEqual(self.request("PUT", "/api/workspaces", {"revision": 0, "layout": layout})[0], 200)
        window = WorkspaceWindow(self.server.origin, self.server.token, self.app)
        self.addCleanup(sip.delete, window)
        window.resize(1150, 750)
        window.show()
        window.load_workspace()
        page = window.web_view.page()

        def javascript(source):
            return run_javascript(page, source)

        def wait_for(source):
            deadline = monotonic() + 6
            while not javascript(source):
                self.assertLess(monotonic(), deadline, source)
                QTest.qWait(20)

        def point_for(expression):
            x, y = javascript(f"{{ const rect = ({expression}).getBoundingClientRect(); "
                              "[rect.x + rect.width / 2, rect.y + rect.height / 2]; }")
            return QPoint(round(x), round(y))

        def close(window):
            window.close()
            deadline = monotonic() + 5
            while window.isVisible():
                self.assertLess(monotonic(), deadline, "Monitor did not finish closing")
                QTest.qWait(20)

        mouse = Qt.MouseButton.LeftButton
        wait_for("document.querySelector('#open-navigation')?.disabled === false")
        divider = "document.querySelector('.navigation-divider')"
        preview = "document.querySelector('.navigation-preview')"
        wait_for(f"{divider}?.getAttribute('aria-valuenow') === '30' && !{divider}.hidden")
        wait_for(f"""{{ const line = {divider}; const rect = line.getBoundingClientRect();
            rect.height > 100 && document.elementFromPoint(rect.x + rect.width / 2,
                rect.y + rect.height / 2) === line; }}""")
        # Use the actual WebEngine widget and a pointer capture, including motion beyond the handle.
        browser = window.web_view.focusProxy()
        start = point_for(divider)
        initial = javascript(f"{preview}.getBoundingClientRect().width")
        QTest.mousePress(browser, mouse, pos=start)
        wait_for(f"{divider}.hasAttribute('data-dragging')")
        end = start + QPoint(100, 0)
        QTest.mouseMove(browser, end, 30)
        wait_for(f"{preview}.getBoundingClientRect().width > {initial + 75}")
        QTest.mouseRelease(browser, mouse, pos=end)
        wait_for(f"!{divider}.hasAttribute('data-dragging')")
        moved = int(javascript(f"{divider}.getAttribute('aria-valuenow')"))
        QTest.keyClick(browser, Qt.Key.Key_Left)
        wait_for(f"{divider}.getAttribute('aria-valuenow') === '{moved - 3}'")

        javascript("""window.navButton = label =>
            [...document.querySelectorAll('.navigation-editor button')].find(button =>
                (button.getAttribute('aria-label') ?? button.textContent) === label);
            navButton('Pin Nodes to Dock').click();
            navButton('Pin dB Meters to Dock').click();
            document.querySelector('[data-focus="dock:dbMeters"]').click();
            navButton('Move up').click();""")
        self.assertTrue(javascript("document.querySelector('#workspace-dock').hidden"))
        bar_heights = """[...document.querySelectorAll('.masthead, .workspace-status-bar')]
            .map(bar => bar.getBoundingClientRect().height)"""
        self.assertEqual(javascript(bar_heights), [32, 32])
        javascript("""document.querySelector('[data-focus="dock:dbMeters"]').click()""")
        file = self.fixture_image("desktop-fixture.png")
        with patch("voice_harness.workspace_window.QFileDialog.getOpenFileName", return_value=(str(file), "")) as chooser:
            QTest.mouseClick(browser, mouse, pos=point_for("navButton('Change icon…')"))
            wait_for("""document.querySelector('[data-focus="dock:dbMeters"] img')?.naturalWidth === 24""")
            chooser.assert_called_once()
        javascript("navButton('Save navigation').click()")
        wait_for("document.querySelector('#workspace-dock [data-panel=dbMeters] img')?.naturalWidth === 24")
        self.assertEqual(javascript(bar_heights), [32, 32])
        self.assertEqual(javascript("""(() => {
            const dock = document.querySelector('#workspace-dock');
            const footer = dock.parentElement.getBoundingClientRect();
            dock.style.maxWidth = '34px';
            try {
                const shortcut = dock.firstElementChild.getBoundingClientRect();
                const dockBox = dock.getBoundingClientRect();
                return {
                    scrollable: dock.scrollWidth > dock.clientWidth,
                    fits: dockBox.top >= footer.top && dockBox.bottom <= footer.bottom,
                    shortcutVisible: shortcut.bottom <= dockBox.top + dock.clientHeight,
                };
            } finally {
                dock.style.removeProperty('max-width');
            }
        })()"""), {"scrollable": True, "fits": True, "shortcutVisible": True})
        self.assertEqual(javascript("[...document.querySelector('#workspace-dock').children].map(node => node.dataset.panel)"),
                         ["dbMeters", "nodes"])

        javascript("""(async () => {
            const { dockIcon, updateDockIcon } = await import(location.origin + '/workspace_navigation.js');
            const url = document.querySelector('#workspace-dock [data-panel=dbMeters] img').src;
            const icon = dockIcon();
            const pin = { icon: 'icon-fixture' };
            let reads = 0;
            const images = { async read() {
                if (++reads === 1) throw new Error('Fixture image service unavailable');
                return url;
            } };
            updateDockIcon(icon, pin, 'dB', images);
            await new Promise(resolve => setTimeout(resolve, 0));
            const usedFallback = icon.lastChild.hidden && !icon.firstChild.hidden;
            updateDockIcon(icon, pin, 'dB', images);
            await Promise.resolve();
            return { usedFallback, reads, recovered: icon.lastChild.src === url };
        })().then(result => { window.iconRetry = result; },
            error => { window.iconRetry = error.message; });""")
        wait_for("!!window.iconRetry")
        self.assertEqual(javascript("window.iconRetry"), {"usedFallback": True, "reads": 2, "recovered": True})

        desktop = "document.querySelector('#workspace > .trellis[data-has-stage] > [data-trellis-part=backdrop]')"
        desktop_toggle = "document.querySelector('#workspace-desktop-toggle')"
        wait_for(f"{desktop}?.getBoundingClientRect().left > {divider}.getBoundingClientRect().left")
        QTest.mouseMove(browser, point_for(desktop), 30)
        self.assertTrue(javascript(f"{desktop_toggle}.getAttribute('aria-pressed') === 'true'"))
        self.assertFalse(javascript("!!document.querySelector('[role=tab][data-type=desktopTile]') || "
                                    "!!navButton('Open Desktop Tile')"))
        javascript("document.querySelector('#workspace-name').click()")
        wait_for("""{ const button = document.querySelector('#choose-workspace-wallpaper');
            const rect = button.getBoundingClientRect();
            button === document.elementFromPoint(rect.x + rect.width / 2, rect.y + rect.height / 2); }""")
        with patch("voice_harness.workspace_window.QFileDialog.getOpenFileName", return_value=(str(file), "")) as chooser:
            QTest.mouseClick(browser, mouse, pos=point_for("document.querySelector('#choose-workspace-wallpaper')"))
            wait_for("document.querySelector('#workspace-wallpaper-status').textContent.length > 0")
            chooser.assert_called_once()
        wait_for("""{ const status = document.querySelector('#workspace-wallpaper-status');
            status.dataset.kind === 'error' || !!document.querySelector('#workspace > .trellis[data-wallpaper]'); }""")
        self.assertTrue(javascript("!!document.querySelector('#workspace > .trellis[data-wallpaper]')"),
                        javascript("document.querySelector('#workspace-wallpaper-status').textContent"))
        deadline = monotonic() + 6
        while True:
            workspaces = self.request("GET", "/api/workspaces")[1]
            if (workspaces["resume"] or {}).get("monitorWallpaper"):
                break
            self.assertLess(monotonic(), deadline, "The working layout did not save its wallpaper.")
        self.assertNotIn("monitorWallpaper", workspaces["layout"])
        javascript("""if (!document.querySelector('#saved-workspaces').matches(':popover-open'))
            document.querySelector('#workspace-name').click();
            document.querySelector('#save-current-workspace').click();""")
        wait_for("document.querySelector('#workspace-save-status').textContent === 'Workspace saved.'")

        javascript("document.querySelector('#workspace-minimap-toggle').click()")
        minimap = "document.querySelector('#workspace-minimap')"
        miniature = f"{minimap}.querySelector('.minimap-desktop')"
        wait_for(f"!{minimap}.hidden && !{miniature}.hidden && getComputedStyle({miniature}).backgroundImage !== 'none'")
        workspace = "document.querySelector('#workspace > .trellis')"
        self.assertTrue(javascript(f"getComputedStyle({miniature}).backgroundImage === "
                                   f"getComputedStyle({workspace}).backgroundImage && "
                                   f"getComputedStyle({desktop}).backgroundImage === 'none'"))
        desktop_width = javascript(f"{desktop}.getBoundingClientRect().width")
        javascript(f"{miniature}.click()")
        camera = f"parseFloat({minimap}.querySelector('.minimap-camera').style.width)"
        wait_for(f"{camera} < 85 && {desktop}.getBoundingClientRect().width > {desktop_width} * 2")
        self.assertTrue(javascript(f"getComputedStyle({miniature}).backgroundImage === "
                                   f"getComputedStyle({workspace}).backgroundImage"))
        javascript(f"{minimap}.querySelector('.minimap-fit').click()")
        wait_for(f"{camera} > 99")
        wait_for(f"Math.abs({desktop}.getBoundingClientRect().width - {desktop_width}) < 2")
        # Reverse a live camera transition and sample the next direction at paint time.
        javascript(f"""(() => {{
            const fit = {minimap}.querySelector('.minimap-fit');
            {miniature}.click();
            const deadline = performance.now() + 1200;
            function reverse(now) {{
                const width = {camera};
                if (width > 85 && now < deadline) return requestAnimationFrame(reverse);
                const widths = [width];
                fit.click();
                function record(time) {{
                    widths.push({camera});
                    if (widths.at(-1) >= 100 || time >= deadline) window.cameraReturnWidths = widths;
                    else requestAnimationFrame(record);
                }}
                requestAnimationFrame(record);
            }}
            requestAnimationFrame(reverse);
        }})()""")
        wait_for("!!window.cameraReturnWidths")
        widths = javascript("window.cameraReturnWidths")
        self.assertLess(widths[0], 85)
        self.assertAlmostEqual(widths[-1], 100, delta=.01)
        self.assertTrue(all(new >= previous - .01 for previous, new in zip(widths, widths[1:])), widths)

        javascript("document.querySelector('#workspace-dock [data-panel=dbMeters]').click()")
        meters = f"{minimap}.querySelector('.minimap-tile[data-view=dbMeters]')"
        meters_tab = "document.querySelector('#workspace [role=tab][data-type=dbMeters]')"
        wait_for(f"{meters}?.hasAttribute('data-floating') && !{workspace}.hasAttribute('data-framed')")

        # A window floating on the desktop can serve as the end of a minimap selection.
        nav_tile = f"{minimap}.querySelector('.minimap-tile[data-view=navigation]')"
        selection = f"{minimap}.querySelector('.minimap-selection')"
        QTest.mousePress(browser, mouse, pos=point_for(nav_tile))
        end = point_for(meters)
        QTest.mouseMove(browser, end, 30)
        wait_for(f"!{selection}.hidden")
        selected_width = javascript(f"parseFloat({selection}.style.width)")
        self.assertGreater(selected_width, javascript(f"parseFloat({nav_tile}.style.width)"))
        QTest.mouseRelease(browser, mouse, pos=end)
        wait_for(f"{selection}.hidden && Math.abs({camera} - {selected_width}) < 0.02")
        javascript(f"{minimap}.querySelector('.minimap-fit').click()")
        wait_for(f"{camera} === 100")

        def drag_meters_to(destination, drop):
            QTest.mousePress(browser, mouse, pos=point_for(meters_tab))
            QTest.mouseMove(browser, destination, 30)
            wait_for(f"{workspace}.getAttribute('data-drop') === '{drop}'")
            QTest.qWait(170)
            QTest.mouseRelease(browser, mouse, pos=destination)
            wait_for(f"!{workspace}.hasAttribute('data-dragging')")

        drag_meters_to(point_for(desktop), "float")
        self.assertTrue(javascript(f"{meters}.hasAttribute('data-floating') && "
                                   f"{workspace}.hasAttribute('data-stage-empty')"))
        desktop_top = javascript(f"{desktop}.getBoundingClientRect().top")
        edge = QPoint(point_for(desktop).x(), round(desktop_top) + 10)
        drag_meters_to(edge, "dock")
        wait_for(f"!{meters}.hasAttribute('data-floating') && "
                 f"{desktop}.getBoundingClientRect().top > {desktop_top + 20}")
        self.assertTrue(javascript(f"{workspace}.hasAttribute('data-stage-empty') && "
                                   f"getComputedStyle({miniature}).backgroundImage === "
                                   f"getComputedStyle({workspace}).backgroundImage"))

        nodes_pin = "document.querySelector('#workspace-dock [data-panel=nodes]')"
        nodes_focus = "document.querySelector('#workspace [data-view=nodes] .focus-view:not([hidden])')"
        javascript(f"{nodes_pin}.click()")
        wait_for(f"!!{nodes_focus}")
        javascript(f"{nodes_focus}.click()")
        wait_for(f"{workspace}.hasAttribute('data-framed') && "
                 "!!document.querySelector('.minimap-tile[data-view=nodes][data-floating]')")
        javascript("""document.querySelector('#workspace [role=tab][data-type=nodes] [data-trellis-part=tab-close]')
            .click()""")
        wait_for("!document.querySelector('#workspace [role=tab][data-type=nodes]')")
        javascript(f"{minimap}.querySelector('.minimap-fit').click()")
        wait_for(f"{camera} > 99")

        javascript(f"{desktop_toggle}.click()")
        wait_for(f"!{desktop} && {miniature}.hidden && {desktop_toggle}.getAttribute('aria-pressed') === 'false'")
        javascript("document.querySelector('#workspace-map-button').click()")
        wait_for(f"{minimap}.hidden && !document.querySelector('#workspace-map').hidden")
        javascript("document.querySelector('#workspace-dock [data-panel=nodes]').click()")
        wait_for(f"!{minimap}.hidden && document.querySelector('#workspace-map').hidden && "
                 "!!document.querySelector('[role=tab][data-type=nodes][data-focused]')")
        self.assertTrue(javascript(f"!{workspace}.hasAttribute('data-framed') && "
                                   "!!document.querySelector('.minimap-tile[data-view=nodes][data-floating]')"))
        javascript("document.querySelector('#workspace-dock [data-panel=nodes]').click()")
        self.assertEqual(javascript("document.querySelectorAll('[role=tab][data-type=nodes]').length"), 1)
        wait_for(f"""{{
            const tiles = [...{minimap}.querySelectorAll('.minimap-tile')];
            tiles.length >= 2 && new Set(tiles.map(tile => getComputedStyle(tile).backgroundColor)).size >= 2;
        }}""")

        close(window)
        reopened = WorkspaceWindow(self.server.origin, self.server.token, self.app)
        self.addCleanup(sip.delete, reopened)
        reopened.resize(1150, 750)
        reopened.show()
        reopened.load_workspace()
        page = reopened.web_view.page()
        wait_for("!!document.querySelector('#workspace > .trellis[data-wallpaper]') && "
                 "!!document.querySelector('#workspace-dock img[src]') && !document.querySelector('#workspace-minimap').hidden")
        self.assertTrue(javascript(f"!{desktop} && {desktop_toggle}.getAttribute('aria-pressed') === 'false'"))
        javascript(f"{desktop_toggle}.click()")
        wait_for(f"!!{desktop} && !{miniature}.hidden && {desktop_toggle}.getAttribute('aria-pressed') === 'true'")
        javascript("document.querySelector('#open-navigation').click()")
        wait_for(f"document.querySelector('.navigation-panes')?.style.getPropertyValue('--navigation-split') === "
                 f"'{moved - 3}%' && {divider}?.hidden === false")
        javascript("""document.querySelector('#workspace-name').click();
            document.querySelector('#remove-workspace-wallpaper').click();""")
        wait_for("!document.querySelector('#workspace > .trellis[data-wallpaper]')")
        javascript("document.querySelector('#workspace-choices [aria-current=true]').click()")
        wait_for("!!document.querySelector('#workspace > .trellis[data-wallpaper]')")
        close(reopened)

    @unittest.skipIf(WorkspaceWindow is None, "Install the Monitor runtime to check the embedded window")
    def test_native_minimap_drag_frames_the_rectangle_between_panels(self):
        if not self.app.arguments():
            self.skipTest("Run this module separately to initialize WebEngine with a program name")

        def panel(view):
            return {"kind": "panel", "id": view, "views": [view], "selected": view}

        def row(name, left, right, weights):
            return {"kind": "split", "id": name, "axis": "x", "weights": weights,
                    "children": [panel(left), panel(right)]}

        layout = {
            "schema": 1, "version": 1, "floating": [], "hidden": [],
            "root": {"kind": "split", "id": "rows", "axis": "y", "weights": [1, 1, 1], "children": [
                {"kind": "split", "id": "top", "axis": "x", "weights": [8, 3, 9], "children": [
                    panel("nodes"), {"kind": "stage", "id": "monitor-desktop"}, panel("timeline"),
                ]},
                panel("dbMeters"),
                row("bottom", "log", "profile", [3, 2]),
            ]},
            "views": {name: {"type": name} for name in ("nodes", "timeline", "dbMeters", "log", "profile")},
        }
        endpoint = "/api/workspaces"
        self.assertEqual(self.request("PUT", endpoint, {"revision": 0, "layout": layout})[0], 200)
        self.assertEqual(self.request("PUT", "/api/ui-settings", {"minimap": True})[0], 200)
        window = WorkspaceWindow(self.server.origin, self.server.token, self.app)
        self.addCleanup(sip.delete, window)
        window.show()
        window.load_workspace()
        browser = window.web_view.focusProxy()

        def javascript(source):
            return run_javascript(window.web_view.page(), source)

        def wait_for(source):
            deadline = monotonic() + 6
            while not javascript(source):
                self.assertLess(monotonic(), deadline, source)
                QTest.qWait(20)

        def center(target):
            x, y = javascript(f"""{{ const box = document.querySelector('{target}').getBoundingClientRect();
                [box.left + box.width / 2, box.top + box.height / 2]; }}""")
            return QPoint(round(x), round(y))

        camera = "parseFloat(document.querySelector('.minimap-camera')?.style.width)"
        outline = "document.querySelector('.minimap-selection')"
        wait_for("!!document.querySelector('.minimap-tile[data-view=log]')")
        first = center(".minimap-tile[data-view=nodes]")
        last = center(".minimap-tile[data-view=log]")
        mouse = Qt.MouseButton.LeftButton
        QTest.mouseClick(browser, mouse, pos=first)
        wait_for(f"Math.abs({camera} - 40) < 0.02")
        javascript("document.querySelector('.minimap-fit').click()")
        wait_for(f"{camera} === 100")

        desktop_tile = center(".minimap-desktop")
        for start, end in ((first, desktop_tile), (desktop_tile, first)):
            QTest.mousePress(browser, mouse, pos=start)
            QTest.mouseMove(browser, end, 30)
            wait_for(f"!{outline}.hidden && Math.abs(parseFloat({outline}.style.width) - 55) < 0.02")
            self.assertAlmostEqual(javascript(f"parseFloat({outline}.style.height)"), 100 / 3, delta=.02)
            QTest.mouseRelease(browser, mouse, pos=end)
            wait_for(f"{outline}.hidden && Math.abs({camera} - 55) < 0.02")
            javascript("document.querySelector('.minimap-fit').click()")
            wait_for(f"{camera} === 100")

        def select():
            QTest.mousePress(browser, mouse, pos=first)
            self.assertEqual(javascript(camera), 100)
            QTest.mouseMove(browser, last, 30)
            wait_for(f"!{outline}.hidden && Math.abs(parseFloat({outline}.style.width) - 60) < 0.02")
            self.assertAlmostEqual(javascript(f"parseFloat({outline}.style.height)"), 100, delta=.02)
            self.assertEqual(javascript(camera), 100)

        select()
        QTest.keyClick(browser, Qt.Key.Key_Escape)
        QTest.mouseRelease(browser, mouse, pos=last)
        wait_for(f"{outline}.hidden && {camera} === 100")

        select()
        # The pointer capture keeps the last panel as the endpoint when released outside the board.
        outside = QPoint(first.x(), last.y() + 35)
        QTest.mouseMove(browser, outside, 30)
        QTest.mouseRelease(browser, mouse, pos=outside)
        selected = f"{outline}?.hidden && Math.abs({camera} - 60) < 0.02"
        wait_for(selected)
        self.assertTrue(javascript("""(() => {
            const root = document.querySelector('#workspace > .trellis').getBoundingClientRect();
            const panel = document.querySelector('#workspace [data-trellis-part=surface][data-view=timeline]')
                .getBoundingClientRect();
            return panel.left < root.right && panel.right > root.right;
        })()"""))

        deadline = monotonic() + 6
        while True:
            resume = self.request("GET", endpoint)[1]["resume"] or {}
            area = resume.get("navigation", {}).get("area")
            if area and abs(area["w"] - .6) < 1e-6 and abs(area["h"] - 1) < 1e-6:
                break
            self.assertLess(monotonic(), deadline, "The minimap selection did not resume.")
            QTest.qWait(20)
        javascript("window.beforeSelectionReload = true")
        window.web_view.reload()
        wait_for(f"!window.beforeSelectionReload && ({selected})")
        javascript("document.querySelector('.minimap-fit').click()")
        wait_for(f"{camera} === 100")

    @unittest.skipIf(WorkspaceWindow is None, "Install the Monitor runtime to check the embedded window")
    def test_focus_view_exits_area_frame_before_enlarging_a_desktop_window(self):
        if not self.app.arguments():
            self.skipTest("Run this module separately to initialize WebEngine with a program name")
        layout = {
            "schema": 1, "version": 1, "root": {"kind": "stage", "id": "monitor-desktop"}, "hidden": [],
            "floating": [{"layer": "stage", "z": 1, "rect": {"x": .15, "y": .15, "w": .2, "h": .24},
                          "panel": {"kind": "panel", "id": "nodes", "views": ["nodes"], "selected": "nodes"}}],
            "views": {"nodes": {"type": "nodes"}},
            "navigation": {"area": {"x": .1, "y": .1, "w": .7, "h": .7}},
        }
        self.assertEqual(self.request("PUT", "/api/workspaces", {"revision": 0, "layout": layout})[0], 200)
        self.assertEqual(self.request("PUT", "/api/ui-settings", {"minimap": True})[0], 200)
        window = WorkspaceWindow(self.server.origin, self.server.token, self.app)
        self.addCleanup(sip.delete, window)
        window.resize(900, 650)
        window.show()
        window.load_workspace()
        page = window.web_view.page()
        focus = "document.querySelector('#workspace [data-view=nodes] .focus-view:not([hidden])')"
        camera = "parseFloat(document.querySelector('.minimap-camera')?.style.width)"

        def wait_for(source):
            deadline = monotonic() + 6
            while not run_javascript(page, source):
                self.assertLess(monotonic(), deadline, source)
                QTest.qWait(20)

        wait_for(f"!!{focus} && {camera} === 70")
        run_javascript(page, f"{focus}.click()")
        wait_for(f"{camera} === 100")
        self.assertEqual(run_javascript(page, "parseFloat(document.querySelector('.minimap-tile').style.width)"), 20)

        wait_for(f"!!{focus}")
        run_javascript(page, f"{focus}.click()")
        wait_for("parseFloat(document.querySelector('.minimap-tile').style.width) === 96")
        self.assertEqual(run_javascript(page, camera), 100)

    @unittest.skipIf(WorkspaceWindow is None, "Install the Monitor runtime to check the embedded window")
    def test_native_monitor_toggles_fullscreen_and_keeps_a_compact_top_bar(self):
        if not self.app.arguments():
            self.skipTest("Run this module separately to initialize WebEngine with a program name")
        window = WorkspaceWindow(self.server.origin, self.server.token, self.app)
        self.addCleanup(sip.delete, window)
        window.resize(700, 500)
        window.show()
        window.activateWindow()
        window.load_workspace()
        page = window.web_view.page()
        browser = window.web_view.focusProxy()
        toggle = "document.querySelector('#workspace-fullscreen')"

        def wait_until(predicate):
            deadline = monotonic() + 6
            while not predicate():
                self.assertLess(monotonic(), deadline, "Monitor did not update its window state.")
                QTest.qWait(20)

        def wait_fullscreen(active):
            pressed = json.dumps(str(active).lower())
            wait_until(lambda: window.isFullScreen() == active
                       and run_javascript(page, f"{toggle}.getAttribute('aria-pressed') === {pressed}"))
            self.assertEqual(run_javascript(page, bar_heights), [32, 32])

        def click_fullscreen():
            wait_until(lambda: run_javascript(page, "innerWidth") == browser.width())
            x, y = run_javascript(page, f"""{{ const box = {toggle}.getBoundingClientRect();
                [box.x + box.width / 2, box.y + box.height / 2]; }}""")
            QTest.mouseClick(browser, Qt.MouseButton.LeftButton, pos=QPoint(round(x), round(y)))

        bar_heights = """[...document.querySelectorAll('.masthead, .workspace-status-bar')]
            .map(bar => bar.getBoundingClientRect().height)"""
        wait_until(lambda: run_javascript(page, "!document.querySelector('#open-navigation')?.disabled "
                                               "&& !!document.querySelector('#workspace > .trellis')"))
        self.assertEqual(run_javascript(page, bar_heights), [32, 32])
        run_javascript(page, "window.fullscreenFixture = document.querySelector('#workspace > .trellis');")
        normal_size = window.size()
        browser.setFocus()
        QTest.keyClick(browser, Qt.Key.Key_F11)
        wait_fullscreen(True)
        click_fullscreen()
        wait_fullscreen(False)
        self.assertEqual(window.size(), normal_size)

        window.showMaximized()
        wait_until(window.isMaximized)
        click_fullscreen()
        wait_fullscreen(True)
        QTest.keyClick(browser, Qt.Key.Key_F11)
        wait_fullscreen(False)
        self.assertTrue(window.isMaximized())
        self.assertTrue(run_javascript(page, "window.fullscreenFixture === document.querySelector('#workspace > .trellis')"))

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
        self.assertTrue(javascript("!!document.querySelector('#workspace > .trellis[data-has-stage]')"))

        def wait_for(source):
            deadline = monotonic() + 5
            while not javascript(source):
                self.assertLess(monotonic(), deadline, source)
                QTest.qWait(20)

        def open_panel(name):
            if javascript("document.querySelector('#workspace-sidebar').hidden"):
                javascript("document.querySelector('#workspace-sidebar-toggle').click()")
            wait_for("document.querySelector('#sidebar-navigation-status').hidden")
            return javascript(
                f"(() => {{ const name = {json.dumps(name)};"
                "const sidebar = document.querySelector('#workspace-sidebar');"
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
            return true;
        })()"""))
        wait_for("!!document.querySelector('[data-navigation-group=voice]')")
        self.assertTrue(javascript("""(() => {
            const toggle = document.querySelector('#workspace-sidebar-toggle');
            const sidebar = document.querySelector('#workspace-sidebar');
            const workspace = document.querySelector('#workspace');
            const width = workspace.clientWidth + sidebar.offsetWidth;
            const voice = sidebar.querySelector('[data-navigation-group=voice]');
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
        javascript("""document.querySelector('#workspace [role=tab][data-type=timeline]')
            .dispatchEvent(new MouseEvent('dblclick', { bubbles: true }));""")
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
        self.assertEqual(javascript("Array.from(document.querySelectorAll('[data-navigation-group=voice] button'), "
                                    "button => button.lastChild.textContent)"), ["SST", "TTS", "Voice cloning"])
        expected = ["Nodes", "Processes", "Timeline", "Log", "Diagnostics", "Routing", "Settings", "JevOS",
                    "File Explorer", "Bases", "Code Graph", "Supernote", "OCR", "Web Viewer", "Music Player",
                    "Kindroid Hannah", "dB Meters", "Profile", "Sound Control", "Local Model", "Cloud Model",
                    "SST", "TTS", "Voice cloning",
                    "Hermes Chat", "Hermes Settings", "New Codex panel", "Session Manager", "Agent Skills",
                    "Inbox", "Tasks", "Task Settings", "Color Themes"]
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

    @unittest.skipIf(WorkspaceWindow is None, "Install the Monitor runtime to check the embedded window")
    def test_native_workspace_resumes_and_map_opens_at_overview(self):
        if not self.app.arguments():
            self.skipTest("Run this module separately to initialize WebEngine with a program name")
        endpoint = "/api/workspaces"
        fixture = {"schema": 1, "version": 1, "floating": [], "hidden": []}
        room = {"kind": "panel", "id": "nodes-room", "views": ["nodes"], "selected": "nodes"}
        activity = {"kind": "panel", "id": "activity-room", "views": ["activity"], "selected": "activity"}
        inner = {"kind": "split", "id": "activity-split", "axis": "y", "weights": [.5, .5],
                 "children": [
                     {"kind": "panel", "id": "log", "views": ["log", "dbMeters"], "selected": "log"},
                     {"kind": "panel", "id": "timeline", "views": ["timeline"], "selected": "timeline"},
                 ]}
        layout = {
            **fixture,
            "root": {"kind": "split", "id": "calls-root", "axis": "x", "weights": [.5, .5],
                     "children": [room, activity]},
            "views": {"nodes": {"type": "nodes"}, "activity": {"type": "window-group", "title": "Activity"}},
            "monitorGroups": {
                "activity": {**fixture, "root": inner, "views": {
                    name: {"type": name} for name in ("log", "dbMeters", "timeline")
                }},
            },
        }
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
        self.assertEqual(self.request("PUT", "/api/ui-settings", {
            "theme": "midnight", "colors": {"surface": "#102030"},
        })[0], 200)
        self.monitor.snapshot["diagnostics"] = {"models": [], "modules": [], "jobs": [], "turns": [], "usage": {}}

        def open_window():
            current = WorkspaceWindow(self.server.origin, self.server.token, self.app)
            self.addCleanup(sip.delete, current)
            current.show()
            current.load_workspace()
            return current

        window = open_window()

        def javascript(source):
            return run_javascript(window.web_view.page(), source)

        def wait_for(source):
            deadline = monotonic() + 5
            while not javascript(source):
                self.assertLess(monotonic(), deadline, source)
                QTest.qWait(20)

        def wait_for_resume():
            deadline = monotonic() + 5
            while True:
                layout = self.request("GET", endpoint)[1]["resume"]
                if layout is not None:
                    return layout
                self.assertLess(monotonic(), deadline, "The working layout was not saved")
                QTest.qWait(20)

        def open_panel(name):
            if javascript("document.querySelector('#workspace-sidebar').hidden"):
                javascript("document.querySelector('#workspace-sidebar-toggle').click()")
            panel = f"[data-view={name.lower()}]"
            wait_for("document.querySelector('#sidebar-navigation-status').hidden")
            javascript(f"""[...document.querySelectorAll('#workspace-sidebar .launcher')]
                .find(button => button.lastChild.textContent === {json.dumps(name)}).click()""")
            wait_for(f"!!document.querySelector({json.dumps(panel)})")

        def wheel(selector, delta, mode=1):
            javascript(f"""(() => {{
                const target = document.querySelector({json.dumps(selector)});
                const rect = target.getBoundingClientRect();
                target.dispatchEvent(new WheelEvent('wheel', {{
                    bubbles: true, cancelable: true, ctrlKey: true, deltaY: {delta}, deltaMode: {mode},
                    clientX: rect.left + rect.width / 2, clientY: rect.top + rect.height / 2,
                }}));
            }})()""")

        def resize(split, key):
            javascript(f"""document.querySelector('[data-split={split}]')
                .dispatchEvent(new KeyboardEvent('keydown', {{key: {json.dumps(key)}, shiftKey: true}}))""")

        calls_tile = "#workspace-map [data-view=workspace-Calls] .workspace-tile"
        map_is_open = "!document.querySelector('#workspace-map').hidden"
        map_is_fit = map_is_open + " && !document.querySelector('#workspace-map .trellis[data-framed]')"
        live_fit = ("document.querySelector('#workspace-map')?.hidden === true"
                    " && document.querySelector('#workspace-name span').textContent === 'Calls'"
                    " && !!document.querySelector('#workspace [data-view=nodes]')"
                    " && !document.querySelector('#workspace .trellis[data-framed]')")
        tile_frame = "!!document.querySelector('#workspace-map [data-trellis-part=panel][data-framed]')"
        toggle_map = "document.querySelector('#workspace-map-button').click(); true"
        wait_for("document.querySelector('#workspace-map-button')?.disabled === false")
        javascript(toggle_map)
        wait_for(map_is_fit)
        self.assertTrue(javascript("document.querySelectorAll('#workspace .monitor-view').length === 0"
                                   " && document.querySelectorAll('#workspace-map .workspace-tile').length === 3"
                                   " && document.querySelector('#workspace-map .workspace-tile-diagram span') !== null"))
        self.assertEqual(javascript("document.querySelector('#workspace-name span').textContent"), "Default")
        resize("map-root", "ArrowRight")
        wheel(calls_tile, -3)
        wait_for(map_is_open + " && !!document.querySelector('#workspace-map .trellis[data-framed]')")
        QTest.qWait(350)
        wheel(calls_tile, -3)
        wait_for(tile_frame)
        QTest.qWait(350)
        wheel(calls_tile, -3)
        QTest.qWait(350)
        self.assertTrue(javascript(map_is_open))
        self.assertEqual(self.request("GET", endpoint)[1]["map"]["navigation"]["frame"], ["Calls", "Monitoring"])
        javascript("document.querySelector('#save-map').click(); true")
        wait_for("document.querySelector('#workspace-save-status').textContent === 'Map saved.'")
        saved_map = self.request("GET", endpoint)[1]["map"]
        self.assertNotIn("frame", saved_map["navigation"])
        self.assertNotEqual(saved_map["root"]["weights"], root["weights"])

        javascript(f"document.querySelector({json.dumps(calls_tile + ' button')}).click(); true")
        wait_for(live_fit)
        self.assertEqual(javascript("document.documentElement.dataset.theme"), "midnight")
        self.assertTrue(javascript("getComputedStyle(document.documentElement).getPropertyValue('--surface').trim() === '#102030'"))
        wheel("#workspace .trellis", 3)
        QTest.qWait(350)
        wheel("#workspace .trellis", 3)
        QTest.qWait(350)
        self.assertTrue(javascript(live_fit))
        nodes_box = "document.querySelector('#workspace [data-view=nodes]').getBoundingClientRect()"
        unzoomed_width = javascript(f"{nodes_box}.width")
        wheel("#workspace .trellis", 9.5, 0)
        self.assertAlmostEqual(javascript(f"{nodes_box}.width"), unzoomed_width, delta=1)

        tab = "#workspace [data-trellis-part=tabbar][data-panel=log] [data-view=dbMeters]"
        self.assertTrue(javascript(f"""(() => {{
            const tab = document.querySelector({json.dumps(tab)});
            const rect = tab.getBoundingClientRect();
            const pointer = {{bubbles: true, pointerId: 7, button: 0, buttons: 1,
                clientX: rect.left + rect.width / 2, clientY: rect.top + rect.height / 2}};
            tab.dispatchEvent(new PointerEvent('pointerdown', pointer));
            window.dispatchEvent(new PointerEvent('pointermove', {{...pointer, clientY: pointer.clientY + 80}}));
            return !!document.querySelector('.group-content .trellis[data-dragging]')
                && !document.querySelector({json.dumps(tab)});
        }})()"""))
        resize("activity-split", "ArrowDown")
        saved_group = wait_for_resume()["monitorGroups"]["activity"]["root"]
        weights = saved_group["weights"]
        self.assertNotEqual(weights, inner["weights"])
        self.assertEqual(saved_group["children"][0]["views"], ["log", "dbMeters"])
        javascript("window.dispatchEvent(new PointerEvent('pointercancel', {pointerId: 7}))")
        wait_for(f"!!document.querySelector({json.dumps(tab)})")

        open_panel("Diagnostics")
        floating_diagnostics = ("document.querySelector('#workspace-map')?.hidden === true && "
                                "!!document.querySelector('#workspace [data-trellis-part=panel][data-floating] "
                                "[role=tab][data-view=diagnostics]')")
        wait_for(floating_diagnostics)
        self.assertTrue(javascript("!document.querySelector('#workspace > .trellis[data-framed]')"))
        javascript("""document.querySelector('#workspace [data-trellis-part=tabbar][data-panel=nodes-room]')
            .dispatchEvent(new MouseEvent('dblclick', { bubbles: true }));""")
        framed_diagnostics = floating_diagnostics + " && !!document.querySelector('#workspace > .trellis[data-framed]')"
        wait_for(framed_diagnostics)
        javascript(toggle_map)
        wait_for(map_is_fit)
        javascript(toggle_map)
        wait_for(framed_diagnostics)
        self.assertEqual(self.request("GET", endpoint)[1]["layout"], layout)

        javascript(toggle_map)
        wait_for(map_is_fit)
        window.close()
        deadline = monotonic() + 8
        while window.isVisible():
            self.assertLess(monotonic(), deadline, "Monitor did not finish saving the layout before close")
            QTest.qWait(20)
        working = self.request("GET", endpoint)[1]["resume"]
        self.assertIn("diagnostics", working["views"])
        self.assertTrue(working["navigation"]["frame"])
        self.assertEqual(working["monitorGroups"]["activity"]["root"]["weights"], weights)

        window = open_window()
        wait_for(framed_diagnostics)
        self.assertEqual(javascript("document.querySelector('#workspace-name span').textContent"), "Calls")

        def load_workspace(name):
            javascript(f"""document.querySelector('#workspace-name').click();
                [...document.querySelectorAll('#workspace-choices button')]
                    .find(button => button.textContent === {json.dumps(name)}).click(); true""")

        load_workspace("Calls")
        wait_for(live_fit)
        self.assertFalse(javascript("!!document.querySelector('#workspace [data-view=diagnostics]')"))
        self.assertIsNone(self.request("GET", endpoint)[1]["resume"])
        open_panel("Diagnostics")
        javascript("""document.querySelector('#workspace-name').click();
            document.querySelector('#save-workspace-as').click();
            document.querySelector('#workspace-name-input').value = 'Custom';
            document.querySelector('#save-workspace').click(); true""")
        wait_for("document.querySelector('#workspace-name span').textContent === 'Custom'")
        self.assertIn("diagnostics", self.request("GET", endpoint)[1]["layout"]["views"])
        javascript("window.beforeWorkspaceReload = true")
        window.web_view.reload()
        wait_for(f"!window.beforeWorkspaceReload && ({floating_diagnostics}) && "
                 "document.querySelector('#workspace-name span').textContent === 'Custom'")
        load_workspace("Default")
        wait_for("document.querySelector('#workspace-name span').textContent === 'Default'")
        self.assertFalse(javascript("!!document.querySelector('#workspace [data-view=diagnostics]')"))
        revision = self.request("GET", endpoint)[1]["revision"]
        self.assertEqual(self.request("PUT", endpoint, {"revision": revision, "save_map": board})[0], 200)
        open_panel("Diagnostics")
        self.assertIn("diagnostics", wait_for_resume()["views"])
        self.assertIsNone(self.request("GET", endpoint)[1]["layout"])

        save_current = ("document.querySelector('#workspace-name').click();"
                        "document.querySelector('#save-current-workspace').click(); true")
        self.assertEqual(self.request("PUT", endpoint, {
            "revision": revision + 1, "name": "Other window", "layout": layout,
        })[0], 200)
        open_panel("Routing")
        wait_for("document.querySelector('#workspace-save-status').textContent.includes('active workspace changed')")
        self.assertEqual(javascript("document.querySelector('#workspace-name span').textContent"), "Default")
        self.assertIsNone(self.request("GET", endpoint)[1]["resume"])

        self.assertEqual(self.request("PUT", endpoint, {"revision": revision + 2, "select": "Default"})[0], 200)
        open_panel("Settings")
        QTest.qWait(350)
        self.assertIsNone(self.request("GET", endpoint)[1]["resume"])

        load_workspace("Calls")
        wait_for(live_fit)
        self.assertFalse(javascript("!!document.querySelector('#workspace [data-view=diagnostics]')"))
        javascript(save_current)
        wait_for("document.querySelector('#workspace-save-status').textContent === 'Workspace saved.'")
        page = window.web_view.page()
        self.assertEqual(page.url(), QUrl(self.server.origin + "/"))
        self.assertTrue(window.profile.isOffTheRecord())
        self.assertFalse(page.acceptNavigationRequest(QUrl("https://example.test/"), None, True))

        window.close()
        self.assertTrue(self.monitor.active)

    @unittest.skipIf(WorkspaceWindow is None, "Install the Monitor runtime to check the embedded window")
    def test_native_sidebar_reads_on_open_and_applies_only_explicit_navigation_saves(self):
        if not self.app.arguments():
            self.skipTest("Run this module separately to initialize WebEngine with a program name")
        path = self.server.navigation.path
        path.parent.mkdir(exist_ok=True)
        path.write_text(json.dumps({"schema": 1, "revision": 1, "groups": [
            {"id": "calls", "name": "Calls", "panels": ["sessions", "dbMeters"]},
            {"id": "watch", "name": "Watch", "panels": ["nodes", "retired"]},
        ]}), encoding="utf-8")
        layout = {"schema": 1, "version": 1, "floating": [], "hidden": [],
                  "root": {"kind": "panel", "id": "log-room", "views": ["log", "modules"], "selected": "modules"},
                  "views": {"log": {"type": "log"}, "modules": {"type": "modules"}}}
        self.assertEqual(self.request("PUT", "/api/workspaces", {
            "revision": 0, "name": "Logs", "layout": layout,
        })[0], 200)
        self.assertEqual(self.request("PUT", "/api/workspaces", {"revision": 1, "select": "Default"})[0], 200)
        reads = self.enterContext(patch.object(self.server.navigation, "read", wraps=self.server.navigation.read))
        window = WorkspaceWindow(self.server.origin, self.server.token, self.app)
        self.addCleanup(sip.delete, window)
        window.show()
        window.load_workspace()
        page = window.web_view.page()

        def javascript(source):
            return run_javascript(page, source)

        def wait_for(source):
            deadline = monotonic() + 5
            while not javascript(source):
                self.assertLess(monotonic(), deadline, source)
                QTest.qWait(20)

        wait_for("document.querySelector('#open-navigation')?.disabled === false")
        self.assertTrue(javascript("""document.querySelector('.masthead #workspace-sidebar-toggle')
            .nextElementSibling.matches('#open-navigation[aria-label="Open Navigation"]')"""))
        self.assertFalse(javascript("""!!document.querySelector('#open-modules, #workspace-sidebar #open-navigation')
            || /Voice Harness|Monitor workspace/i.test(document.querySelector('.masthead').textContent)"""))
        self.assertEqual(reads.call_count, 0)
        javascript("""window.navigationRequests = [];
            const fetchOriginal = window.fetch;
            window.fetch = (...args) => {
                if (['/api/navigation', '/api/module-catalog'].includes(args[0]))
                    navigationRequests.push(args[0] + ' ' + (args[1]?.method ?? 'GET'));
                return fetchOriginal(...args);
            };
            window.navClick = label =>
                [...document.querySelectorAll('.navigation-panel button')]
                    .find(button => (button.getAttribute('aria-label') ?? button.textContent) === label).click();
            window.navDrag = (from, to, after) => {
                const dataTransfer = new DataTransfer();
                const bounds = to.getBoundingClientRect();
                from.dispatchEvent(new DragEvent('dragstart', { bubbles: true, dataTransfer }));
                for (const type of ['dragover', 'drop'])
                    to.dispatchEvent(new DragEvent(type, { bubbles: true, cancelable: true, dataTransfer,
                        clientY: after ? bounds.bottom - 1 : bounds.top + 1 }));
            };
            document.querySelector('#open-navigation').click();""")
        wait_for("!!document.querySelector('.navigation-editor .add-shortcut:not(:disabled)')")
        self.assertTrue(javascript("document.querySelector('#workspace-sidebar').hidden"))
        self.assertEqual(reads.call_count, 1)
        javascript("""{ const search = document.querySelector('.navigation-panel input[type=search]');
            search.value = 'microphone';
            search.dispatchEvent(new Event('input'));
            const category = search.closest('.navigation-toolbar').querySelector('select');
            category.value = 'Chat';
            category.dispatchEvent(new Event('change')); }""")
        self.assertEqual(javascript("[...document.querySelectorAll('.module-results h3')].map(node => node.textContent)"),
                         ["dB Meters"])
        javascript("navClick('Open dB Meters')")
        wait_for("!!document.querySelector('[role=tab][data-type=dbMeters][data-focused]')")
        javascript("""document.querySelector('#open-navigation').click();
            document.querySelector('#workspace-sidebar-toggle').click();""")
        wait_for("document.querySelector('[data-navigation-group=calls] button')?.textContent.includes('Hannah')")
        wait_for("!!document.querySelector('[role=tab][data-type=navigation][data-focused]')")
        self.assertEqual(javascript("document.querySelectorAll('[role=tab][data-type=navigation]').length"), 1)
        javascript("""{ const search = document.querySelector('.navigation-panel input[type=search]');
            const category = search.closest('.navigation-toolbar').querySelector('select');
            category.value = '';
            category.dispatchEvent(new Event('change'));
            search.value = '';
            search.dispatchEvent(new Event('input')); }""")
        self.assertEqual(reads.call_count, 2)

        javascript("""window.navEdit = document.querySelector('.navigation-editor');
            window.navMenu = () => navEdit.querySelector('.navigation-popover:popover-open');
            window.navAction = label => [...navMenu().querySelectorAll('button')]
                .find(button => button.textContent === label).click();
            window.navGroup = id => navEdit.querySelector('[data-group="' + id + '"]');
            window.navGroups = () => [...navEdit.querySelectorAll('.navigation-group-heading [data-focus]')]
                .map(node => node.textContent);
            window.navEntries = id => [...navGroup(id).querySelectorAll('.navigation-shortcut button')];
            window.navCatalog = id => navEdit.querySelector('[data-module="' + id + '"]');
            window.currentNavTitle = () => [...document.querySelectorAll('#navigation-groups summary')]
                .map(node => node.textContent);
            window.navName = value => {
                const input = navMenu().querySelector('input');
                input.value = value;
                input.form.requestSubmit();
            };""")
        wait_for("""{ const editor = navEdit.querySelector('.navigation-preview').getBoundingClientRect();
            const catalog = navEdit.querySelector('.navigation-catalog').getBoundingClientRect();
            editor.width > 0 && catalog.width > 0 && catalog.left + 1 >= editor.right; }""")
        self.assertTrue(javascript("""{ const catalog = navEdit.querySelector('.navigation-catalog');
            catalog.scrollHeight > catalog.clientHeight; }"""))

        self.assertTrue(javascript("navEntries('watch')[1].textContent.endsWith('retired (unavailable)')"))
        self.assertEqual(javascript("document.querySelectorAll('[data-navigation-group=watch] button').length"), 1)
        javascript("""navEntries('watch')[1].click();
            navAction('Remove shortcut');""")
        self.assertEqual(javascript("navEntries('watch').length"), 1)

        javascript("""navClick('Add SST to group');
            navAction('Add shortcut');
            const search = navEdit.querySelector('input[type=search]');
            search.value = 'microphone';
            search.dispatchEvent(new Event('input'));
            const category = navEdit.querySelector('.navigation-catalog select');
            category.value = 'Chat';
            category.dispatchEvent(new Event('change'));
            navDrag(navCatalog('dbMeters'), navEntries('calls')[1], false);""")
        self.assertEqual(javascript("navEntries('calls').length"), 4)
        self.assertEqual(javascript("""[...navEdit.querySelectorAll('.module-results li')].map(row => row.dataset.module)"""),
                         ["dbMeters"])
        javascript("""navEntries('calls')[1].dispatchEvent(new MouseEvent('contextmenu', { cancelable: true }));
            navAction('Rename…');
            navName('Mic levels');""")
        self.assertTrue(javascript("navEntries('calls')[1].textContent.endsWith('Mic levels')"))
        self.assertTrue(javascript("navEntries('calls')[2].textContent.endsWith('dB Meters')"))

        javascript("""navGroup('watch').querySelector('.navigation-disclosure').click();
            navDrag(navCatalog('dbMeters'), navGroup('watch').firstChild, true);""")
        self.assertEqual(javascript("navEntries('watch').length"), 2)
        self.assertEqual(javascript("navGroup('watch').querySelector('.navigation-disclosure').ariaExpanded"), "true")

        javascript("""navEntries('calls')[2].click();
            navAction('Move to group…');
            navMenu().querySelector('select').value = 'watch';
            navAction('Move shortcut');
            navClick('New group');
            navName('Scratch');""")
        self.assertIn("Scratch", javascript("navGroups()"))
        javascript("""window.scratchId = [...navEdit.querySelectorAll('[data-group]')].at(-1).dataset.group;
            navDrag(navCatalog('dbMeters'), navGroup(scratchId).firstChild, true);
            navDrag(navEntries('calls')[2], navGroup(scratchId).firstChild, true);""")
        self.assertTrue(javascript("navEntries(scratchId)[1].textContent.endsWith('SST')"))
        javascript("""navDrag(navEntries(scratchId)[1], navGroup('calls').firstChild, true);
            navGroup(scratchId).querySelector('[data-focus]').click();
            navAction('Delete group');""")
        self.assertNotIn("Scratch", javascript("navGroups()"))
        self.assertTrue(javascript("!navCatalog('dbMeters').querySelector('.add-shortcut').disabled"))

        javascript("""navGroup('calls').querySelector('[data-focus]').click();
            navAction('Rename…');
            navName('Voice desk');
            navDrag(navGroup('calls').querySelector('[data-focus]'), navGroup('watch').firstChild, true);
            navDrag(navEntries('calls')[2], navEntries('calls')[0].parentNode, false);""")
        self.assertEqual(javascript("navGroups()"), ["Watch", "Voice desk"])
        self.assertTrue(javascript("navEntries('calls')[0].textContent.endsWith('SST')"))

        javascript("""navEntries('calls')[1].click();
            navAction('Remove shortcut');""")
        self.assertEqual(javascript("currentNavTitle()"), ["Calls", "Watch"])
        self.assertEqual(reads.call_count, 2)

        with patch.object(self.server.navigation, "save", side_effect=OSError):
            javascript("navClick('Save navigation')")
            wait_for("document.querySelector('.navigation-panel [data-kind=error]')?.textContent.includes('save')")
        self.assertEqual(javascript("currentNavTitle()"), ["Calls", "Watch"])
        self.assertEqual(javascript("navGroups()"), ["Watch", "Voice desk"])
        javascript("navClick('Save navigation')")
        wait_for("currentNavTitle().join(',') === 'Watch,Voice desk'")
        self.assertEqual(javascript("""[...document.querySelectorAll('[data-navigation-group=watch] button')]
            .map(button => button.lastChild.textContent)"""), ["Nodes", "dB Meters", "dB Meters"])
        self.assertEqual(javascript("""[...document.querySelectorAll('[data-navigation-group=calls] button')]
            .map(button => button.lastChild.textContent)"""), ["SST", "Mic levels"])
        self.assertEqual(reads.call_count, 2)

        javascript("""navEntries('calls')[1].click();
            navAction('Remove shortcut');
            navClick('Discard changes');""")
        self.assertTrue(javascript("navEntries('calls')[1].textContent.endsWith('Mic levels')"))

        javascript("""document.querySelector('[data-navigation-group=calls] [data-panel=dbMeters]').click()""")
        wait_for("!!document.querySelector('[role=tab][data-type=dbMeters][data-focused]')")
        javascript("""document.querySelector('[data-navigation-group=calls] [data-panel=sst]').click()""")
        wait_for("!!document.querySelector('[role=tab][data-type=sst][data-focused]')")
        javascript("""document.querySelector('[data-navigation-group=watch] [data-panel=dbMeters]').click()""")
        wait_for("!!document.querySelector('[role=tab][data-type=dbMeters][data-focused]')")
        self.assertEqual(javascript("document.querySelectorAll('[role=tab][data-type=dbMeters]').length"), 1)

        javascript("""document.querySelector('#workspace-name').click();
            [...document.querySelectorAll('#workspace-choices button')]
                .find(button => button.textContent === 'Logs').click();""")
        wait_for("document.querySelector('#workspace-name span').textContent === 'Logs'")
        self.assertTrue(javascript("""!!document.querySelector('[role=tab][data-type=log]')
            && !document.querySelector('[role=tab][data-type=modules]')"""))
        self.assertEqual(javascript("currentNavTitle()"), ["Watch", "Voice desk"])
        self.assertEqual(reads.call_count, 2)
        javascript("document.querySelector('#workspace-map-button').click()")
        wait_for("!document.querySelector('#workspace-map').hidden")
        javascript("document.querySelector('#open-navigation').click()")
        wait_for("""document.querySelector('#workspace-map').hidden
            && !!document.querySelector('[role=tab][data-type=navigation]')""")
        javascript("""const toggleNavSidebar = document.querySelector('#workspace-sidebar-toggle');
            toggleNavSidebar.click();
            toggleNavSidebar.click();""")
        wait_for("document.querySelector('#sidebar-navigation-status').hidden")
        self.assertEqual(reads.call_count, 3)
        self.assertEqual(javascript("navigationRequests"), [
            "/api/module-catalog GET", "/api/navigation GET", "/api/navigation GET",
            "/api/navigation PUT", "/api/navigation PUT", "/api/navigation GET",
        ])
        window.close()

    def test_only_the_local_browser_session_can_read_or_mutate_monitor_state(self):
        self.assertEqual(self.request("GET", "/api/state", auth=False)[0], 403)
        self.assertEqual(self.request("PUT", "/api/routing", {}, headers={"Origin": "https://example.test"})[0], 403)
        self.assertEqual(self.request("GET", "/api/state", headers={"Host": "example.test"})[0], 403)
        self.assertEqual(self.request("PUT", "/api/stop", {})[0], 404)
        self.assertEqual(self.request("PUT", "/api/layout", {})[0], 404)
        self.assertEqual(self.request("GET", "/api/workspaces", auth=False)[0], 403)
        self.assertEqual(self.request("PUT", "/api/workspaces", {}, auth=False)[0], 403)
        self.assertEqual(self.monitor.commands, [])
