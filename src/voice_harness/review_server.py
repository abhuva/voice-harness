"""Serve read-only Pi review jobs to enrolled Voice Harness clients."""

import argparse
from hashlib import sha256
from hmac import compare_digest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from ipaddress import IPv4Address, IPv4Network
import json
import os
from pathlib import Path
from threading import Event, Lock, Thread
from time import sleep
from uuid import UUID

from .review_contract import CAPABILITY, JOB_ID, KEY, MAX_REQUEST, MODEL_FILE, PI_VERSION, PORT, ROUTE, encode, lineage, submission
from .review_runtime import PiRuntime, ReviewCancelled, ReviewFailure


PREFIX = "/node/v1" + ROUTE
ACTIVE = {"running", "cancelling"}
TAILNET = IPv4Network("100.64.0.0/10")


def private_address(value):
    address = IPv4Address(value)
    if not address.is_loopback and address not in TAILNET:
        raise ValueError("Bind and client addresses must be on Tailscale or loopback.")
    return str(address)


class ReviewBusy(Exception):
    pass


class ReviewWorker:
    def __init__(self, directory, node, runtime):
        self.directory, self.node, self.runtime = directory, node, runtime
        self.directory.mkdir(parents=True, exist_ok=True)
        self.lock = Lock()
        self.active = None
        self.terminal = None
        for path in self.directory.glob("*.json"):
            receipt = json.loads(path.read_bytes())
            if receipt["state"] in ACTIVE:
                self.save(receipt, state="interrupted", stage="interrupted", error="Office review worker restarted.")

    def load(self, ident):
        if not JOB_ID.fullmatch(ident):
            raise KeyError(ident)
        path = self.directory / (ident + ".json")
        return json.loads(path.read_bytes()) if path.is_file() else None

    def save(self, receipt, **changes):
        receipt.update(changes)
        path = self.directory / (receipt["scope"]["job_id"] + ".json")
        staged = path.with_suffix(".tmp")
        with staged.open("wb") as output:
            output.write(encode(receipt))
            output.flush()
            os.fsync(output.fileno())
        staged.replace(path)

    def status(self):
        with self.lock:
            return {"node": self.node, "capability": CAPABILITY, "busy": self.active is not None,
                    "pi": PI_VERSION, "model": MODEL_FILE}

    @staticmethod
    def public(receipt):
        return {key: value for key, value in receipt.items() if key != "digest"}

    def submit(self, body):
        body = submission(body)
        scope, request = body["scope"], body["input"]
        digest = sha256(encode(body)).hexdigest()
        ident = scope["job_id"]
        with self.lock:
            existing = self.load(ident)
            if existing is not None:
                cancelled_before_start = existing["digest"] is None and existing["scope"] == scope
                if existing["digest"] != digest and not cancelled_before_start:
                    raise ValueError("Job ID is already bound to different input.")
                return self.public(existing)
            if self.active is not None:
                raise ReviewBusy
            receipt = {"node": self.node, "scope": scope, "digest": digest,
                       "state": "running", "stage": "checking_capacity"}
            self.save(receipt)
            stop = Event()
            thread = Thread(target=self.run, args=(receipt, request, stop), name="pi-review", daemon=True)
            self.active = ident, stop, thread
            try:
                thread.start()
            except RuntimeError:
                self.active = None
                self.save(receipt, state="failed", stage="failed", error="Could not start review job.")
            return self.public(receipt)

    def run(self, receipt, request, stop):
        def progress(stage):
            with self.lock:
                if not stop.is_set():
                    self.save(receipt, stage=stage)

        result = None
        try:
            result = self.runtime.run(request, stop, progress)
            state, error = "completed", None
        except ReviewCancelled:
            state, error = "cancelled", None
        except ReviewFailure as exc:
            state, error = "failed", str(exc)
        except Exception as exc:
            state, error = "failed", f"Office review runtime failed ({type(exc).__name__})."
        with self.lock:
            if stop.is_set():
                state = "cancelled"
            receipt.update(state=state, stage=state, error=error, result=result if state == "completed" else None)
            self.terminal = receipt
        while True:
            try:
                with self.lock:
                    self.save(receipt)
                    self.terminal = None
                    self.active = None
                return
            except OSError:
                sleep(0.25)

    def inspect(self, ident):
        with self.lock:
            receipt = self.load(ident)
            if receipt is None:
                raise KeyError(ident)
            return self.public(receipt)

    def cancel(self, ident, scope):
        if lineage(scope)["job_id"] != ident:
            raise ValueError("Cancellation must identify its job.")
        with self.lock:
            receipt = self.load(ident)
            if receipt is None:
                # A delayed submission can arrive after cancellation across separate HTTP connections.
                receipt = {"node": self.node, "scope": scope, "digest": None}
                self.save(receipt, state="cancelled", stage="cancelled")
            elif receipt["scope"] != scope:
                raise ValueError("Cancellation scope does not match the job.")
            elif (receipt["state"] in ACTIVE and self.terminal is None
                  and self.active is not None and self.active[0] == ident):
                self.active[1].set()
                self.save(receipt, state="cancelling", stage="cancelling")
            return self.public(receipt)

    def close(self):
        with self.lock:
            active = self.active
            if active is not None:
                active[1].set()
        if active is not None:
            active[2].join(timeout=10)
            if active[2].is_alive():
                raise OSError("Could not confirm Office review shutdown and receipt persistence.")


class ReviewHandler(BaseHTTPRequestHandler):
    def setup(self):
        self.request.settimeout(5)
        super().setup()

    def log_message(self, *_):
        pass

    def send_json(self, code, value):
        body = encode(value)
        try:
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)
        except OSError:
            pass

    def read_json(self):
        count = int(self.headers.get("Content-Length", "0"))
        if not 0 < count <= MAX_REQUEST or self.headers.get_content_type() != "application/json":
            raise ValueError("Invalid review envelope.")
        return json.loads(self.rfile.read(count))

    def dispatch(self):
        key = self.headers.get("Authorization", "").encode("latin-1")
        if (self.client_address[0] not in self.server.clients or "Origin" in self.headers
                or not compare_digest(key, self.server.authorization)):
            return self.send_json(403, {})
        worker = self.server.worker
        try:
            if self.command == "GET" and self.path == PREFIX + "/status":
                return self.send_json(200, worker.status())
            jobs = PREFIX + "/jobs"
            if self.command == "POST" and self.path == jobs:
                return self.send_json(200, worker.submit(self.read_json()))
            if self.path.startswith(jobs + "/"):
                ident = self.path.removeprefix(jobs + "/")
                if self.command == "GET":
                    return self.send_json(200, worker.inspect(ident))
                if self.command == "DELETE" and JOB_ID.fullmatch(ident):
                    return self.send_json(200, worker.cancel(ident, self.read_json()))
        except ReviewBusy:
            return self.send_json(409, {})
        except KeyError:
            return self.send_json(404, {})
        except (ValueError, TypeError, AttributeError, RecursionError):
            return self.send_json(400, {})
        except OSError:
            return self.send_json(503, {})
        return self.send_json(404, {})

    do_GET = do_POST = do_DELETE = dispatch


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--install-root", type=Path, required=True)
    parser.add_argument("--bind", required=True, type=private_address)
    parser.add_argument("--port", type=int, default=PORT)
    parser.add_argument("--client", required=True, type=private_address, action="append")
    parser.add_argument("--key-file", type=Path, required=True)
    parser.add_argument("--node", required=True, type=UUID)
    args = parser.parse_args()
    key = args.key_file.read_text(encoding="ascii").strip()
    if not KEY.fullmatch(key):
        parser.error("The worker key must be 64 lowercase hex characters.")
    if args.bind.startswith("127.") and any(not IPv4Address(client).is_loopback for client in args.client):
        parser.error("A loopback worker can serve only loopback callers.")
    with ThreadingHTTPServer((args.bind, args.port), ReviewHandler) as server:
        server.clients, server.authorization = frozenset(args.client), ("Bearer " + key).encode("ascii")
        server.worker = ReviewWorker(args.install_root / "jobs", str(args.node), PiRuntime(args.install_root))
        print(f"Voice Harness Pi review worker listening on {args.bind}:{args.port}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            server.worker.close()


if __name__ == "__main__":
    main()
