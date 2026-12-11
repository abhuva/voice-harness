from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection
import importlib.util
import json
from pathlib import Path
from subprocess import run
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from uuid import uuid4


ROOT = Path(__file__).resolve().parents[1]
BRIDGE = ROOT / "integrations" / "kindroid" / "hannah-alarms" / "office_bridge.py"
SPEC = importlib.util.spec_from_file_location("alarm_bridge_fixture", BRIDGE)
bridge = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(bridge)
APP_KEY = "app-fixture-" * 4
PHONE_KEY = "phone-fixture-" * 4


class HannahAlarmsTests(unittest.TestCase):
    def setUp(self):
        state = self.enterContext(TemporaryDirectory())
        self.path = Path(state) / "alarms.sqlite3"
        self.now = 1_800_000_000_000
        self.queue = bridge.AlarmQueue(self.path, clock=lambda: self.now)
        self.addCleanup(self.queue.db.close)

    def start(self, key, *, phone=False):
        listener = self.enterContext(bridge.Listener(0, self.queue, key, phone=phone))
        Thread(target=listener.serve_forever, kwargs={"poll_interval": .025}, daemon=True).start()
        self.addCleanup(listener.shutdown)
        return listener.server_port

    @staticmethod
    def post(port, endpoint, data, key):
        connection = HTTPConnection("127.0.0.1", port, timeout=7)
        try:
            connection.request("POST", endpoint, body=json.dumps(data),
                               headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"})
            reply = connection.getresponse()
            return reply.status, json.loads(reply.read())
        finally:
            connection.close()

    def test_scoped_http_delivers_all_four_actions_with_phone_results(self):
        public = self.start(APP_KEY)
        private = self.start(PHONE_KEY, phone=True)
        app = bridge.APP_PATH
        phone = bridge.PHONE_PATH
        alarm = {"id": str(uuid4()), "at": self.now + 300_000, "label": "Fixture alarm"}
        cases = [
            ("set", {"inMinutes": 5, "label": alarm["label"]}, {"alarm": alarm}),
            ("edit", {"id": alarm["id"], "label": "Edited"}, {"alarm": {**alarm, "label": "Edited"}}),
            ("list", {}, {"alarms": [{**alarm, "label": "Edited"}]}),
            ("delete", {"id": alarm["id"]}, {}),
        ]
        self.assertEqual(self.post(public, app, {}, PHONE_KEY)[0], 401)
        self.assertEqual(self.post(public, phone + "/next", {}, APP_KEY)[0], 404)
        self.assertEqual(self.post(private, phone + "/next", {}, APP_KEY)[0], 401)
        self.assertEqual(self.post(private, app, {}, PHONE_KEY)[0], 404)
        invalid_list = {"requestId": str(uuid4()), "action": "list", "id": alarm["id"]}
        self.assertEqual(self.post(public, app, invalid_list, APP_KEY)[0], 409)
        with ThreadPoolExecutor(max_workers=1) as pool:
            for action, fields, response in cases:
                request = str(uuid4())
                job = pool.submit(self.post, public, app,
                                  {"requestId": request, "action": action, **fields}, APP_KEY)
                status, result = self.post(private, phone + "/next", {}, PHONE_KEY)
                self.assertEqual(status, 200)
                self.assertEqual(result["command"]["requestId"], request)
                self.assertEqual(result["command"]["action"], action)
                if action == "set":
                    self.assertEqual(result["command"]["at"], alarm["at"])
                receipt = {"requestId": request, "result": {"state": "applied", **response}}
                self.assertEqual(self.post(private, phone + "/result", receipt, PHONE_KEY), (200, {}))
                self.assertEqual(self.post(private, phone + "/result", receipt, PHONE_KEY), (200, {}))
                self.assertEqual(job.result(timeout=2), (200, {"requestId": request, **receipt["result"]}))

    def test_expiry_duplicate_and_uncertain_delivery_survive_restart(self):
        request = {"requestId": str(uuid4()), "action": "set", "inMinutes": 5}
        with self.assertRaisesRegex(bridge.Invalid, "delay of 5"):
            self.queue.submit({**request, "inMinutes": 4}, wait=0)
        self.assertEqual(self.queue.submit(request, wait=0)["state"], "queued")
        requested_at = self.now
        self.now += 500
        delivery = self.queue.claim(wait=0)
        self.assertEqual(delivery["at"], requested_at + 300_000)
        self.assertIsNone(self.queue.claim(wait=0))
        with self.assertRaisesRegex(bridge.Invalid, "different input"):
            self.queue.submit({**request, "label": "changed"}, wait=0)
        self.now += 30_000
        restarted = bridge.AlarmQueue(self.path, clock=lambda: self.now)
        self.addCleanup(restarted.db.close)
        self.assertEqual(restarted.submit(request, wait=0)["state"], "uncertain")
        self.assertIsNone(restarted.claim(wait=0))
        receipt = {"requestId": request["requestId"], "result": {"state": "applied"}}
        restarted.finish(receipt)
        restarted.finish(receipt)
        self.assertEqual(restarted.submit(request, wait=0)["state"], "applied")
        self.assertIsNone(restarted.claim(wait=0))
        expired = {**request, "requestId": str(uuid4())}
        restarted.submit(expired, wait=0)
        self.now += 300_000
        self.assertEqual(restarted.submit(expired, wait=0)["state"], "expired")
        self.assertIsNone(restarted.claim(wait=0))

    def test_unreachable_phone_yields_no_alarm_list(self):
        request = {"requestId": str(uuid4()), "action": "list"}
        self.assertEqual(self.queue.submit(request, wait=0)["state"], "unavailable")

    def test_kindroid_app_uses_the_alarm_origin_and_confirmation(self):
        fixture = Path(__file__).with_name("hannah_alarms_app.test.cjs")
        result = run(["node", str(fixture)], capture_output=True, text=True, timeout=15, encoding="utf-8")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
