from base64 import b64decode
from concurrent.futures import Future, ThreadPoolExecutor
import http.client
import json
import os
from pathlib import Path
from socket import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Barrier, Event, Thread, current_thread
from time import monotonic, sleep, time
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

from PyQt6 import sip
from PyQt6.QtCore import QPoint, Qt, QUrl
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication

from voice_harness.codex_activity import turn_snapshot, turn_view, update_delta, update_item
from voice_harness.codex_bridge import CodexBridge
from voice_harness.codex_rpc import CodexRpc, CodexRpcError, codex_executable
from voice_harness.codex_service import CodexServer, LOCAL_PROOF, key_file
from voice_harness.codex_sessions import CodexSession
from voice_harness.codex_startup import CodexStartup
from voice_harness import codex_worktrees
from voice_harness.contracts import VoiceError
from voice_harness.task_workers import CodexStopUnconfirmed, CodexTaskWorker, CodexTransportError
from voice_harness.workspace_app import WorkspaceServer

try:
    from voice_harness.workspace_window import WorkspaceWindow
except ImportError:
    WorkspaceWindow = None


FIXTURE = Path(__file__).with_name("fixtures") / "codex_app_server.py"
IMAGE_URL = ("data:image/png;base64,"
             "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR4nGP4z8DwHwAFAAH/iZk9HQAAAABJRU5ErkJggg==")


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
    @classmethod
    def setUpClass(cls):
        if WorkspaceWindow is not None:
            cls.app = QApplication.instance() or QApplication(["voice-harness-codex-tests"])

    def setUp(self):
        directory = self.enterContext(TemporaryDirectory())
        self.root = Path(directory)
        self.project = self.root / "project"
        self.project.mkdir()
        self.var = self.root / "var"
        self.var.mkdir()
        self.history = self.var / "fixture-history"
        self.history.mkdir()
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
                                             [sys.executable, str(FIXTURE.resolve()), "--history", str(self.history)],
                                             ("127.0.0.1", 0)))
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

    def git(self, directory, *arguments):
        return subprocess.run(
            ["git", "-C", str(directory), "-c", "user.name=Codex Fixture",
             "-c", "user.email=codex@example.test", "-c", "commit.gpgsign=false",
             "-c", f"core.hooksPath={os.devnull}", *arguments],
            check=True, capture_output=True, encoding="utf-8", timeout=8,
        ).stdout.strip()

    def init_project_git(self):
        self.git(self.project, "init", "--initial-branch=main")
        self.git(self.project, "config", "core.autocrlf", "false")
        (self.project / "shared.txt").write_text("Base text\n", encoding="utf-8")
        (self.project / ".gitignore").write_text("local-only.tmp\n", encoding="utf-8")
        self.git(self.project, "add", ".")
        self.git(self.project, "commit", "-m", "Fixture base")
        return self.git(self.project, "rev-parse", "HEAD")

    def isolated_settings(self, root=None):
        return {"id": uuid4().hex, "root": root or str(self.project), "worktree": True,
                "model": "fixture", "effort": "low", "access": "restricted"}

    def skill_fixture(self, directory, name):
        skill = directory / name / "SKILL.md"
        skill.parent.mkdir(parents=True)
        text = (f"---\nname: {name}\ndescription: Fixture skill for browsing.\nlicense: MIT\n---\n\n"
                "## Fixture instructions\n\nUse the **fixture**. <img src=x>\n")
        skill.write_text(text, encoding="utf-8")
        return text

    def test_agent_skills_scope_discovery_and_load_only_the_selected_definition(self):
        self.init_project_git()
        endpoint = "/api/codex/local/skills"
        _, local_id = self.create("/api/codex/local/sessions")
        worktree = self.isolated_settings()
        status, response = self.request("PUT", "/api/codex/local/sessions", worktree)
        self.assertEqual(status, 200, response)
        committed_checkout = f"session:{worktree['id']}"
        local_checkout = f"session:{local_id}"
        code, targets = self.request("GET", endpoint)
        self.assertEqual(code, 200)
        self.assertIn(committed_checkout, [target["id"] for target in targets["sessions"] if target["worktree"]])

        text = self.skill_fixture(self.project / ".agents" / "skills", "disabled-skill")
        self.skill_fixture(self.history / "skills", "personal-skill")
        code, catalog = self.request("PUT", endpoint, {"target": local_checkout})
        self.assertEqual(code, 200, catalog)
        self.assertEqual(Path(catalog["root"]), self.project.resolve())
        skills = {skill["name"]: skill for skill in catalog["skills"]}
        self.assertEqual(set(skills), {"disabled-skill", "personal-skill"})
        self.assertFalse(skills["disabled-skill"]["enabled"])
        self.assertNotIn("text", skills["disabled-skill"])
        selection = {"target": local_checkout, "skill": skills["disabled-skill"]["id"]}
        code, result = self.request("PUT", endpoint, selection)
        self.assertEqual(code, 200, result)
        self.assertEqual(result["skill"]["text"], text)
        self.assertEqual(result["skill"]["dependencies"]["tools"][0]["value"], "fixture")
        self.assertEqual(self.request("PUT", endpoint, {**selection, "skill": str(self.project)})[0], 400)
        self.assertEqual(self.request("PUT", endpoint, {**selection, "target": committed_checkout})[0], 409)
        code, result = self.request("PUT", endpoint, {"target": committed_checkout})
        self.assertEqual(code, 200, result)
        self.assertEqual([skill["name"] for skill in result["skills"]], ["personal-skill"])
        self.assertEqual(self.request("GET", endpoint, key="x" * 43)[0], 403)

        remote = self.service.remote
        key = remote.key
        self.assertEqual(self.request("PUT", "/v1/skills", {"target": local_checkout}, key, remote)[0], 409)
        self.assertEqual(self.request("PUT", "/v1/skills", {"target": "default"}, key, remote)[0], 409)
        remote_project = {"target": "project:Project"}
        code, listing = self.request("PUT", "/v1/skills", remote_project, key, remote)
        self.assertEqual(code, 200, listing)
        self.assertEqual([skill["name"] for skill in listing["skills"]], ["disabled-skill"])
        self.assertEqual(self.request("PUT", "/v1/skills", {**remote_project, "skill": skills["personal-skill"]["id"]},
                                      key, remote)[0], 409)
        code, result = self.request("PUT", "/v1/skills", {**remote_project, "skill": skills["disabled-skill"]["id"]},
                                    key, remote)
        self.assertEqual(code, 200, result)
        self.assertEqual(result["skill"]["text"], text)
        self.assertEqual(list(self.history.glob("*.json")), [])

    def test_remote_skill_definition_refuses_link_outside_the_checkout(self):
        skills = self.project / ".agents" / "skills"
        self.skill_fixture(skills, "project-skill")
        outside = self.root / "outside" / "SKILL.md"
        outside.parent.mkdir()
        outside.write_text("Outside checkout fixture.\n", encoding="utf-8")
        remote = self.service.remote
        endpoint = "/v1/skills"
        target = {"target": "project:Project"}
        code, result = self.request("PUT", endpoint, target, remote.key, remote)
        self.assertEqual(code, 200, result)
        self.assertEqual([skill["name"] for skill in result["skills"]], ["project-skill"])
        selection = {**target, "skill": result["skills"][0]["id"]}

        definition = skills / "project-skill" / "SKILL.md"
        definition.unlink()
        try:
            definition.symlink_to(outside)
        except OSError as exc:
            if sys.platform == "win32" and exc.winerror == 1314:
                self.skipTest("Creating a file symlink requires Windows Developer Mode or elevated privileges")
            raise

        code, result = self.request("PUT", endpoint, target, remote.key, remote)
        self.assertEqual(code, 200, result)
        self.assertEqual(result["skills"], [])
        self.assertEqual(self.request("PUT", endpoint, selection, remote.key, remote)[0], 409)

    def restart(self):
        self.service.remote.shutdown()
        self.service.shutdown()
        self.service.server_close()
        return self.start_service()

    def until(self, response, condition):
        deadline = monotonic() + 4
        while monotonic() < deadline:
            frame = response.readline()
            self.assertTrue(frame, "Codex stream ended")
            if frame.strip() and condition(snapshot := json.loads(frame)):
                return snapshot
        self.fail("Codex state did not arrive before the test deadline")

    def test_codex_file_links_are_scoped_to_the_local_session_project(self):
        _, ident = self.create("/api/codex/local/sessions")
        note = self.project / "Fixture Notes.md"
        note.write_text("# Details\n", encoding="utf-8")
        outside = self.root / "outside.md"
        outside.write_text("Outside project", encoding="utf-8")
        action = {"action": "follow-codex", "session": ident, "wiki": True, "destination": "Fixture Notes#Details"}
        code, result = self.request("PUT", "/api/editor", action)
        self.assertEqual(code, 200, result)
        self.assertEqual((result["name"], result["text"], result["fragment"]),
                         ("Fixture Notes.md", "# Details\n", "Details"))
        for destination, filename in (("Notes.v2", "Notes.v2.md"),
                                      ("README", "README.md"), ("Notes.txt", "Notes.txt")):
            with self.subTest(destination=destination):
                (self.project / filename).write_text("Fixture contents\n", encoding="utf-8")
                code, opened = self.request("PUT", "/api/editor", {**action, "destination": destination})
                self.assertEqual(code, 200, opened)
                self.assertEqual(opened["name"], filename)
        code, result_plain = self.request("PUT", "/api/editor", {
            **action, "wiki": False, "destination": "Notes.v2",
        })
        self.assertEqual(code, 409, result_plain)
        absolute = note.resolve().as_posix()
        for destination in (absolute, f"/{absolute}" if os.name == "nt" else note.name):
            code, opened = self.request("PUT", "/api/editor", {
                **action, "wiki": False, "destination": destination,
            })
            self.assertEqual(code, 200, (destination, opened))
            self.assertEqual(opened["document"], result["document"])
        for destination in ("../outside.md", "%2e%2e/outside.md", str(outside), "file:///outside.md"):
            self.assertEqual(self.request("PUT", "/api/editor", {**action, "destination": destination})[0], 409)
        self.assertEqual(self.request("PUT", "/api/editor", {**action, "session": uuid4().hex})[0], 409)
        self.assertEqual(self.request("PUT", "/api/editor", action, key="unauthorized")[0], 403)

    def test_isolated_sessions_edit_and_commit_the_same_file_independently(self):
        base = self.init_project_git()
        (self.project / "shared.txt").write_text("Uncommitted source edit\n", encoding="utf-8")
        self.git(self.project, "add", "shared.txt")
        (self.project / "local-only.tmp").write_text("Ignored fixture", encoding="utf-8")
        endpoint = "/api/codex/local/sessions"
        settings = [self.isolated_settings(), self.isolated_settings()]
        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(lambda request: self.request("PUT", endpoint, request), settings))
        sessions = []
        for code, result in results:
            self.assertEqual(code, 200, result)
            session = result["session"]
            sessions.append(session)
            root = Path(session["root"])
            self.assertEqual(root.parent, (self.var / "codex-worktrees").resolve())
            self.assertEqual(session["worktree"], {"base": base, "source": str(self.project.resolve()),
                                                  "pending": False})
            self.assertEqual(self.git(root, "branch", "--show-current"), session["branch"])
            self.assertEqual(self.git(root, "rev-parse", "HEAD"), base)
            self.assertEqual((root / "shared.txt").read_text(encoding="utf-8"), "Base text\n")
            self.assertFalse((root / "local-only.tmp").exists())
        first, second = sessions
        self.assertNotEqual(first["branch"], second["branch"])
        self.assertNotEqual(first["root"], second["root"])
        self.assertEqual(self.request("PUT", endpoint, settings[0]), (200, {"session": first}))
        paths = [f"{endpoint}/{session['id']}" for session in sessions]

        for path, value in zip(paths, ("First task", "Second task")):
            self.assertEqual(self.request("PUT", path + "/send", {
                "id": uuid4().hex, "text": f"Edit shared fixture: {value}",
            })[0], 202)
        for path, session, value in zip(paths, sessions, ("First task", "Second task")):
            with self.response("GET", path + "/events") as stream:
                approval = self.until(stream, lambda state: state["approvals"])["approvals"][0]["id"]
                self.assertEqual(self.request("PUT", path + "/approve", {"id": approval, "decision": "accept"})[0], 202)
                self.until(stream, lambda state: not state["session"]["active"])
            self.assertEqual((Path(session["root"]) / "shared.txt").read_text(encoding="utf-8"), value + "\n")

        self.git(first["root"], "add", "shared.txt")
        self.assertEqual(self.git(second["root"], "diff", "--cached", "--name-only"), "")
        for session, value in zip(sessions, ("First task", "Second task")):
            root = session["root"]
            self.git(root, "add", "shared.txt")
            self.git(root, "commit", "-m", value)
            self.assertEqual(self.git(root, "diff", "--name-only", base, "HEAD"), "shared.txt")
            self.assertEqual(self.git(root, "show", "HEAD:shared.txt"), value)
        self.assertEqual(self.git(self.project, "branch", "--show-current"), "main")
        self.assertEqual(self.git(self.project, "rev-parse", "HEAD"), base)
        self.assertEqual(self.git(self.project, "show", ":shared.txt"), "Uncommitted source edit")
        self.assertEqual((self.project / "shared.txt").read_text(encoding="utf-8"), "Uncommitted source edit\n")

        restarted = self.restart()
        with patch("voice_harness.codex_bridge.PORT", restarted.server_port):
            with self.response("GET", paths[0] + "/events") as stream:
                recovered = self.until(stream, lambda state: state["turns"])
                self.assertEqual(recovered["session"]["root"], first["root"])
                self.assertEqual(recovered["session"]["worktree"]["base"], base)
                self.assertEqual(self.request("PUT", paths[0] + "/send", {
                    "id": uuid4().hex, "text": "Edit shared fixture: First task follow-up",
                })[0], 202)
                approval = self.until(stream, lambda state: state["approvals"])["approvals"][0]["id"]
                self.assertEqual(self.request("PUT", paths[0] + "/approve",
                                              {"id": approval, "decision": "accept"})[0], 202)
                self.until(stream, lambda state: not state["session"]["active"])
        self.assertEqual((Path(first["root"]) / "shared.txt").read_text(encoding="utf-8"), "First task follow-up\n")
        self.assertEqual((Path(second["root"]) / "shared.txt").read_text(encoding="utf-8"), "Second task\n")

    def test_background_task_persists_result_and_refuses_interactive_authority(self):
        self.init_project_git()
        key = self.service.key
        settings = {**self.isolated_settings(), "backgroundTask": True}
        endpoint = "/v1/sessions"
        self.assertTrue(self.request("GET", "/v1/catalog", key=key, server=self.service)[1]["backgroundTasks"])
        self.assertEqual(self.request("PUT", endpoint, {**settings, "access": "full"}, key, self.service)[0], 409)
        code, result = self.request("PUT", endpoint, settings, key, self.service)
        self.assertEqual(code, 200, result)
        self.assertTrue(result["session"]["backgroundTask"])
        worktree = Path(result["session"]["root"])
        path = f"{endpoint}/{settings['id']}"
        self.assertEqual(self.request("PUT", path + "/send", {"id": uuid4().hex, "text": "Other turn"},
                                      key, self.service)[0], 409)
        request = {"id": settings["id"], "text": "Edit shared fixture: Background result"}
        self.assertEqual(self.request("PUT", path + "/send", request, key, self.service)[0], 202)
        deadline = monotonic() + 4
        while monotonic() < deadline:
            code, result = self.request("GET", path + "/task-result", key=key, server=self.service)
            if code == 200 and result["status"] == "completed":
                break
            sleep(.025)
        self.assertEqual(result["status"], "completed")
        self.assertIn("Fixture", result["summary"])
        restarted = self.restart()
        self.assertEqual(self.request("GET", path + "/task-result", key=key, server=restarted), (200, result))
        with self.response("GET", path + "/events", key=key, server=restarted) as stream:
            restored = self.until(stream, lambda frame: bool(frame["turns"]))
        self.assertIn("Fixture", json.dumps(restored["turns"]))
        self.git(worktree, "switch", "-c", "fixture-changed-branch")
        self.assertEqual(self.request("GET", path + "/location", key=key, server=restarted)[0], 409)
        self.assertEqual(self.request("GET", path + "/task-result", key=key, server=restarted), (200, result))
        self.assertEqual((self.project / "shared.txt").read_text("utf-8"), "Base text\n")

    def test_task_worker_uses_the_restricted_service_and_reports_its_isolated_changes(self):
        revision = self.init_project_git()
        worker = CodexTaskWorker(self.root)
        key, stages = uuid4().hex, []
        with (patch("voice_harness.task_workers.PORT", self.service.server_port),
              patch.object(worker.bridge.startup, "ensure")):
            result = worker.run(key, {"repository": str(self.project), "title": "Fixture task",
                                     "brief": "Edit shared fixture: Worker output\n" + chr(0x1F680) * 5500,
                                     "previousSessions": []},
                                Event(), stages.append)
        self.assertEqual((result["revision"], result["session"], result["hasChanges"]), (revision, key, True))
        self.assertIn("shared.txt", result["summary"])
        self.assertIn("Preparing an isolated Git worktree.", stages)
        self.assertEqual((Path(result["worktree"]) / "shared.txt").read_text("utf-8"), "Worker output\n")
        self.assertEqual((self.project / "shared.txt").read_text("utf-8"), "Base text\n")

    def test_background_task_refuses_unexpected_mcp_server_before_turn_start(self):
        self.init_project_git()
        key, settings = self.service.key, {**self.isolated_settings(), "backgroundTask": True}
        code, result = self.request("PUT", "/v1/sessions", settings, key, self.service)
        self.assertEqual(code, 200, result)
        root = Path(result["session"]["root"])
        (root / "fixture-unexpected-mcp").touch()
        path = f"/v1/sessions/{settings['id']}"
        data = {"id": settings["id"], "text": "Edit shared fixture: Should never run"}
        self.assertEqual(self.request("PUT", path + "/send", data, key, self.service)[0], 202)
        with self.response("GET", path + "/events", key=key, server=self.service) as stream:
            stopped = self.until(stream, lambda frame: bool(frame["turns"]) and not frame["session"]["active"])
        self.assertIn("available MCP server", stopped["notice"])
        self.assertEqual((root / "shared.txt").read_text("utf-8"), "Base text\n")

    def test_background_stop_before_send_persists_a_receipt(self):
        self.init_project_git()
        key, settings = self.service.key, {**self.isolated_settings(), "backgroundTask": True}
        self.assertEqual(self.request("PUT", "/v1/sessions", settings, key, self.service)[0], 200)
        path = f"/v1/sessions/{settings['id']}"
        self.assertEqual(self.request("PUT", path + "/stop", {"id": settings["id"]}, key, self.service)[0], 202)
        self.assertEqual(self.request("PUT", path + "/send", {"id": settings["id"], "text": "Late send"},
                                      key, self.service)[0], 202)
        result = self.request("GET", path + "/task-result", key=key, server=self.service)[1]
        self.assertEqual(result["status"], "interrupted")
        restarted = self.restart()
        self.assertEqual(self.request("GET", path + "/task-result", key=key, server=restarted), (200, result))

    def test_background_completion_is_hidden_until_terminal_save_recovers(self):
        self.init_project_git()
        key, settings = self.service.key, {**self.isolated_settings(), "backgroundTask": True}
        self.assertEqual(self.request("PUT", "/v1/sessions", settings, key, self.service)[0], 200)
        saved = CodexSession.save

        def fail_terminal(session, record=None):
            if record and record.get("taskResult"):
                raise OSError("Fixture terminal write failed")
            saved(session, record)

        path = f"/v1/sessions/{settings['id']}"
        with patch.object(CodexSession, "save", fail_terminal), self.assertLogs("voice_harness.codex_sessions", "ERROR"):
            self.assertEqual(self.request("PUT", path + "/send", {"id": settings["id"], "text": "Fixture"},
                                          key, self.service)[0], 202)
            with self.response("GET", path + "/events", key=key, server=self.service) as stream:
                self.until(stream, lambda frame: bool(frame["turns"]) and not frame["session"]["active"])
            result = self.request("GET", path + "/task-result", key=key, server=self.service)[1]
        self.assertEqual(result["status"], "persistence_failed")
        manager = f"/v1/manager/{settings['id']}/settings"
        self.assertEqual(self.request("PUT", manager, {"favorite": True}, key, self.service)[0], 200)
        recovered = self.request("GET", path + "/task-result", key=key, server=self.service)[1]
        self.assertEqual(recovered["status"], "completed")
        restarted = self.restart()
        self.assertEqual(self.request("GET", path + "/task-result", key=key, server=restarted), (200, recovered))
        self.assertTrue(self.request("GET", "/v1/sessions", key=key, server=restarted)[1]["sessions"][0]["favorite"])

    def test_task_worker_polls_until_stop_is_confirmed_and_bounds_an_unconfirmed_stop(self):
        worker = CodexTaskWorker(self.root)
        key = uuid4().hex
        path = f"/v1/sessions/{key}"
        with patch.object(worker, "request", side_effect=[CodexTransportError("Fixture lost stop"), {"status": "running"},
                                                         {}, {"status": "interrupted"}]) as request:
            self.assertEqual(worker.confirm_stop(path, key, lambda _: None), {"status": "interrupted"})
        self.assertEqual([(call.args[0], call.args[1]) for call in request.call_args_list],
                         [("PUT", path + "/stop"), ("GET", path + "/task-result"),
                          ("PUT", path + "/stop"), ("GET", path + "/task-result")])
        with (patch.object(worker, "request", return_value={"status": "running"}),
              patch("voice_harness.task_workers.CODEX_STOP_SECONDS", .05),
              self.assertRaisesRegex(CodexStopUnconfirmed, "did not confirm")):
            worker.confirm_stop(path, key, lambda _: None)

    def test_transient_codex_status_failure_preserves_a_completed_result(self):
        worker = CodexTaskWorker(self.root)
        result = {"status": "completed", "summary": "Saved patch"}
        stages = []
        stop = Event()
        with (patch.object(stop, "wait"),
              patch.object(worker, "request", side_effect=[CodexTransportError("Fixture lost status"),
                                                           {"status": "persistence_failed"}, result])):
            self.assertEqual(worker.wait_for_result("/fixture", stop, stages.append), result)
        self.assertEqual(stages, ["Reconnecting to Codex for the task result.", "Waiting for Codex to save the task result."])

    def test_task_worker_refuses_old_background_service_before_sending(self):
        worker = CodexTaskWorker(self.root)
        with (patch.object(worker.bridge.startup, "ensure"),
              patch.object(worker, "request", return_value={"backgroundTasks": True}) as request,
              self.assertRaisesRegex(VoiceError, "Restart the local Codex service")):
            worker.run(uuid4().hex, {"previousSessions": []}, Event(), lambda _: None)
        self.assertEqual(request.call_args.args, ("GET", "/v1/catalog"))

    def test_isolated_task_branch_survives_failed_observation_and_legacy_records(self):
        self.init_project_git()
        endpoint = "/api/codex/local/sessions"
        settings = self.isolated_settings()
        code, result = self.request("PUT", endpoint, settings)
        self.assertEqual(code, 200, result)
        branch = result["session"]["branch"]
        path = f"{endpoint}/{settings['id']}"
        record_path = self.var / "codex-sessions" / f"{settings['id']}.json"
        prompt = {"id": uuid4().hex, "text": "Check the saved task branch"}

        with self.response("GET", path + "/events") as stream:
            with patch("voice_harness.codex_sessions.branch", return_value=""):
                self.assertEqual(self.request("PUT", path + "/send", prompt)[0], 202)
                live = self.until(stream, lambda state: state["approvals"])
            self.assertEqual(live["session"]["branch"], branch)
            self.assertEqual(self.request("PUT", path + "/stop", {"id": prompt["id"]})[0], 202)
            self.until(stream, lambda state: not state["session"]["active"])

        record = json.loads(record_path.read_text(encoding="utf-8"))
        self.assertEqual(record["worktree"].pop("branch"), branch)
        record["branch"] = ""
        record_path.write_text(json.dumps(record), encoding="utf-8")
        restarted = self.restart()
        with patch("voice_harness.codex_bridge.PORT", restarted.server_port):
            with self.response("GET", path + "/events") as stream:
                restored = self.until(stream, lambda state: state["turns"])
            self.assertEqual(restored["session"]["branch"], branch)

    def test_stop_reaches_active_isolated_turn_after_checkout_switches_branch(self):
        self.init_project_git()
        service, key = self.service.remote, self.service.remote.key
        settings = self.isolated_settings("Project")
        code, result = self.request("PUT", "/v1/sessions", settings, key=key, server=service)
        self.assertEqual(code, 200, result)
        path = f"/v1/sessions/{settings['id']}"
        root = result["session"]["root"]
        prompt = {"id": uuid4().hex, "text": "Wait for an interrupt"}
        with self.response("GET", path + "/events", key=key, server=service) as stream:
            self.assertEqual(self.request("PUT", path + "/send", prompt, key=key, server=service)[0], 202)
            self.until(stream, lambda state: state["approvals"])
            self.git(root, "switch", "--detach")
            self.assertEqual(self.request("GET", path + "/events", key=key, server=service)[0], 409)
            next_prompt = {**prompt, "id": uuid4().hex}
            code, denied = self.request("PUT", path + "/send", next_prompt, key=key, server=service)
            self.assertEqual(code, 409, denied)
            self.assertIn("back to its task branch", denied["error"])

            stop = {"id": prompt["id"]}
            with patch.dict(self.service.sessions.roots, {"Project": str(self.root)}):
                self.assertEqual(self.request("PUT", path + "/stop", stop, key=key, server=service)[0], 409)
            self.assertEqual(self.request("PUT", path + "/stop", {"id": next_prompt["id"]},
                                          key=key, server=service)[0], 409)
            self.assertEqual(self.request("PUT", path + "/stop", stop, key=key, server=service)[0], 202)
            interrupted = self.until(stream, lambda state: not state["session"]["active"])
            self.assertEqual(interrupted["turns"][-1]["status"], "interrupted")

    def test_isolated_worktree_setup_resumes_from_its_recorded_commit(self):
        endpoint = "/api/codex/local/sessions"
        settings = self.isolated_settings()
        self.assertEqual(self.request("PUT", endpoint, settings)[0], 409)
        self.assertEqual(self.request("GET", endpoint), (200, {"sessions": []}))
        base = self.init_project_git()
        subfolder = self.project / "subdirectory"
        subfolder.mkdir()
        self.assertEqual(self.request("PUT", endpoint, self.isolated_settings(str(subfolder)))[0], 409)

        def finish_git_before_interruption(*args):
            original(*args)
            raise VoiceError("Simulated interruption after checkout.")

        original = codex_worktrees.prepare
        with patch.object(codex_worktrees, "prepare", side_effect=finish_git_before_interruption):
            self.assertEqual(self.request("PUT", endpoint, settings)[0], 409)
        pending = self.request("GET", endpoint)[1]["sessions"][0]
        self.assertTrue(pending["worktree"]["pending"])
        self.assertEqual(self.request("GET", f"{endpoint}/{pending['id']}/events")[0], 409)
        (self.project / "shared.txt").write_text("New source commit\n", encoding="utf-8")
        self.git(self.project, "commit", "-am", "Advance source")
        restarted = self.restart()
        with patch("voice_harness.codex_bridge.PORT", restarted.server_port):
            file = Path(pending["root"]) / "shared.txt"
            file.write_text("Retained worktree edit\n", encoding="utf-8")
            self.assertEqual(self.request("PUT", endpoint, {"id": pending["id"]})[0], 409)
            self.assertEqual(file.read_text(encoding="utf-8"), "Retained worktree edit\n")
            file.write_text("Base text\n", encoding="utf-8")
            code, result = self.request("PUT", endpoint, {"id": pending["id"]})
            self.assertEqual(code, 200, result)
            recovered = result["session"]
            self.assertEqual(recovered["root"], pending["root"])
            self.assertEqual(recovered["worktree"]["base"], base)
            self.assertFalse(recovered["worktree"]["pending"])
            self.assertEqual(self.git(recovered["root"], "rev-parse", "HEAD"), base)

    def test_remote_isolated_tasks_use_the_registered_repository_on_the_service_host(self):
        base = self.init_project_git()
        service, key = self.service.remote, self.service.remote.key
        settings = self.isolated_settings("Project")
        self.assertEqual(self.request("PUT", "/v1/sessions", {**settings, "root": str(self.project)},
                                      key=key, server=service)[0], 409)
        code, result = self.request("PUT", "/v1/sessions", settings, key=key, server=service)
        self.assertEqual(code, 200, result)
        session = result["session"]
        self.assertEqual(session["worktree"]["base"], base)
        self.assertEqual(Path(session["root"]).parent, (self.var / "codex-worktrees").resolve())
        self.assertEqual(self.request("GET", "/api/codex/local/sessions"), (200, {"sessions": []}))
        with self.response("GET", f"/v1/sessions/{session['id']}/events", key=key, server=service) as stream:
            self.assertEqual(self.until(stream, lambda _: True)["session"], session)

    def test_multiple_sessions_approvals_stop_and_reconnect(self):
        base = "/api/codex/local/sessions"
        a, _ = self.create(base)
        b, _ = self.create(base, access="full")
        route = "/v1/processes"
        self.assertEqual(self.monitor.codex.local_processes()["sessions"], [])
        self.assertEqual(self.request("GET", route, key="x" * 43, server=self.service)[0], 403)
        self.assertEqual(self.request("GET", route, key=self.service.remote.key, server=self.service.remote)[0], 404)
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
            session_processes = self.monitor.codex.local_processes()["sessions"]
            self.assertEqual([process["state"] for process in session_processes], ["Waiting for approval"] * 2)
            live_pids = {process["pid"] for process in session_processes}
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
        idle = self.monitor.codex.local_processes()["sessions"]
        self.assertEqual({process["pid"] for process in idle}, live_pids)
        self.assertEqual([process["state"] for process in idle], ["Idle", "Idle"])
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

    def test_manager_cleans_only_verified_worktrees_and_keeps_history(self):
        self.init_project_git()
        settings = self.isolated_settings()
        sessions = "/api/codex/local/sessions"
        manager = "/api/codex/local/manager"
        endpoint = f"{manager}/{settings['id']}"
        chat = f"{sessions}/{settings['id']}"
        code, result = self.request("PUT", sessions, settings)
        self.assertEqual(code, 200, result)
        root = Path(result["session"]["root"])
        orphan = root.with_name("unmatched-checkout")
        orphan.mkdir()
        self.assertEqual(self.request("GET", manager)[1]["unmatched"], [str(orphan)])
        self.assertEqual(self.monitor.codex.local_worktree_root(settings["id"]), str(root))
        self.assertEqual(self.request("PUT", endpoint + "/settings", {"favorite": True})[0], 200)
        self.assertEqual(self.request("PUT", endpoint + "/remove", {})[0], 400)
        self.assertEqual(self.request("GET", endpoint + "/worktree")[1]["state"], "ready")

        ignored = root / "local-only.tmp"
        ignored.write_text("Synthetic ignored file")
        self.assertEqual(self.request("GET", endpoint + "/worktree")[1]["state"], "dirty")
        self.assertEqual(self.request("PUT", endpoint + "/remove", {"confirm": True})[0], 409)
        self.assertTrue(ignored.is_file())
        ignored.unlink()

        prompt = {"id": uuid4().hex, "text": "Edit shared fixture: Review and integrate"}
        with self.response("GET", chat + "/events") as stream:
            self.assertEqual(self.request("PUT", chat + "/send", prompt)[0], 202)
            waiting = self.until(stream, lambda state: state["approvals"])
            self.assertTrue(waiting["session"]["waiting"])
            self.assertEqual(self.request("PUT", endpoint + "/remove", {"confirm": True})[0], 409)
            self.assertEqual(self.request("PUT", endpoint + "/delete", {"confirm": True})[0], 409)
            approval = {"id": waiting["approvals"][0]["id"], "decision": "accept"}
            self.assertEqual(self.request("PUT", chat + "/approve", approval)[0], 202)
            self.until(stream, lambda state: not state["session"]["active"])
        self.git(root, "add", "shared.txt")
        self.git(root, "commit", "-m", "Finish fixture task")
        task_branch = result["session"]["branch"]
        self.assertEqual(self.request("GET", endpoint + "/worktree")[1]["state"], "commits")
        self.git(self.project, "merge", "--ff-only", task_branch)
        self.assertEqual(self.request("GET", endpoint + "/worktree")[1]["state"], "ready")
        self.assertEqual(self.request("PUT", endpoint + "/settings", {"done": True})[0], 200)

        # Model interruption after Git finishes and before the service commits the result.
        original = codex_worktrees.remove
        def finish_git_before_interruption(*args, **kwargs):
            original(*args, **kwargs)
            raise VoiceError("Simulated interruption after removal.")
        with patch.object(codex_worktrees, "remove", side_effect=finish_git_before_interruption):
            self.assertEqual(self.request("PUT", endpoint + "/remove", {"confirm": True})[0], 409)
        self.assertFalse(root.exists())
        self.assertTrue(orphan.is_dir())
        restarted = self.restart()
        with patch("voice_harness.codex_bridge.PORT", restarted.server_port):
            info = self.request("GET", manager)[1]["sessions"][0]
            self.assertTrue(info["favorite"] and info["done"] and info["worktree"]["removalPending"])
            code, removed = self.request("PUT", endpoint + "/remove", {"confirm": True})
            self.assertEqual(code, 200, removed)
            self.assertTrue(removed["session"]["worktree"]["removed"])
            self.assertEqual(self.git(self.project, "rev-parse", task_branch),
                             self.git(self.project, "rev-parse", "HEAD"))
            self.assertEqual(self.request("PUT", chat + "/send", prompt)[0], 409)
            with self.response("GET", chat + "/events") as stream:
                state = self.until(stream, lambda state: not state["loading"])
                self.assertTrue(state["session"]["readOnly"])
                self.assertIn("Fixture **reply**", json.dumps(state["turns"]))
            manager_service = restarted.sessions.management
            profile_call = manager_service.profile_call

            def lose_deletion_reply(method, parameters):
                profile_call(method, parameters)
                raise VoiceError("Simulated disconnection after transcript deletion.")

            with patch.object(manager_service, "profile_call", side_effect=lose_deletion_reply):
                self.assertEqual(self.request("PUT", endpoint + "/delete", {"confirm": True})[0], 409)
            self.assertTrue(self.request("GET", manager)[1]["sessions"][0]["deletionPending"])
            self.assertEqual(list(self.history.iterdir()), [])
            self.assertEqual(self.request("PUT", endpoint + "/delete", {"confirm": True})[0], 200)
            self.assertEqual(list(self.history.iterdir()), [])
            self.assertEqual(self.request("GET", sessions)[1]["sessions"], [])
            self.assertEqual(self.request("GET", chat + "/events")[0], 410)
            self.assertTrue(self.request("GET", manager)[1]["sessions"][0]["deleted"])

    def test_manager_refuses_checkout_shared_with_another_session(self):
        self.init_project_git()
        settings = self.isolated_settings()
        sessions = "/api/codex/local/sessions"
        endpoint = f"/api/codex/local/manager/{settings['id']}"
        code, result = self.request("PUT", sessions, settings)
        self.assertEqual(code, 200, result)
        root = result["session"]["root"]
        self.create(sessions, root=root)
        self.assertEqual(self.request("GET", endpoint + "/worktree")[1]["state"], "review")
        self.assertEqual(self.request("PUT", endpoint + "/remove", {"confirm": True})[0], 409)
        self.assertTrue(Path(root).is_dir())

    def test_manager_removal_serializes_late_session_registration(self):
        self.init_project_git()
        settings = self.isolated_settings()
        sessions = "/api/codex/local/sessions"
        endpoint = f"/api/codex/local/manager/{settings['id']}"
        code, result = self.request("PUT", sessions, settings)
        self.assertEqual(code, 200, result)
        root = result["session"]["root"]
        second = {**settings, "id": uuid4().hex, "root": root, "worktree": False}
        removal_claimed, competing_root_checked, proceed = Event(), Event(), Event()
        remove = codex_worktrees.remove
        root_for = self.service.sessions.root_for

        def delayed_remove(*args, **kwargs):
            removal_claimed.set()
            if not proceed.wait(3):
                raise VoiceError("Fixture timed out waiting for the competing session.")
            return remove(*args, **kwargs)

        def check_root(scope, value):
            path = root_for(scope, value)
            if path == root:
                competing_root_checked.set()
            return path

        with (ThreadPoolExecutor(2) as pool, patch.object(codex_worktrees, "remove", side_effect=delayed_remove),
              patch.object(self.service.sessions, "root_for", side_effect=check_root)):
            cleanup = pool.submit(self.request, "PUT", endpoint + "/remove", {"confirm": True})
            try:
                self.assertTrue(removal_claimed.wait(3))
                create = pool.submit(self.request, "PUT", sessions, second)
                self.assertTrue(competing_root_checked.wait(3))
            finally:
                proceed.set()
            self.assertEqual(cleanup.result(timeout=4)[0], 200)
            self.assertEqual(create.result(timeout=4)[0], 409)
        self.assertEqual([session["id"] for session in self.request("GET", sessions)[1]["sessions"]],
                         [settings["id"]])

    def test_manager_refuses_checkout_with_changes_hidden_by_git_index_flags(self):
        self.init_project_git()
        sessions = "/api/codex/local/sessions"
        for flag in ("assume-unchanged", "skip-worktree"):
            with self.subTest(flag=flag):
                settings = self.isolated_settings()
                endpoint = f"/api/codex/local/manager/{settings['id']}"
                code, result = self.request("PUT", sessions, settings)
                self.assertEqual(code, 200, result)
                root = Path(result["session"]["root"])
                self.git(root, "update-index", f"--{flag}", "shared.txt")
                changed = root / "shared.txt"
                changed.write_text("Hidden edit", encoding="utf-8")
                self.assertEqual(self.git(root, "status", "--porcelain"), "")
                self.assertEqual(self.request("GET", endpoint + "/worktree")[1]["state"], "review")
                self.assertEqual(self.request("PUT", endpoint + "/remove", {"confirm": True})[0], 409)
                self.assertEqual(changed.read_text(encoding="utf-8"), "Hidden edit")

    def test_manager_revalidates_git_registration_before_removing_checkout(self):
        self.init_project_git()
        settings = self.isolated_settings()
        sessions = "/api/codex/local/sessions"
        endpoint = f"/api/codex/local/manager/{settings['id']}"
        code, result = self.request("PUT", sessions, settings)
        self.assertEqual(code, 200, result)
        root = Path(result["session"]["root"])
        inspect = codex_worktrees.inspect

        def detach_after_inspection(*args):
            candidate = inspect(*args)
            self.assertEqual(candidate["state"], "ready")
            self.git(root, "switch", "--detach")
            return candidate

        with patch.object(codex_worktrees, "inspect", side_effect=detach_after_inspection):
            self.assertEqual(self.request("PUT", endpoint + "/remove", {"confirm": True})[0], 409)
        self.assertTrue((root / "shared.txt").is_file())

    def test_manager_archive_and_unsupported_deletion_preserve_the_session(self):
        chat, ident = self.create("/api/codex/local/sessions")
        endpoint = f"/api/codex/local/manager/{ident}"
        session = self.service.sessions.get("local", ident)
        session.connect()
        self.assertEqual(self.request("PUT", endpoint + "/settings", {"archived": True})[0], 200)
        with self.response("GET", chat + "/events") as stream:
            self.assertTrue(self.until(stream, lambda state: True)["session"]["readOnly"])
        manager = self.service.sessions.management
        unsupported = CodexRpcError({"code": -32601, "message": "Method not found"})
        with patch.object(manager, "profile_call", side_effect=unsupported):
            code, response = self.request("PUT", endpoint + "/delete", {"confirm": True})
        self.assertEqual(code, 409)
        self.assertIn("does not support", response["error"])
        self.assertFalse(session.info()["deletionPending"])
        self.assertTrue(session.info()["archived"])
        self.assertEqual(self.request("PUT", endpoint + "/settings", {"archived": False})[0], 200)
        self.assertFalse(session.info()["readOnly"])

    @unittest.skipIf(WorkspaceWindow is None, "Install the Monitor runtime to check the embedded window")
    def test_manager_search_favorite_focus_and_cleanup_in_monitor(self):
        if not self.app.arguments():
            self.skipTest("Run this module separately to initialize WebEngine with a program name")
        self.init_project_git()
        endpoint = "/api/codex/local/sessions"
        settings = self.isolated_settings()
        self.assertEqual(self.request("PUT", endpoint, {**settings, "name": "Cleanup fixture"})[0], 200)
        self.assertEqual(self.request("PUT", endpoint, {
            **settings, "id": uuid4().hex, "worktree": False, "name": "Another fixture",
        })[0], 200)
        usage_started, usage_release = Event(), Event()

        def delayed_usage():
            usage_started.set()
            usage_release.wait(14)
            return {"windows": []}

        self.enterContext(patch.object(self.service.sessions, "usage", side_effect=delayed_usage))
        self.addCleanup(usage_release.set)
        window = WorkspaceWindow(self.monitor.origin, self.monitor.token, self.app)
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

        def wait_for(source):
            deadline = monotonic() + 6
            while monotonic() < deadline:
                if javascript(source):
                    return
                QTest.qWait(30)
            self.fail(f"Monitor did not reach expected state: {source}")

        def click(label, selector=".codex-manager button"):
            text = "button.lastChild.textContent" if selector.startswith("#workspace-sidebar") else "button.textContent"
            find = (f"[...document.querySelectorAll({json.dumps(selector)})].find(button => "
                    f"{text} === {json.dumps(label)} && !button.hidden && !button.disabled)")
            wait_for(f"Boolean({find})")
            javascript(f"{find}.click()")

        wait_for("document.querySelector('#workspace-sidebar-toggle')?.disabled === false")
        javascript("document.querySelector('#workspace-sidebar-toggle').click()")
        click("New Codex panel", "#workspace-sidebar .launcher")
        wait_for("document.querySelectorAll('.codex-setup:not([hidden])').length === 1")
        click("Session Manager", "#workspace-sidebar .launcher")
        wait_for("document.querySelectorAll('.codex-manager-row').length === 2")
        javascript("const search = document.querySelector('.codex-manager input[type=search]');"
                   "search.value = 'cleanup'; search.dispatchEvent(new Event('input'))")
        wait_for("document.querySelectorAll('.codex-manager-row').length === 1")
        click("☆")
        wait_for("Boolean(document.querySelector('.codex-manager [aria-label^=\"Remove favorite\"]'))")
        javascript("document.querySelector('.codex-manager input[type=search]').value = '';"
                   "document.querySelector('.codex-manager input[type=search]').dispatchEvent(new Event('input'))")
        wait_for("document.querySelector('.codex-manager-row strong')?.textContent === 'Cleanup fixture'")
        javascript("""
            window.fixtureUsageTimers = 0;
            const originalTimer = window.setTimeout;
            window.setTimeout = (callback, delay, ...args) => {
              if (delay === 60000) window.fixtureUsageTimers++;
              return originalTimer(callback, delay, ...args);
            };
            const originalFetch = window.fetch;
            window.fetch = async (...args) => {
              const response = await originalFetch(...args);
              if (args[0].endsWith("/usage")) {
                const readJson = response.json.bind(response);
                response.json = async () => {
                  const data = await readJson();
                  window.fixtureUsageRead = true;
                  return data;
                };
              }
              return response;
            };
        """)
        click("Open", ".codex-manager-row:first-child button")
        wait_for("document.querySelectorAll('.codex-chat:not([hidden])').length === 1")
        deadline = monotonic() + 6
        while not usage_started.is_set() and monotonic() < deadline:
            QTest.qWait(20)
        self.assertTrue(usage_started.is_set())
        click("Open", ".codex-manager-row:first-child button")
        self.assertEqual(javascript("document.querySelectorAll('.codex-chat:not([hidden])').length"), 1)
        click("Worktrees")
        click("Review cleanup")
        wait_for("document.querySelector('.codex-manager-dialog[open]')?.textContent.includes('Cleanup fixture')")
        click("Remove 1 worktree", ".codex-manager-dialog button")
        wait_for("document.querySelector('.codex-manager')?.textContent.includes('Removed 1 of 1 worktrees.')")
        wait_for("document.querySelector('.codex-chat:not([hidden])')?.textContent.includes('Worktree removed')")
        self.assertTrue(javascript("document.querySelector('.codex-chat:not([hidden]) textarea').disabled"))
        deletion = f"/api/codex/local/manager/{settings['id']}/delete"
        self.assertEqual(self.request("PUT", deletion, {"confirm": True})[0], 200)
        wait_for("document.querySelector('.codex-chat:not([hidden])')?.textContent.includes('conversation was deleted')")
        usage_release.set()
        wait_for("window.fixtureUsageRead === true")
        self.assertEqual(javascript("window.fixtureUsageTimers"), 0)

    def test_remote_scope_authorizes_named_roots_and_isolates_sessions(self):
        service, key = self.service.remote, self.service.remote.key
        self.assertEqual(self.request("GET", "/v1/catalog", key="wrong", server=service)[0], 403)
        code, catalog = self.request("GET", "/v1/catalog", key=key, server=service)
        self.assertEqual((code, catalog["roots"], catalog["fullAccess"]), (200, ["Project"], False))
        remote, ident = self.create("/v1/sessions", root="Project", key=key, server=service)
        self.assertEqual(self.request("GET", "/v1/manager", key=key, server=service)[0], 404)
        self.assertEqual(self.request("PUT", f"/api/codex/local/manager/{ident}/settings", {"favorite": True})[0], 409)
        self.assertEqual(self.request("GET", "/v1/sessions", key=self.service.key, server=self.service),
                         (200, {"sessions": []}))
        self.assertEqual(self.request("GET", remote + "/events", key=self.service.key, server=self.service)[0], 409)
        self.assertEqual(self.request("GET", "/v1/sessions", key=self.service.key, server=service)[0], 403)
        self.assertEqual(self.request("GET", "/v1/sessions", key=key, server=self.service)[0], 403)
        create = {"id": uuid4().hex, "root": "Project", "model": "fixture", "effort": "low", "access": "full"}
        self.assertEqual(self.request("PUT", "/v1/sessions", create, key=key, server=service)[0], 409)
        send = {"id": uuid4().hex, "text": "Forbidden upgrade",
                "settings": {"model": "fixture-next", "effort": "high", "access": "full"}}
        self.assertEqual(self.request("PUT", remote + "/send", send, key=key, server=service)[0], 409)
        self.assertNotIn(send["id"], self.service.sessions.get("remote", ident).record["receipts"])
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
            self.assertEqual(self.request("GET", "/api/codex/office/usage")[1]["windows"][1]["remainingPercent"], 72)
            path = f"/api/codex/office/sessions/{ident}"
            self.assertEqual(self.request("PUT", path + "/send-media", {
                "id": uuid4().hex, "text": "Describe it", "images": [IMAGE_URL],
            })[0], 202)
            with self.response("GET", path + "/events") as stream:
                live = self.until(stream, lambda state: state["approvals"])
                self.assertEqual(live["turns"][-1]["items"][0]["imageCount"], 1)
                self.assertEqual(live["turns"][-1]["items"][0]["text"], "Describe it")
                approval = live["approvals"][0]["id"]
                self.assertEqual(self.request("PUT", path + "/approve", {"id": approval, "decision": "accept"})[0],
                                 202)
                self.until(stream, lambda state: not state["session"]["active"])
        self.assertNotIn(key, json.dumps(self.request("GET", "/api/codex/hosts")[1]))

    def test_turn_settings_change_on_the_same_thread_and_quota_is_read_only(self):
        self.assertEqual(self.request("GET", "/api/codex/local/usage"), (200, {"windows": [
            {"durationMinutes": 300, "remainingPercent": 88, "resetsAt": 1796202000},
            {"durationMinutes": 10080, "remainingPercent": 72, "resetsAt": 1796317200},
        ]}))
        self.assertEqual(self.request("GET", "/api/codex/local/usage", key="wrong")[0], 403)
        path, ident = self.create("/api/codex/local/sessions")
        session = self.service.sessions.get("local", ident)
        thread = None
        for prompt, model, effort, access in (
                ("Initial fixture", "fixture", "low", "restricted"),
                ("Switch to full fixture", "fixture-next", "high", "full"),
                ("Restore restricted fixture", "fixture", "low", "restricted")):
            data = {"id": uuid4().hex, "text": prompt, "settings": {"model": model, "effort": effort, "access": access}}
            self.assertEqual(self.request("PUT", path + "/send", {**data, "settings": {
                **data["settings"], "effort": "unsupported",
            }})[0], 409)
            self.assertEqual(self.request("PUT", path + "/send", data)[0], 202)
            with self.response("GET", path + "/events") as stream:
                approval = self.until(stream, lambda state: state["approvals"])["approvals"][0]
                self.assertEqual(self.request("PUT", path + "/approve", {"id": approval["id"], "decision": "accept"})[0],
                                 202)
                done = self.until(stream, lambda state: not state["session"]["active"])
            self.assertEqual({key: done["session"][key] for key in data["settings"]}, data["settings"])
            thread = thread or session.record["thread"]
            self.assertEqual(session.record["thread"], thread)
        self.assertEqual(len(session.turns), 3)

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

    def test_local_probe_withholds_credentials_until_the_listener_authenticates(self):
        connection = Mock()
        response = connection.getresponse.return_value
        response.__enter__ = Mock(return_value=response)
        response.__exit__ = Mock(return_value=False)
        response.status = 200
        response.will_close = False
        response.read.return_value = b'{"proof":"0000000000000000000000000000000000000000000000000000000000000000"}'
        with patch("voice_harness.codex_bridge.HTTPConnection", return_value=connection):
            self.assertEqual(self.monitor.codex.local_state(), "occupied")
        connection.request.assert_called_once()
        self.assertEqual(connection.request.call_args.args, ("GET", LOCAL_PROOF))
        self.assertNotIn("Authorization", connection.request.call_args.kwargs["headers"])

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

    def test_image_only_turn_passes_image_bytes_without_exposing_them_in_events(self):
        path, ident = self.create("/api/codex/local/sessions")
        submit = {"id": uuid4().hex, "text": "", "images": ["https://example.test/fixture.png"]}
        self.assertEqual(self.request("PUT", path + "/send-media", submit)[0], 409)
        submit["images"] = [IMAGE_URL]
        self.assertEqual(self.request("PUT", path + "/send-media", submit)[0], 202)
        with self.response("GET", path + "/events") as stream:
            live = self.until(stream, lambda state: state["approvals"])
            self.assertEqual(live["turns"][-1]["items"][0]["imageCount"], 1)
            self.assertNotIn(IMAGE_URL, json.dumps(live))
            approval = live["approvals"][0]["id"]
            self.assertEqual(self.request("PUT", path + "/approve", {"id": approval, "decision": "accept"})[0], 202)
            self.until(stream, lambda state: not state["session"]["active"])
        session = self.service.sessions.get("local", ident)
        archive = self.history / f"{session.record['thread']}.json"
        fixture_turns = json.loads(archive.read_text())
        self.assertEqual(fixture_turns[0]["items"][0]["content"], [{"type": "image", "url": IMAGE_URL}])
        self.assertNotIn(IMAGE_URL, (self.var / "codex-sessions" / f"{ident}.json").read_text())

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
        if not self.app.arguments():
            self.skipTest("Run this module separately to initialize WebEngine with a program name")
        (self.project / "Fixture Notes.md").write_text("# Details\n\nLinked fixture note.\n", encoding="utf-8")
        base_commit = self.init_project_git()
        reset_at = int(time()) + 5 * 86400 + 20 * 3600 + 1800
        self.enterContext(patch.object(self.service.sessions, "usage", return_value={"windows": [
            {"durationMinutes": 10080, "remainingPercent": 72, "resetsAt": reset_at},
        ]}))
        lookup_started, release_lookup = Event(), Event()

        def delayed_worktree(ident):
            lookup_started.set()
            if not release_lookup.wait(8):
                raise VoiceError("The fixture did not release its folder lookup.")
            return self.monitor.codex.local_worktree_root(ident)

        window = WorkspaceWindow(self.monitor.origin, self.monitor.token, self.app,
                                 codex_directory=delayed_worktree,
                                 codex_session_directory=self.monitor.codex.local_session_root,
                                 codex_picker_root=self.root)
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

        wait_for("document.querySelector('#workspace-sidebar-toggle')?.disabled === false", 10)
        javascript("document.querySelector('#workspace-sidebar-toggle').click()")
        wait_for("!!document.querySelector('[data-navigation-group=codex] button')", 10)
        javascript("document.querySelector('[data-navigation-group=codex] button').click()")
        wait_for("!!document.querySelector('.codex-setup button.primary:enabled')")
        ensure_start.assert_called_once_with()
        setup_options = "Array.from(document.querySelectorAll('.codex-setup select')).slice(-3)"
        self.assertEqual(javascript(f"{setup_options}.map(field => field.value)"), ["fixture", "low", "full"])
        javascript(f"{setup_options}[0].value = 'fixture-flex'; {setup_options}[0].dispatchEvent(new Event('change'))")
        self.assertEqual(javascript(f"{setup_options}.map(field => field.value)"), ["fixture-flex", "high", "full"])
        badge = "document.querySelector('[data-type=codex] [data-trellis-part=tab-badge]')"
        self.assertTrue(javascript(f"{badge}.hidden"))
        root_field = "document.querySelector('.codex-local-folder input')"
        browse = "document.querySelector('.codex-local-folder button')"
        self.assertTrue(javascript(f"{root_field}.readOnly"))
        self.assertEqual(javascript(f"{root_field}.value"), str(self.root))
        javascript("window.fixtureFolderSelections = 0; window.addEventListener('codex-project-folder', "
                   "() => window.fixtureFolderSelections++);")
        with patch("PyQt6.QtWidgets.QFileDialog.getExistingDirectory", side_effect=[str(self.project), ""]) as picker:
            browser = window.web_view.focusProxy()
            browser.setFocus()
            for count in (1, 2):
                javascript(f"{browse}.focus()")
                QTest.keyClick(browser, Qt.Key.Key_Space)
                wait_for(f"window.fixtureFolderSelections === {count} && !{browse}.disabled")
                self.assertEqual(javascript(f"{root_field}.value"), str(self.project))
            self.assertEqual(picker.call_count, 2)
            for call in picker.call_args_list:
                self.assertEqual(call.args, (window.web_view, "Choose a Codex project folder", str(self.root)))
        isolate = """[...document.querySelectorAll('.codex-setup button:not([hidden])')]
            .find(button => button.textContent === 'Create task in an isolated worktree')"""
        wait_for(f"({isolate})?.disabled === false")
        javascript(f"({isolate}).click()")
        wait_for("!!document.querySelector('.codex-chat:not([hidden]) button.primary:enabled')", 15)
        host = "document.querySelector('.codex-host')"
        worktree = "document.querySelector('.codex-path')"
        folder = "document.querySelector('.codex-open-folder')"
        stage = "document.querySelector('.codex-stage')"
        self.assertEqual(javascript(f"{host}.textContent"), "This machine")
        self.assertIn("locally", javascript(f"{host}.title"))
        local_icon = javascript(f"{host}.querySelector('path').getAttribute('d')")
        path, kind, branch, base, source = javascript(f"{worktree}.title").splitlines()
        self.assertIn("codex-worktrees", path)
        self.assertEqual(kind, "Isolated worktree")
        self.assertTrue(branch.startswith("codex/task-"))
        self.assertEqual((base, source), (f"Base {base_commit}", f"Source {self.project.resolve()}"))
        self.assertEqual(javascript(f"{worktree}.textContent"), f"Worktree {Path(path).name[:8]}")
        javascript(f"{host}.click()")
        self.assertEqual(javascript("document.querySelector(':popover-open')?.textContent"), javascript(f"{host}.title"))
        javascript(f"{worktree}.click()")
        self.assertEqual(javascript("document.querySelector(':popover-open')?.textContent"), javascript(f"{worktree}.title"))
        javascript("document.querySelector(':popover-open').hidePopover()")
        handoff_threads = []

        def open_folder(_url):
            handoff_threads.append(current_thread())
            return True

        folder_status = "document.querySelector('.codex-folder-status')"
        with patch("PyQt6.QtGui.QDesktopServices.openUrl", side_effect=open_folder) as open_url:
            try:
                javascript(f"{folder}.focus()")
                QTest.keyClick(window.web_view.focusProxy(), Qt.Key.Key_Return)
                wait_for(f"{folder_status}.textContent === 'Opening folder…' && {folder}.disabled")
                self.assertTrue(lookup_started.wait(1))
                open_url.assert_not_called()
            finally:
                release_lookup.set()
            wait_for(f"!{folder_status}.textContent && !{folder}.disabled")
            open_url.assert_called_once_with(QUrl.fromLocalFile(path))
            self.assertEqual(handoff_threads, [current_thread()])
        self.assertTrue(javascript(f"{stage}.textContent === 'Ready' && {stage}.dataset.tone === 'good'"))
        self.assertTrue(javascript(f"""(() => {{
            const rect = {stage}.getBoundingClientRect();
            return rect.top >= document.querySelector('.codex-transcript').getBoundingClientRect().bottom
                && rect.bottom <= document.querySelector('.codex-composer').getBoundingClientRect().top;
        }})()"""))
        usage = "document.querySelector('.codex-usage')"
        wait_for(f"{usage}.querySelector('progress:not([hidden])')?.value === 72")
        self.assertTrue(javascript(f"{usage}.textContent === 'Weekly 72% left · 5d 20h' && {usage}.title.includes('Resets')"))
        settings = """document.querySelector('.codex-actions').querySelectorAll('select:not([aria-label="Send shortcut"])')"""
        self.assertEqual(javascript(f"Array.from({settings}, field => field.value)"), ["fixture-flex", "high", "full"])
        javascript(f"{settings}[0].value = 'fixture-next';"
                   f"{settings}[0].dispatchEvent(new Event('change'));"
                   f"{settings}[2].value = 'full';"
                   f"{settings}[2].dispatchEvent(new Event('change'));")
        self.assertEqual(javascript(f"Array.from({settings}, field => field.value)"),
                         ["fixture-next", "high", "full"])
        self.assertEqual(javascript(f"{badge}.title"), "Ready")
        self.assertEqual(javascript(f"{badge}.dataset.tone"), "good")
        self.assertTrue(javascript(f"{badge}.offsetWidth === {badge}.offsetHeight"))
        ready_color = javascript(f"getComputedStyle({badge}).backgroundColor")
        prompt = ("Switch to full fixture (https://example.test/pull/10). "
                  "(https://example.test/wiki/Topic_(example)).")
        javascript(f"document.querySelector('.codex-chat textarea').value = {json.dumps(prompt)};"
                   "document.querySelector('.codex-chat button.primary').click()")
        wait_for("document.querySelector('.codex-approval')?.textContent.includes('fixture command')")
        self.assertEqual(javascript(f"{badge}.title"), "Working")
        self.assertEqual(javascript(f"{badge}.dataset.tone"), "warn")
        self.assertNotEqual(javascript(f"getComputedStyle({badge}).backgroundColor"), ready_color)
        self.assertTrue(javascript(f"{badge}.offsetWidth > {badge}.offsetHeight * 2"))
        self.assertTrue(javascript(f"{stage}.textContent === 'Waiting for approval' && {stage}.dataset.tone === 'warn'"))
        self.assertTrue(javascript(f"""(() => {{
            const chat = document.querySelector('.codex-chat');
            chat.style.width = '330px';
            chat.style.height = '290px';
            const bounds = chat.getBoundingClientRect();
            const visible = {folder}.getBoundingClientRect().right <= bounds.right
                && {stage}.getBoundingClientRect().bottom <= bounds.bottom;
            chat.style.removeProperty('width');
            chat.style.removeProperty('height');
            return visible;
        }})()"""))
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
                         prompt)
        self.assertTrue(javascript("!!document.querySelector('.codex-approval button:enabled')"))
        javascript("document.querySelector('.codex-approval button').click()")
        wait_for("document.querySelector('.codex-assistant .message-markdown strong')?.textContent === 'reply'")
        self.assertEqual(javascript("[...document.querySelectorAll('.codex-user a')].map(link => link.textContent)"),
                         ["https://example.test/pull/10", "https://example.test/wiki/Topic_(example)"])
        self.assertEqual(javascript("[...document.querySelectorAll('.codex-assistant a[href]')].map(link => link.href)"),
                         ["https://example.test/guide", "https://example.test/notes"])
        self.assertTrue(javascript("""[...document.querySelectorAll('.codex-message a[href]')].every(link =>
            link.target === '_blank' && link.relList.contains('noopener'))"""))
        self.assertTrue(javascript("""(() => {
            const body = document.querySelector('.codex-assistant .message-markdown');
            const cells = body.querySelectorAll('tbody td');
            return body.querySelector('h2')?.textContent === 'Fixture heading'
                && body.querySelectorAll('ul li').length === 2
                && body.querySelector('blockquote em')?.textContent === 'text'
                && body.querySelector('code')?.textContent === 'https://example.test/literal'
                && body.querySelector('thead th').scope === 'col'
                && cells.length === 2 && cells[0].querySelector('a').textContent === 'Read the note'
                && cells[1].dataset.align === 'right' && cells[1].textContent === 'Ready'
                && body.textContent.includes('<img src=x>') && !body.querySelector('img')
                && ![...body.querySelectorAll('a')].some(link => link.textContent === 'Unsafe');
        })()"""))
        javascript("document.querySelector('.codex-assistant [data-destination=\"#Fixture heading\"]').click()")
        self.assertEqual(javascript("document.activeElement?.textContent"), "Fixture heading")
        with patch("PyQt6.QtGui.QDesktopServices.openUrl", return_value=True) as open_url:
            for selector, url in ((".codex-user a", "https://example.test/pull/10"),
                                  (".codex-assistant a", "https://example.test/guide")):
                javascript(f"document.querySelector({json.dumps(selector)}).focus()")
                wait_for(f"document.activeElement === document.querySelector({json.dumps(selector)})")
                QTest.keyClick(window.web_view.focusProxy(), Qt.Key.Key_Return)
                deadline = monotonic() + 2
                while not open_url.called and monotonic() < deadline:
                    QTest.qWait(20)
                open_url.assert_called_once_with(QUrl(url))
                open_url.reset_mock()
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
        remote = self.service.remote
        _, remote_id = self.create("/v1/sessions", root="Project", key=remote.key, server=remote)
        (self.var / "codex-peers.json").write_text(json.dumps({
            "office": {"name": "Office PC", "url": "https://office.example.ts.net", "key": remote.key}
        }))
        self.enterContext(patch("voice_harness.codex_bridge.HTTPSConnection",
                                side_effect=lambda _host, _port, timeout: http.client.HTTPConnection(
                                    "127.0.0.1", remote.server_port, timeout=timeout)))
        layout = {"schema": 1, "version": 1, "floating": [], "hidden": [],
                  "root": {"kind": "panel", "id": "codex-tabs", "views": ["first", "second", "remote"],
                           "selected": "first"},
                  "views": {"first": first, "second": {"type": "codex", "params": {"host": "local", "session": second_id}},
                            "remote": {"type": "codex", "params": {"host": "office", "session": remote_id,
                                                                   "machine": "Office PC"}}}}
        self.assertEqual(self.request("PUT", "/api/workspaces", {"revision": saved["revision"], "layout": layout})[0], 200)
        javascript("window.codexFixtureBeforeReload = true")
        window.web_view.reload()
        wait_for(f"!window.codexFixtureBeforeReload && {detail}?.textContent === 'Detail · Simplified'"
                 " && !!document.querySelector('.codex-assistant .message-markdown strong')", 10)
        self.assertIn(base_commit, javascript(f"{worktree}.title"))
        remote_view = "document.querySelector('[data-trellis-part=surface][data-view=remote]')"
        wait_for(f"{remote_view}?.querySelector('.codex-stage').textContent === 'Ready'")
        remote_host = f"{remote_view}.querySelector('.codex-host')"
        self.assertEqual(javascript(f"{remote_host}.textContent"), "Office PC")
        self.assertIn("over Tailscale", javascript(f"{remote_host}.title"))
        self.assertNotEqual(javascript(f"{remote_host}.querySelector('path').getAttribute('d')"), local_icon)
        self.assertTrue(javascript(f"{remote_view}.querySelector('.codex-open-folder').hidden"))
        self.assertEqual(javascript(f"{remote_view}.querySelector('.codex-path').title").splitlines(),
                         [str(self.project.resolve()), "main"])
        wait_for(f"!{settings}[0].disabled")
        self.assertEqual(javascript(f"Array.from({settings}, field => field.value)"),
                         ["fixture-next", "high", "full"])
        self.assertEqual(javascript(f"{summaries}.map(row => row.innerText)"), ["Thinking", "Tool call"])
        first_badge = "document.querySelector('[role=tab][data-view=first] [data-trellis-part=tab-badge]')"
        second_badge = "document.querySelector('[role=tab][data-view=second] [data-trellis-part=tab-badge]')"
        wait_for(f"{first_badge}?.title === 'Ready' && {second_badge}?.title === 'Ready'")
        second_view = "document.querySelector('[data-trellis-part=surface][data-view=second]')"
        second_folder = f"{second_view}.querySelector('.codex-open-folder')"
        javascript(f"{second_badge}.closest('[role=tab]').click()")
        wait_for(f"{second_folder}.offsetWidth > 0")
        with patch("PyQt6.QtGui.QDesktopServices.openUrl", return_value=False) as open_url:
            javascript(f"{second_folder}.focus()")
            QTest.keyClick(window.web_view.focusProxy(), Qt.Key.Key_Return)
            wait_for(f"{second_view}.querySelector('.codex-folder-status').textContent.includes('Windows could not open')")
            open_url.assert_called_once_with(QUrl.fromLocalFile(str(self.project.resolve())))
        javascript(f"{first_badge}.closest('[role=tab]').click()")
        wait_for(f"{usage}.querySelector('progress:not([hidden])')?.value === 72")
        self.assertEqual(javascript("""Array.from(document.querySelector('.codex-actions').children, control =>
            control.matches('.codex-activity-detail') ? 'Detail' :
            control.getAttribute('aria-label') || control.textContent.trim())"""),
                         ["Send", "Stop", "Attach images", "Model", "Reasoning effort", "Access",
                          "Detail", "Send shortcut", "Weekly 72% left · 5d 20h"])
        self.assertTrue(javascript("""(() => {
            const toolbar = document.querySelector('.codex-actions');
            toolbar.style.width = '280px';
            const rows = [...toolbar.children].map(control => {
                const { top, height } = control.getBoundingClientRect();
                return top + height / 2;
            });
            const singleScrollableRow = toolbar.scrollWidth > toolbar.clientWidth
                && Math.max(...rows) - Math.min(...rows) < 1;
            toolbar.style.removeProperty('width');
            return singleScrollableRow;
        })()"""))
        composer = "document.querySelector('.codex-composer textarea').getBoundingClientRect()"
        grip = "document.querySelector('.codex-composer .composer-grip').getBoundingClientRect()"
        wait_for("!document.getAnimations().some(animation => animation.playState === 'running')")
        right, top, width, height, x, y = javascript(
            f"[{composer}.right, {composer}.top, {composer}.width, {composer}.height, "
            f"{grip}.x + {grip}.width / 2, {grip}.y + {grip}.height / 2]")
        self.assertLess(right - x, 24)
        self.assertLess(y - top, height / 2)
        self.assertTrue(javascript(f"document.elementFromPoint({x}, {y})?.matches('.composer-grip')"))
        browser = window.web_view.focusProxy()
        point = QPoint(round(x), round(y))
        mouse = Qt.MouseButton.LeftButton
        QTest.mousePress(browser, mouse, pos=point)
        QTest.mouseMove(browser, point - QPoint(32, 0), 30)
        self.assertAlmostEqual(javascript(f"{composer}.height"), height, delta=1)
        QTest.mouseMove(browser, point - QPoint(32, 32), 30)
        wait_for(f"{composer}.height > {height + 20}")
        self.assertAlmostEqual(javascript(f"{composer}.width"), width, delta=1)
        QTest.mouseMove(browser, point - QPoint(32, 0), 30)
        QTest.mouseRelease(browser, mouse, pos=point - QPoint(32, 0))
        wait_for(f"Math.abs({composer}.height - {height}) < 2")
        QTest.keyClick(browser, Qt.Key.Key_Up)
        wait_for(f"{composer}.height > {height + 8}")
        image = self.project / "synthetic.png"
        image.write_bytes(b64decode(IMAGE_URL.partition(",")[2]))
        add = "document.querySelector('.codex-add-media')"
        x, y = javascript(f"(() => {{ const rect = {add}.getBoundingClientRect(); "
                          "return [rect.x + rect.width / 2, rect.y + rect.height / 2]; })()")
        with patch("PyQt6.QtWidgets.QFileDialog.getOpenFileNames", return_value=([str(image)], "")) as chooser:
            QTest.mouseClick(browser, mouse, pos=QPoint(round(x), round(y)))
            wait_for("document.querySelector('.codex-image-previews img')?.naturalWidth === 1")
            chooser.assert_called_once()
            javascript("document.querySelector('.codex-image-previews button').click()")
            self.assertFalse(javascript("!!document.querySelector('.codex-image-previews img')"))
            QTest.mouseClick(browser, mouse, pos=QPoint(round(x), round(y)))
            wait_for("!!document.querySelector('.codex-image-previews img')")
        javascript("document.querySelector('.codex-chat textarea').value = 'Describe the fixture';"
                   "document.querySelector('.codex-chat button.primary').click()")
        wait_for("[...document.querySelectorAll('.codex-user small')].some(item => item.textContent === '1 image attached')")
        wait_for("!!document.querySelector('.codex-approval button')")
        self.assertFalse(javascript("!!document.querySelector('.codex-image-previews img')"))
        javascript("document.querySelector('.codex-approval button').click()")
        wait_for(f"{first_badge}.title === 'Ready'")
        self.assertEqual(self.request("PUT", second_path + "/send", {"id": uuid4().hex, "text": "Other fixture prompt"})[0],
                         202)
        wait_for(f"{second_badge}.title === 'Working'")
        self.assertEqual(javascript(f"{first_badge}.title"), "Ready")
        self.assertTrue(javascript(f"{second_badge}.closest('[role=tab]').getAttribute('aria-label').endsWith('Working')"))
        note = "document.querySelector('.codex-assistant td [data-wiki]')"
        javascript(f"{note}.focus()")
        wait_for(f"document.activeElement === {note}")
        QTest.keyClick(browser, Qt.Key.Key_Return)
        wait_for("document.querySelector('.file-editor-source')?.value.includes('Linked fixture note.')")
        javascript("document.querySelector('.codex-assistant [data-destination=\"Fixture Notes.md#Details\"]').click()")
        wait_for("!!document.querySelector('.file-editor-preview:not([hidden]) [data-heading=details]')")
        self.assertEqual(javascript("document.querySelectorAll('.file-editor').length"), 1)

    @unittest.skipIf(WorkspaceWindow is None, "Install the Monitor runtime to check the embedded window")
    def test_idle_panels_stay_stable_during_a_turn_and_stream_reconnect(self):
        if not self.app.arguments():
            self.skipTest("Run this module separately to initialize WebEngine with a program name")
        base = "/api/codex/local/sessions"
        active_path, active_id = self.create(base)
        idle_path, idle_id = self.create(base)
        self.assertEqual(self.request("PUT", idle_path + "/send", {"id": uuid4().hex, "text": "Idle history"})[0], 202)
        with self.response("GET", idle_path + "/events") as reply:
            approval = self.until(reply, lambda state: state["approvals"])["approvals"][0]
            self.assertEqual(self.request("PUT", idle_path + "/approve", {"id": approval["id"], "decision": "accept"})[0],
                             202)
            self.until(reply, lambda state: not state["session"]["active"])

        idle = self.service.sessions.get("local", idle_id)
        self.enterContext(patch.object(self.service.sessions, "usage", return_value={"windows": [
            {"durationMinutes": 300, "remainingPercent": 88, "resetsAt": 1796202000},
        ]}))
        normal_frames = idle.frames
        rotate, rotated, snapshot_sent, reconnected = Event(), Event(), Event(), Event()

        def idle_frames():
            if snapshot_sent.is_set():
                reconnected.set()
            for frame in normal_frames():
                if rotate.is_set() and not rotated.is_set():
                    rotated.set()
                    return
                yield frame
                if rotated.is_set() and not snapshot_sent.is_set():
                    # The next request confirms the client consumed this identical snapshot.
                    snapshot_sent.set()
                    return

        self.enterContext(patch.object(idle, "frames", idle_frames))
        layout = {
            "schema": 1, "version": 1, "floating": [], "hidden": [],
            "root": {"kind": "split", "id": "row", "axis": "x", "weights": [1, 1, 1], "children": [
                {"kind": "panel", "id": f"{view}-panel", "views": [view], "selected": view}
                for view in ("active", "idle", "monitor")
            ]},
            "views": {
                "active": {"type": "codex", "params": {"host": "local", "session": active_id}},
                "idle": {"type": "codex", "params": {"host": "local", "session": idle_id}},
                "monitor": {"type": "timeline"},
            },
        }
        self.assertEqual(self.request("PUT", "/api/workspaces", {"revision": 0, "layout": layout})[0], 200)
        window = WorkspaceWindow(self.monitor.origin, self.monitor.token, self.app)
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

        def wait_for(source):
            deadline = monotonic() + 8
            while not javascript(source):
                self.assertLess(monotonic(), deadline, source)
                QTest.qWait(20)

        idle_view = "document.querySelector('[data-trellis-part=surface][data-view=idle]')"
        active_view = "document.querySelector('[data-trellis-part=surface][data-view=active]')"
        wait_for(f"{idle_view}?.querySelector('.codex-assistant strong') && "
                 "document.querySelector('[role=tab][data-view=active] [data-trellis-part=tab-badge]')?.title === 'Ready'"
                 " && !document.getAnimations().some(animation => animation.playState === 'running')")
        wait_for(f"{idle_view}.querySelector('.codex-usage').title === 'Codex did not report a weekly allowance'")
        self.assertTrue(javascript(f"{idle_view}.querySelector('.codex-usage progress').hidden && "
                                   f"{idle_view}.querySelector('.codex-usage').textContent === 'Weekly —'"))
        self.assertTrue(javascript("""
            window.observedViews = ['idle', 'monitor'].flatMap(id => [
              document.querySelector(`[data-trellis-part=surface][data-view=${id}]`),
              document.querySelector(`[role=tab][data-view=${id}]`),
            ]);
            window.beforeRects = observedViews.map(view => view.getBoundingClientRect().toJSON());
            window.idleMutations = [];
            window.idleObserver = new MutationObserver(records => idleMutations.push(...records.map(
              record => [record.type, record.target.nodeName, record.attributeName])));
            for (const view of observedViews)
              idleObserver.observe(view, {subtree: true, childList: true, attributes: true, characterData: true});
            beforeRects.every(rect => rect.left >= 0 && rect.right <= innerWidth
              && rect.top >= 0 && rect.bottom <= innerHeight && rect.width > 0 && rect.height > 0);
        """))
        rotate.set()
        self.assertEqual(self.request("PUT", active_path + "/send", {"id": uuid4().hex, "text": "Active fixture"})[0],
                         202)
        wait_for(f"!!{active_view}.querySelector('.codex-approval button')")
        javascript(f"{active_view}.querySelector('.codex-approval button').click()")
        wait_for(f"!!{active_view}.querySelector('.codex-assistant .message-markdown strong')")
        deadline = monotonic() + 5
        while not reconnected.is_set() and monotonic() < deadline:
            QTest.qWait(20)
        self.assertTrue(reconnected.is_set())
        self.assertEqual(javascript("idleMutations"), [])
        self.assertTrue(javascript("JSON.stringify(beforeRects) === "
                                   "JSON.stringify(observedViews.map(view => view.getBoundingClientRect().toJSON()))"))
