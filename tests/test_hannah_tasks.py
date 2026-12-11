from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from http.client import HTTPConnection
import json
from pathlib import Path
from shutil import which
from socket import create_connection
from subprocess import run
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from unittest.mock import MagicMock, patch

from voice_harness.contracts import VoiceError
from voice_harness.hannah_tasks import HannahTasks
from voice_harness.hannah_tasks_http import HannahTasksServer
from voice_harness.hannah_tasks_remote import HannahTasksRemote


class HannahTasksTests(unittest.TestCase):
    def setUp(self):
        self.state = Path(self.enterContext(TemporaryDirectory()))
        self.tasks = HannahTasks(self.state)

    @unittest.skipUnless(which("node"), "Node.js is needed for the Kindroid App fixture")
    def test_kindroid_app_uses_the_relay_and_handles_rejected_or_uncertain_requests(self):
        fixture = Path(__file__).with_name("hannah_tasks_app.test.cjs")
        result = run(["node", str(fixture)], capture_output=True, text=True, timeout=15, encoding="utf-8")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_create_retry_across_connections_and_owners(self):
        request = {"action": "add", "title": "Check the cable", "inMinutes": 40, "requestId": "a" * 32}
        before = datetime.now(timezone.utc)
        with ThreadPoolExecutor(4) as pool:
            results = list(pool.map(lambda _: HannahTasks(self.state).change(request, source="Hannah"), range(4)))
        self.assertTrue(all(result == results[0] for result in results))
        task = results[0]["task"]
        delay = (datetime.fromisoformat(task["due"]) - before).total_seconds()
        self.assertGreater(delay, 39 * 60)
        self.assertLess(delay, 41 * 60)
        self.assertEqual(self.tasks.snapshot()["groups"]["Today"] + self.tasks.snapshot()["groups"]["Upcoming"], [task])
        with self.assertRaisesRegex(VoiceError, "different task"):
            self.tasks.change(dict(request, title="Another task"), source="Hannah")
        marc_task = self.tasks.change(request, source="Marc")["task"]
        self.assertNotEqual(marc_task["id"], task["id"])

    def test_date_only_and_status_updates(self):
        request = {"action": "add", "title": "Send the form", "due": "2000-01-02", "requestId": "b" * 32}
        task = self.tasks.change(request, source="Hannah")["task"]
        self.assertEqual(task["due"], "2000-01-02")
        self.assertEqual(self.tasks.snapshot()["groups"]["Overdue"], [task])
        completed = self.tasks.change({"action": "update", "id": task["id"], "revision": 1, "done": True},
                                      source="Marc")["task"]
        with self.assertRaisesRegex(VoiceError, "changed"):
            self.tasks.change({"action": "update", "id": task["id"], "revision": 1, "done": False}, source="Marc")
        self.assertEqual(self.tasks.snapshot()["groups"]["Done"], [completed])
        self.assertEqual(self.tasks.find_open("form"), {"tasks": [], "more": False})
        reopened = self.tasks.change({"action": "update", "id": task["id"], "done": False, "due": ""}, source="Marc")
        self.assertEqual(self.tasks.snapshot()["groups"]["No date"], [reopened["task"]])
        self.assertEqual(self.tasks.find_open("FORM")["tasks"][0]["id"], task["id"])

    def test_http_scope_and_durable_result(self):
        token = "fixture_" * 5
        server = self.enterContext(HannahTasksServer(self.state, 0, token))
        worker = Thread(target=server.serve_forever, kwargs={"poll_interval": .025}, daemon=True)
        worker.start()
        self.addCleanup(server.shutdown)

        def post(data, *, credential=token, path="/v1/hannah-tasks"):
            connection = HTTPConnection("127.0.0.1", server.server_port, timeout=3)
            try:
                connection.request("POST", path, json.dumps(data), {
                    "Content-Type": "application/json", "Authorization": "Bearer " + credential,
                })
                reply = connection.getresponse()
                return reply.status, json.loads(reply.read())
            finally:
                connection.close()

        request = {"action": "add", "title": "Collect the parcel", "requestId": "c" * 32, "details": "Synthetic note"}
        self.assertEqual(post(request, credential="wrong")[0], 401)
        self.assertEqual(post(request, path="/api/tasks")[0], 404)
        self.assertEqual(post(dict(request, due="tomorrow"))[0], 409)
        self.assertFalse(self.tasks.database.exists())
        status, result = post(request)
        self.assertEqual(status, 200)
        self.assertEqual(set(result["task"]), {"id", "title", "due", "done"})
        self.assertEqual(self.tasks.snapshot()["groups"]["No date"][0]["id"], result["task"]["id"])
        self.assertEqual(post(request), (status, result))
        self.assertEqual(post({"action": "execute", "id": result["task"]["id"]})[0], 409)

    def test_operator_and_app_share_records_with_separate_authority(self):
        app_key, operator_key = "a" * 32, "b" * 32

        def listen(token, *, operator):
            server = self.enterContext(HannahTasksServer(self.state, 0, token, operator=operator))
            Thread(target=server.serve_forever, kwargs={"poll_interval": .025}, daemon=True).start()
            self.addCleanup(server.shutdown)
            return server

        def request(server, method, path, key, body=None):
            peer = HTTPConnection("127.0.0.1", server.server_port, timeout=3)
            try:
                data = None if body is None else json.dumps(body)
                peer.request(method, path, data, {"Authorization": "Bearer " + key, "Content-Type": "application/json"})
                response = peer.getresponse()
                return response.status, json.loads(response.read())
            finally:
                peer.close()

        app, operator = listen(app_key, operator=False), listen(operator_key, operator=True)
        task = {"action": "add", "title": "Synthetic task", "details": "Operator details", "requestId": "c" * 32}
        self.assertEqual(request(app, "POST", app.endpoint, operator_key, task)[0], 401)
        self.assertEqual(request(app, "POST", operator.endpoint, app_key, task)[0], 404)
        self.assertEqual(request(app, "GET", operator.endpoint, operator_key)[0], 404)
        self.assertEqual(request(operator, "GET", operator.endpoint, app_key)[0], 401)
        status, created = request(app, "POST", app.endpoint, app_key, task)
        self.assertEqual(status, 200)
        self.assertNotIn("details", created["task"])
        status, snapshot = request(operator, "GET", operator.endpoint, operator_key)
        self.assertEqual(status, 200)
        current = snapshot["groups"]["No date"][0]
        self.assertEqual(current["id"], created["task"]["id"])
        self.assertEqual(current["details"], task["details"])
        status, closed = request(operator, "POST", operator.endpoint, operator_key, {
            "action": "update", "id": current["id"], "revision": current["revision"], "done": True,
        })
        self.assertEqual(status, 200)
        self.assertTrue(closed["task"]["done"])
        self.assertEqual(request(app, "POST", app.endpoint, app_key, {"action": "find"})[1]["tasks"], [])

    def test_remote_requires_private_https_and_never_falls_back_on_failure(self):
        token = "b" * 32
        path = self.state / "hannah-tasks-remote.json"
        self.assertIs(HannahTasksRemote.configured(path, self.tasks), self.tasks)
        for origin in ("http://office.test.ts.net:9443", "https://office.test.ts.net",
                       "https://office.test.ts.net:443", "https://example.com:9443",
                       "https://office.test.ts.net:9443/unexpected"):
            path.write_text(json.dumps({"origin": origin, "token": token}), encoding="utf-8")
            with self.assertRaisesRegex(VoiceError, "private Office PC"):
                HannahTasksRemote.configured(path, self.tasks)
        path.write_text(json.dumps({"origin": "https://office.test.ts.net:9443", "token": token}), encoding="utf-8")
        remote = HannahTasksRemote.configured(path, self.tasks)
        response = MagicMock(status=401)
        with patch("voice_harness.hannah_tasks_remote.HTTPSConnection") as factory:
            peer = factory.return_value
            peer.getresponse.return_value.__enter__.return_value = response
            with self.assertRaisesRegex(VoiceError, "rejected"):
                remote.snapshot()
            factory.assert_called_once_with("office.test.ts.net", 9443, timeout=5)
            peer.request.assert_called_once_with("GET", "/v1/operator/hannah-tasks", body=None,
                                                 headers={"Authorization": "Bearer " + token})
            peer.close.assert_called_once_with()
            peer.request.reset_mock()
            response.status = 302
            with self.assertRaisesRegex(VoiceError, "unavailable"):
                remote.snapshot()
            peer.request.assert_called_once()
            response.read.assert_not_called()
        self.assertFalse(self.tasks.database.exists())

    def test_snapshot_bounds_open_and_completed_tasks(self):
        def add(index):
            return self.tasks.change({"action": "add", "title": f"Task {index}", "requestId": f"{index:032x}"},
                                     source="Hannah")["task"]

        def done(task, value):
            return self.tasks.change({"action": "update", "id": task["id"], "done": value}, source="Marc")

        with patch("voice_harness.hannah_tasks.OPEN_LIMIT", 2), patch("voice_harness.hannah_tasks.DONE_VISIBLE", 1):
            first, second = add(1), add(2)
            with self.assertRaisesRegex(VoiceError, "limit is 2"):
                add(3)
            done(first, True)
            third = add(3)
            with self.assertRaisesRegex(VoiceError, "limit is 2"):
                done(first, False)
            done(second, True)
            self.assertEqual(self.tasks.snapshot()["groups"]["Done"][0]["id"], second["id"])
            done(first, False)
            self.assertEqual({task["id"] for task in self.tasks.snapshot()["groups"]["No date"]},
                             {first["id"], third["id"]})

    def test_partial_public_request_does_not_block_another_client(self):
        token = "b" * 32
        server = self.enterContext(HannahTasksServer(self.state, 0, token))
        Thread(target=server.serve_forever, kwargs={"poll_interval": .025}, daemon=True).start()
        self.addCleanup(server.shutdown)
        with create_connection(("127.0.0.1", server.server_port), timeout=1) as stalled:
            stalled.sendall(b"POST /v1/hannah-tasks HTTP/1.1\r\n")
            peer = HTTPConnection("127.0.0.1", server.server_port, timeout=1)
            try:
                peer.request("POST", server.endpoint, '{"action":"find"}',
                             {"Authorization": "Bearer " + token, "Content-Type": "application/json"})
                response = peer.getresponse()
                self.assertEqual(response.status, 200)
                self.assertEqual(json.loads(response.read()), {"tasks": [], "more": False})
            finally:
                peer.close()
