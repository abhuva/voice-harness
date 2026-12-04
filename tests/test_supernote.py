from base64 import b64decode, b64encode
from contextlib import closing, contextmanager
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.util import find_spec
import json
import os
from pathlib import Path
import sqlite3
import subprocess
from tempfile import TemporaryDirectory
from threading import Event, Thread
from time import monotonic, sleep
import unittest
from unittest.mock import Mock

from voice_harness.contracts import VoiceError
from voice_harness.supernote_device import BrowseAccess, DeviceEntry, device_address
from voice_harness.supernote_import import SupernoteImport
from voice_harness.supernote_render import RenderError, RenderedPage, render_page
from voice_harness.supernote_store import SupernoteStore


ADDRESS = "192.168.10.2"


def fixture_note(*labels):
    """Create an X2-format notebook with a short ink stroke on each page."""
    data = bytearray(b"noteSN_FILE_VER_20260016")

    def block(payload):
        offset = len(data)
        data.extend(len(payload).to_bytes(4, "little"))
        data.extend(payload)
        return offset

    def metadata(**values):
        return block("".join(f"<{key}:{value}>" for key, value in values.items()).encode())

    header = metadata(APPLY_EQUIPMENT="N6", FILE_RECOGN_TYPE=1)
    big, remaining = divmod(1404 * 1872 - 24, 16384)
    small, tail = divmod(remaining, 128)
    bitmap = block(b"\x61\x17" + b"\x65\xff" * big + b"\x65\x7f" * small + bytes([0x65, tail - 1]))
    layer = metadata(LAYERNAME="MAINLAYER", LAYERTYPE="MARK", LAYERPROTOCOL="RATTA_RLE", LAYERBITMAP=bitmap)
    pages = {}
    for index, label in enumerate(labels, 1):
        recognized = block(b64encode(json.dumps({"elements": [{"type": "Text", "label": label}]}).encode()))
        pages[f"PAGE{index}"] = metadata(MAINLAYER=layer, LAYER1=0, LAYER2=0, LAYER3=0, BGLAYER=0,
                                          LAYERSEQ="MAINLAYER", RECOGNSTATUS=1, RECOGNTEXT=recognized)
    footer = metadata(FILE_FEATURE=header, **pages)
    data.extend(footer.to_bytes(4, "little"))
    return bytes(data)


def listing(*items):
    return ("<html><script>\nconst json = '" + json.dumps({"fileList": items}) + "';\n</script></html>").encode()


def item(name, uri, directory=False):
    return {"name": name, "uri": uri, "isDirectory": directory}


class FixtureDevice:
    def __init__(self):
        self.requests = []
        self.responses = {}
        self.before_headers = None

    def __enter__(self):
        fixture = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                fixture.requests.append(self.path)
                if fixture.before_headers and not fixture.before_headers(self):
                    return
                code, payload = fixture.responses.get(self.path, (404, b""))
                self.send_response(code)
                self.send_header("Content-Length", str(len(payload)))
                if code == 302:
                    self.send_header("Location", "http://127.0.0.1/redirected")
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, *_):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = Thread(target=self.server.serve_forever, kwargs={"poll_interval": .025}, daemon=True)
        self.thread.start()
        return self

    def __exit__(self, *_):
        self.server.shutdown()
        self.thread.join()
        self.server.server_close()

    def client(self, **options):
        return BrowseAccess(lambda _host, _port, timeout: HTTPConnection(
            "127.0.0.1", self.server.server_port, timeout=timeout), **options)


class BrowseAccessTests(unittest.TestCase):
    def test_device_address_limits_reads_to_the_entered_private_ipv4_host(self):
        self.assertEqual(device_address("http://192.168.10.2:8089/"), ADDRESS)
        self.assertEqual(device_address(" 10.1.1.3 "), "10.1.1.3")
        for value in ("127.0.0.1", "100.64.1.2", "8.8.8.8", "192.168.10.2:8000", "http://localhost",
                      "http://192.168.10.2@127.0.0.1", "http://192.168.10.2/anything", "https://192.168.10.2"):
            with self.subTest(value=value), self.assertRaises(VoiceError):
                device_address(value)

    def test_lists_one_folder_validates_entries_and_fetches_encoded_note(self):
        with FixtureDevice() as fixture:
            fixture.responses["/Note"] = 200, listing(
                item("Résumé + test.note", "/Note/R%C3%A9sum%C3%A9+%2B+test.note"),
                item("Child", "/Note/Child/", True),
                item("outside.note", "/Elsewhere/outside.note"),
                item("other.note", "//192.168.10.89/Note/other.note"),
                item("bad/name.note", "/Note/bad%2Fname.note"),
                item("bad-query.note", "/Note/bad-query.note?get=1"),
                item("file.pdf", "/Note/file.pdf"),
            )
            path = "/Note/R%C3%A9sum%C3%A9%20%2B%20test.note"
            fixture.responses[path] = 200, b"synthetic notebook"
            adapter = fixture.client()
            entries = adapter.list_folder(ADDRESS, ("Note",), Event())
            self.assertEqual([entry.name for entry in entries], ["Child", "Résumé + test.note"])
            self.assertTrue(entries[0].trailing_slash)
            self.assertEqual(adapter.download(ADDRESS, entries[1], Event()), b"synthetic notebook")
            self.assertEqual(fixture.requests, ["/Note", path])

    def test_refuses_redirects_and_malformed_listings(self):
        with FixtureDevice() as fixture:
            fixture.responses["/"] = 302, b""
            with self.assertRaisesRegex(VoiceError, "did not provide"):
                fixture.client().list_folder(ADDRESS, (), Event())
            self.assertEqual(fixture.requests, ["/"])
            fixture.responses["/"] = 200, b"<html>not a tablet listing</html>"
            with self.assertRaisesRegex(VoiceError, "unreadable"):
                fixture.client().list_folder(ADDRESS, (), Event())

    def test_deadline_covers_headers_that_arrive_in_parts(self):
        with FixtureDevice() as fixture:
            def slowly_send_headers(handler):
                try:
                    handler.wfile.write(b"HTTP/1.1 200 OK\r\n")
                    for _ in range(10):
                        sleep(.08)
                        handler.wfile.write(b"X-Fixture: preview\r\n")
                    handler.wfile.write(b"\r\n")
                except OSError:
                    pass
                return False

            fixture.before_headers = slowly_send_headers
            with self.assertRaisesRegex(VoiceError, "transfer timed out"):
                fixture.client(transfer_timeout=.3).list_folder(ADDRESS, (), Event())


class SupernoteTests(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())) / "inbox.sqlite3"

    def wait(self, workflow):
        deadline = monotonic() + 10
        while monotonic() < deadline:
            state = workflow.current()
            if state["job"]["state"] != "running":
                return state
            sleep(.02)
        self.fail("Supernote did not reach a terminal state.")

    def launch(self, **kwargs):
        workflow = SupernoteImport(self.path, **kwargs)
        self.addCleanup(workflow.close)
        return workflow

    def browse_note(self, workflow):
        self.assertEqual(workflow.change({"action": "browse", "address": ADDRESS})["job"]["state"], "running")
        root = self.wait(workflow)
        self.assertEqual(root["job"]["count"], 1)
        workflow.change({"action": "folder", "entry": root["entries"][0]["id"]})
        folder = self.wait(workflow)
        self.assertTrue(folder["hasParent"])
        self.assertEqual(folder["folder"], "/Note")
        return folder["entries"][0]["id"]

    @unittest.skipUnless(find_spec("supernotelib"), "Install the Supernote renderer for the notebook fixture.")
    def test_real_parser_imports_reopens_deduplicates_and_replaces_the_synthetic_notebook(self):
        with FixtureDevice() as fixture:
            fixture.responses["/"] = 200, listing(item("Note", "/Note/", True))
            fixture.responses["/Note/"] = 200, listing(item("Fixture.note", "/Note/Fixture.note"))
            remote = "/Note/Fixture.note"
            fixture.responses[remote] = 200, fixture_note("First <iframe> page", "Second page")
            workflow = self.launch(device=fixture.client(), renderer=Mock(wraps=render_page))
            entry = self.browse_note(workflow)
            workflow.change({"action": "import", "entry": entry})
            state = self.wait(workflow)
            self.assertEqual(state["job"]["state"], "complete", state)
            self.assertEqual(state["job"]["count"], 2)
            note, = state["notes"]
            original = workflow.page(note["id"], note["revision"], 0)
            self.assertTrue(b64decode(original["image"]).startswith(b"\x89PNG\r\n\x1a\n"))
            self.assertEqual(original["text"], "First <iframe> page")
            workflow.change({"action": "import", "entry": entry})
            self.assertIn("already imported", self.wait(workflow)["job"]["message"])
            self.assertEqual(workflow.renderer.call_count, 1)
            workflow.close()

            reopened = self.launch(device=fixture.client(), renderer=Mock(wraps=render_page))
            self.assertEqual(reopened.current()["notes"], [note])
            self.assertEqual(reopened.current()["address"], ADDRESS)
            self.assertEqual(reopened.current()["entries"], [])
            read = {"action": "view", "note": note["id"], "revision": note["revision"], "index": 1}
            before = len(fixture.requests)
            reopened.change(read)
            self.assertEqual(self.wait(reopened)["preview"]["index"], 1)
            self.assertEqual(reopened.page(note["id"], note["revision"], 1)["text"], "Second page")
            reopened.change(read)
            self.wait(reopened)
            self.assertEqual(reopened.renderer.call_count, 1)
            self.assertEqual(len(fixture.requests), before)

            entry = self.browse_note(reopened)
            fixture.responses[remote] = 200, b"not a notebook"
            reopened.change({"action": "import", "entry": entry})
            failed = self.wait(reopened)
            self.assertEqual(failed["job"]["state"], "failed")
            self.assertEqual(failed["notes"], [note])
            fixture.responses[remote] = 200, fixture_note("Updated")
            reopened.change({"action": "import", "entry": entry})
            state = self.wait(reopened)
            fresh, = state["notes"]
            self.assertEqual(fresh["id"], note["id"])
            self.assertNotEqual(fresh["revision"], note["revision"])
            self.assertEqual(reopened.page(fresh["id"], fresh["revision"], 0)["text"], "Updated")
            with self.assertRaises(VoiceError):
                reopened.page(note["id"], note["revision"], 1)

    def test_cancel_keeps_progress_and_claims_each_operation_once_across_clients(self):
        entering, release = Event(), Event()
        device = Mock()
        device.list_folder.return_value = [DeviceEntry("Fixture.note", ("Fixture.note",), False)]
        device.download.return_value = b"synthetic input"

        def held_render(_data, _index, check):
            entering.set()
            release.wait(5)
            check()
            return RenderedPage(1, b"image", "")

        workflow = self.launch(device=device, renderer=held_render)
        workflow.change({"action": "browse", "address": ADDRESS})
        entry = self.wait(workflow)["entries"][0]["id"]
        operation = workflow.change({"action": "import", "entry": entry})
        try:
            self.assertTrue(entering.wait(3))
            self.assertEqual(workflow.current()["job"]["stage"], "Rendering")
            other = self.launch(device=Mock())
            self.assertEqual(other.current()["job"]["state"], "running")
            self.assertFalse(other.current()["canCancel"])
            with self.assertRaisesRegex(VoiceError, "already in progress"):
                workflow.change({"action": "import", "entry": entry})
            with self.assertRaisesRegex(VoiceError, "another Monitor"):
                other.change({"action": "browse", "address": ADDRESS})
            cancelled = workflow.change({"action": "cancel", "job": operation["job"]["id"]})
            self.assertEqual(cancelled["job"]["stage"], "Cancelling")
        finally:
            release.set()
        result = self.wait(workflow)
        self.assertEqual(result["job"]["state"], "cancelled")
        self.assertEqual(result["job"]["count"], 1)
        self.assertEqual(result["notes"], [])

    def test_marks_an_abandoned_operation_interrupted_on_restart_and_rejects_stale_entries(self):
        workflow = self.launch(device=Mock())
        workflow.store.remember(job={"id": "interrupted-fixture", "state": "running", "stage": "Downloading",
                                      "message": "Read is running.", "count": None})
        self.assertEqual(workflow.current()["job"]["state"], "interrupted")
        self.assertEqual(workflow.store.state()[0]["job"]["stage"], "Downloading")
        with self.assertRaises(VoiceError):
            workflow.change({"action": "import", "entry": "old-listing"})
        workflow.device.download.assert_not_called()

    def test_status_write_failure_leaves_previous_import_and_preview_available(self):
        device = Mock()
        device.list_folder.return_value = [DeviceEntry("Fixture.note", ("Fixture.note",), False)]
        device.download.return_value = b"previous"
        workflow = self.launch(device=device, renderer=lambda data, index, check: RenderedPage(1, b"image", data.decode()))
        workflow.change({"action": "browse", "address": ADDRESS})
        entry = self.wait(workflow)["entries"][0]["id"]
        pull = {"action": "import", "entry": entry}
        workflow.change(pull)
        previous = self.wait(workflow)["preview"]

        with workflow.store.database() as db:
            db.execute("""
                CREATE TRIGGER reject_completion BEFORE INSERT ON monitor
                WHEN NEW.key = 'job' AND json_extract(NEW.value, '$.state') = 'complete'
                BEGIN SELECT RAISE(ABORT, 'fixture status write failed'); END
            """)
        device.download.return_value = b"replacement"
        workflow.change(pull)
        failed = self.wait(workflow)
        self.assertEqual(failed["job"]["state"], "failed")
        self.assertEqual(failed["preview"], previous)
        self.assertEqual(workflow.page(previous["id"], previous["revision"], 0)["text"], "previous")

        with workflow.store.database() as db:
            db.execute("DROP TRIGGER reject_completion")
        workflow.change(pull)
        replacement = self.wait(workflow)
        self.assertEqual(replacement["job"]["state"], "complete")
        self.assertNotEqual(replacement["preview"]["revision"], previous["revision"])

    def test_cancel_releases_the_slot_while_waiting_for_response_headers(self):
        entered, release = Event(), Event()
        with FixtureDevice() as fixture:
            def hold_headers(_handler):
                entered.set()
                release.wait(5)
                return False

            fixture.before_headers = hold_headers
            workflow = self.launch(device=fixture.client())
            command = workflow.change({"action": "browse", "address": ADDRESS})
            try:
                self.assertTrue(entered.wait(2))
                started = monotonic()
                workflow.change({"action": "cancel", "job": command["job"]["id"]})
                self.assertEqual(self.wait(workflow)["job"]["state"], "cancelled")
                self.assertLess(monotonic() - started, 2)
            finally:
                release.set()
            fixture.before_headers = None
            fixture.responses["/"] = 200, listing()
            workflow.change({"action": "browse", "address": ADDRESS})
            self.assertEqual(self.wait(workflow)["job"]["state"], "complete")

    @unittest.skipUnless(find_spec("supernotelib"), "Install the Supernote renderer for the notebook fixture.")
    def test_child_rejects_a_malformed_file(self):
        with self.assertRaisesRegex(RenderError, "incomplete or unsupported"):
            render_page(b"not a notebook", 0, lambda: None)


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.parent = Path(self.enterContext(TemporaryDirectory()))
        self.path = self.parent / "supernote" / "inbox.sqlite3"

    def test_state_uses_one_read_snapshot_while_another_monitor_replaces_the_note(self):
        reader, writer = SupernoteStore(self.path), SupernoteStore(self.path)
        entry = DeviceEntry("Fixture.note", ("Fixture.note",), False)
        page = RenderedPage(1, b"image", "")
        writer.save("note", ADDRESS, entry, "original", b"first", page, job={"state": "complete", "id": "first"})
        with writer.database() as db:
            db.execute("PRAGMA journal_mode = WAL")
        seen = []
        original_database = reader.database

        @contextmanager
        def observed_database():
            def replace_between_reads(sql):
                if "FROM notebooks ORDER BY" in sql:
                    writer.save("note", ADDRESS, entry, "updated", b"second", page,
                                job={"state": "complete", "id": "second"})
                    seen.append("committed")

            with original_database() as db:
                db.set_trace_callback(replace_between_reads)
                yield db

        reader.database = observed_database
        status, notes = reader.state()
        self.assertEqual(seen, ["committed"])
        self.assertEqual(status["job"]["id"], "first")
        self.assertEqual(notes[0]["revision"], "original")
        self.assertEqual(writer.state()[1][0]["revision"], "updated")

    @unittest.skipUnless(os.name == "nt", "Windows ACL fixture")
    def test_existing_and_new_inbox_files_exclude_inherited_users_group(self):
        env = {**os.environ, "VOICE_HARNESS_TEST_ACL_ROOT": str(self.parent)}

        def powershell(script):
            prefix = "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8\n$ErrorActionPreference = 'Stop'\n"
            command = b64encode((prefix + script).encode("utf-16-le")).decode("ascii")
            result = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-EncodedCommand", command],
                                    env=env, capture_output=True, encoding="utf-8", errors="replace", timeout=10,
                                    creationflags=subprocess.CREATE_NO_WINDOW)
            self.assertEqual(result.returncode, 0, result.stderr)
            return result.stdout.strip()

        grant = subprocess.run(["icacls.exe", str(self.parent), "/grant", "*S-1-5-32-545:(OI)(CI)(RX)"],
                               capture_output=True, timeout=10, creationflags=subprocess.CREATE_NO_WINDOW)
        self.assertEqual(grant.returncode, 0, grant.stderr)
        self.path.parent.mkdir()
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("CREATE TABLE legacy (value TEXT)")
        before = powershell("""
            $db = Join-Path $env:VOICE_HARNESS_TEST_ACL_ROOT 'supernote/inbox.sqlite3'
            (Get-Acl -LiteralPath $db).Access.IdentityReference.Translate(
                [System.Security.Principal.SecurityIdentifier]).Value -contains 'S-1-5-32-545'
        """)
        self.assertEqual(before, "True")
        store = SupernoteStore(self.path)
        store.remember(address=ADDRESS)
        with store.claim():
            after = powershell("""
                $dir = Join-Path $env:VOICE_HARNESS_TEST_ACL_ROOT 'supernote'
                $acl = Get-Acl -LiteralPath $dir
                $acl.AreAccessRulesProtected
                foreach ($name in @('inbox.sqlite3', 'inbox.lock')) {
                    $file = Get-Acl -LiteralPath (Join-Path $dir $name)
                    $sids = $file.Access.IdentityReference.Translate([System.Security.Principal.SecurityIdentifier]).Value
                    $sids -contains 'S-1-5-32-545'
                }
            """)
        self.assertEqual(after.splitlines(), ["True", "False", "False"])
        self.assertEqual(store.state()[0]["address"], ADDRESS)
