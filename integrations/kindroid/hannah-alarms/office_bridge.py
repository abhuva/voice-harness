"""Loopback HTTPS-proxy targets for one paired Hannah Alarms phone."""

import argparse
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
from secrets import compare_digest
import sqlite3
from threading import Condition, Thread
import time


APP_PATH = "/v1/hannah-alarms"
PHONE_PATH = "/v1/hannah-alarms-phone"
KEY = re.compile(r"[A-Za-z0-9_-]{32,128}")
ID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
TIMESTAMP = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d(?::\d\d)?(?:Z|[+-]\d\d:\d\d)")


class Invalid(ValueError):
    pass


def millis():
    return time.time_ns() // 1_000_000


def identifier(value):
    if not isinstance(value, str) or not ID.fullmatch(value):
        raise Invalid("An exact alarm or request ID is required.")
    return value


def command(action, fields, now):
    allowed = {
        "set": {"at", "inMinutes", "label"},
        "edit": {"id", "at", "inMinutes", "label"},
        "delete": {"id"},
        "list": set(),
    }
    if not isinstance(action, str) or action not in allowed or fields.keys() - allowed[action]:
        raise Invalid("Unknown alarm action or field.")
    result = {"action": action}
    if action in ("edit", "delete"):
        result["id"] = identifier(fields.get("id"))
    if "label" in fields:
        label = fields["label"]
        if not isinstance(label, str) or len(label) > 80 or any(ord(char) < 32 for char in label):
            raise Invalid("Use an alarm label of up to 80 characters on one line.")
        result["label"] = label.strip()
    if "at" in fields and "inMinutes" in fields:
        raise Invalid("Choose a date and time or a delay.")
    if "at" in fields:
        at = fields["at"]
        if not isinstance(at, str) or not TIMESTAMP.fullmatch(at):
            raise Invalid("Use an ISO date and time with a UTC offset.")
        try:
            result["at"] = int(datetime.fromisoformat(at).timestamp() * 1_000)
        except (ValueError, OverflowError, OSError):
            raise Invalid("Invalid alarm date or time.") from None
    if "inMinutes" in fields:
        delay = fields["inMinutes"]
        if type(delay) is not int or not 5 <= delay <= 525_600:
            raise Invalid("Use a delay of 5 to 525600 minutes.")
        result["at"] = now + delay * 60_000
    if "at" in result and not now + 300_000 <= result["at"] <= now + 31_536_000_000:
        raise Invalid("Set the alarm at least five minutes and at most one year ahead.")
    if action == "set" and "at" not in result:
        raise Invalid("An alarm date and time or delay is required.")
    if action == "edit" and not ("at" in result or "label" in result):
        raise Invalid("Give a new time or label.")
    return result


class AlarmQueue:
    def __init__(self, path, *, clock=millis):
        self.clock = clock
        self.changed = Condition()
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.execute("""CREATE TABLE IF NOT EXISTS command (
            id TEXT PRIMARY KEY, created INTEGER NOT NULL, expires INTEGER NOT NULL,
            input TEXT NOT NULL, payload TEXT NOT NULL, state TEXT NOT NULL,
            deadline INTEGER, result TEXT
        )""")

    def expire(self, now):
        self.db.execute("UPDATE command SET state = 'expired' WHERE state = 'queued' AND expires <= ?", (now,))
        self.db.execute("UPDATE command SET state = 'uncertain' WHERE state = 'claimed' AND deadline <= ?", (now,))

    def submit(self, data, *, wait=5):
        request = identifier(data.get("requestId"))
        raw = json.dumps(data, sort_keys=True, ensure_ascii=True)
        until = time.monotonic() + wait
        with self.changed:
            with self.db:
                now = self.clock()
                existing = self.db.execute("SELECT input FROM command WHERE id = ?", (request,)).fetchone()
                if existing and existing["input"] != raw:
                    raise Invalid("That request ID already has different input.")
                if not existing:
                    fields = {key: value for key, value in data.items() if key not in ("requestId", "action")}
                    payload = command(data.get("action"), fields, now)
                    self.expire(now)
                    self.db.execute("DELETE FROM command WHERE created < ?", (now - 7 * 86_400_000,))
                    count = self.db.execute("SELECT count(*) FROM command WHERE state IN ('queued', 'claimed')").fetchone()[0]
                    if count >= 64:
                        raise Invalid("The phone has too many pending commands. Check its connection.")
                    life = {"list": 8_000, "delete": 120_000}.get(payload["action"], 300_000)
                    expires = min(now + life, payload.get("at", now + life))
                    self.db.execute("INSERT INTO command VALUES (?, ?, ?, ?, ?, 'queued', NULL, NULL)",
                                    (request, now, expires, raw, json.dumps(payload)))
            self.changed.notify_all()
            return self.wait_for_result(request, data.get("action") == "list", until)

    def wait_for_result(self, request, listing, until):
        while True:
            with self.db:
                self.expire(self.clock())
                row = self.db.execute("SELECT state, result FROM command WHERE id = ?", (request,)).fetchone()
            remaining = until - time.monotonic()
            if row["state"] not in ("queued", "claimed") or remaining <= 0:
                if row["result"] is not None:
                    return {"requestId": request, **json.loads(row["result"])}
                state = row["state"]
                if state in ("queued", "claimed"):
                    state = "unavailable" if listing else "queued"
                return {"requestId": request, "state": state}
            self.changed.wait(remaining)

    def claim(self, *, wait=20):
        until = time.monotonic() + wait
        with self.changed:
            while True:
                with self.db:
                    now = self.clock()
                    self.expire(now)
                    active = self.db.execute("SELECT deadline FROM command WHERE state = 'claimed'").fetchone()
                    if active is None:
                        row = self.db.execute("""SELECT id, expires, payload FROM command
                            WHERE state = 'queued' ORDER BY rowid LIMIT 1""").fetchone()
                        if row is not None:
                            deadline = min(now + 30_000, row["expires"])
                            self.db.execute("UPDATE command SET state = 'claimed', deadline = ? WHERE id = ?",
                                            (deadline, row["id"]))
                            return {"requestId": row["id"], "deadline": deadline, **json.loads(row["payload"])}
                remaining = until - time.monotonic()
                if remaining <= 0:
                    return None
                if active is not None:
                    remaining = min(remaining, max(.01, (active["deadline"] - now) / 1_000))
                self.changed.wait(remaining)

    def finish(self, data):
        request = identifier(data.get("requestId"))
        result = data.get("result")
        if not isinstance(result, dict) or result.get("state") not in ("applied", "rejected", "expired"):
            raise Invalid("Invalid phone result.")
        raw = json.dumps(result, sort_keys=True)
        with self.changed, self.db:
            row = self.db.execute("SELECT state, result FROM command WHERE id = ?", (request,)).fetchone()
            if row is None:
                return
            if row["state"] in ("claimed", "uncertain"):
                self.db.execute("UPDATE command SET state = ?, result = ? WHERE id = ?",
                                (result["state"], raw, request))
                self.changed.notify_all()
            elif row["result"] != raw:
                raise Invalid("The phone result conflicts with the command record.")


class Listener(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, port, queue, key, *, phone=False):
        self.queue = queue
        self.authorization = ("Bearer " + key).encode("ascii")
        self.phone = phone
        super().__init__(("127.0.0.1", port), Handler)


class Handler(BaseHTTPRequestHandler):
    def setup(self):
        self.request.settimeout(4)
        super().setup()

    def log_message(self, *_):
        pass

    def reply(self, status, result):
        body = json.dumps(result, ensure_ascii=True).encode("ascii")
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except OSError:
            pass

    def do_POST(self):
        try:
            lengths = self.headers.get_all("Content-Length") or []
            if len(lengths) != 1 or self.headers.get("Transfer-Encoding") or self.headers.get_content_type() != "application/json":
                raise ValueError
            size = int(lengths[0])
            if not 0 < size <= (65_536 if self.server.phone else 4_096):
                raise ValueError
            body = self.rfile.read(size)
            if len(body) != size:
                raise ValueError
            auth = self.headers.get_all("Authorization") or []
            if len(auth) != 1 or not compare_digest(auth[0].encode("latin-1"), self.server.authorization):
                return self.reply(401, {"error": "The alarm credential was rejected."})
            data = json.loads(body)
            if not isinstance(data, dict):
                raise ValueError
            queue = self.server.queue
            if not self.server.phone and self.path == APP_PATH:
                return self.reply(200, queue.submit(data))
            if self.server.phone and self.path == PHONE_PATH + "/next":
                return self.reply(200, {"command": queue.claim(wait=0 if data.get("wait") is False else 20)})
            if self.server.phone and self.path == PHONE_PATH + "/result":
                queue.finish(data)
                return self.reply(200, {})
            return self.reply(404, {"error": "Unknown alarm endpoint."})
        except Invalid as error:
            self.reply(409, {"error": str(error)})
        except (ValueError, RecursionError, TimeoutError):
            self.reply(400, {"error": "Invalid alarm request."})
        except sqlite3.Error:
            self.reply(503, {"error": "The alarm bridge is unavailable."})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", required=True, type=Path)
    parser.add_argument("--app-port", type=int, default=8791)
    parser.add_argument("--phone-port", type=int, default=8792)
    args = parser.parse_args()
    keys = [os.environ.get(name, "") for name in ("HANNAH_ALARMS_APP_TOKEN", "HANNAH_ALARMS_PHONE_TOKEN")]
    if not all(KEY.fullmatch(key) for key in keys) or keys[0] == keys[1]:
        parser.error("Configure separate HANNAH_ALARMS_APP_TOKEN and HANNAH_ALARMS_PHONE_TOKEN credentials.")
    args.state.mkdir(parents=True, exist_ok=True)
    queue = AlarmQueue(args.state / "hannah-alarms.sqlite3")
    try:
        with Listener(args.app_port, queue, keys[0]) as app, Listener(args.phone_port, queue, keys[1], phone=True) as phone:
            thread = Thread(target=phone.serve_forever, daemon=True)
            thread.start()
            print(f"Hannah Alarms listeners ready on loopback ports {app.server_port} and {phone.server_port}.", flush=True)
            try:
                app.serve_forever()
            finally:
                phone.shutdown()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
