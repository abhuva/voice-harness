"""Headless lifetime for Hermes chat and persistent run receipts."""

from contextlib import contextmanager
import json
from uuid import uuid4

from PyQt6.QtCore import QIODevice, QLockFile, QObject, QSaveFile, QTimer

from .contracts import VoiceError
from .display_text import bounded_text, json_text_size
from .hermes_api import DEFAULT_ORIGIN, RUN_ID, HermesApi, local_origin


TERMINAL = {"completed", "cancelled", "failed", "interrupted", "incomplete"}


class HermesRun(QObject):
    def __init__(self, settings):
        super().__init__()
        self.settings = settings
        self.path = settings.local / "hermes-chat.json"
        self.receipt = settings.local / "hermes-run-receipt.json"
        self.submission = QLockFile(str(settings.local / "hermes-submit.lock"))
        self.submission.setStaleLockTime(0)
        self.revision = None
        self.api = HermesApi(self)
        self.origin = DEFAULT_ORIGIN
        self.turns, self.activity = [], []
        self.pending = self.stream = self.watched = None
        self.busy = self.testing = self.acknowledge = self.closed = self.store_error = False
        self.status = "Ready."
        self.connection_status = ""
        self.poll = QTimer(self, interval=1500, singleShot=True)
        self.poll.timeout.connect(self.check)
        self.refresh()

    def _revision(self):
        def identity(path):
            try:
                info = path.stat()
                return info.st_ino, info.st_size, info.st_mtime_ns
            except FileNotFoundError:
                return None

        return identity(self.path), identity(self.receipt)

    @contextmanager
    def _locked(self, timeout=250):
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
        except OSError:
            raise VoiceError("Could not open the Hermes chat store.") from None
        lock = QLockFile(str(self.path.with_suffix(".lock")))
        lock.setStaleLockTime(0)
        if not lock.tryLock(timeout):
            raise VoiceError("The Hermes chat store is unavailable. Try again.")
        try:
            yield
        finally:
            lock.unlock()

    def refresh(self):
        if self.closed:
            return
        try:
            if self._revision() != self.revision:
                with self._locked(0):
                    self._reload()
        except (OSError, VoiceError):
            pass

    @contextmanager
    def _edit(self):
        with self._locked():
            self._reload()
            if self.store_error:
                raise VoiceError(self.status)
            yield

    def _reload(self):
        claim, run = self.claim, self.run_id
        was_pending = self.pending is not None
        try:
            self.revision = self._revision()
            origin, turns = DEFAULT_ORIGIN, []
            saved = json.loads(self.path.read_text("utf-8"))
            origin, stored = local_origin(saved["origin"]), saved["turns"]
            if not isinstance(stored, list) or any(
                not isinstance(turn, dict) or not isinstance(turn.get("prompt"), str)
                or not isinstance(turn.get("reply", ""), str) or not isinstance(turn.get("status"), str)
                for turn in stored
            ):
                raise ValueError
            turns = stored
        except FileNotFoundError:
            pass
        except (OSError, ValueError, VoiceError, KeyError, TypeError):
            self.store_error = True
            self.status = "Could not read saved Hermes chat. Its file needs attention before sending."
            return
        repaired = self.store_error
        self.store_error = False
        self.origin, self.turns = origin, turns
        self.pending = turns[-1] if turns and turns[-1]["status"] == "pending" else None
        if self.pending and not self.run_id:
            recovered = run if claim == self.claim else None
            if not recovered and self.claim:
                try:
                    saved = json.loads(self.receipt.read_text("utf-8"))
                    candidate = saved["run"]
                    if saved["claim"] == self.claim and isinstance(candidate, str) and RUN_ID.fullmatch(candidate):
                        recovered = candidate
                except (OSError, ValueError, KeyError, TypeError):
                    pass
            if recovered:
                self.pending["run"] = recovered
        changed = claim != self.claim or was_pending != (self.pending is not None)
        if changed:
            self.poll.stop()
            self.detach()
            self.busy = False
            self.activity = []
        if self.pending and (changed or run != self.run_id or repaired):
            self.acknowledge = not self.run_id
            self.status = ("Previous run needs checking." if self.run_id else
                           "Previous submission has no run ID. Check Hermes before acknowledging it.")
        elif not self.pending and (changed or repaired):
            self.acknowledge = False
            self.status = f"Hermes run {turns[-1]['status']}." if turns else "Ready."

    @property
    def claim(self):
        return self.pending.get("claim") if self.pending else None

    @property
    def run_id(self):
        value = self.pending.get("run") if self.pending else None
        return value if isinstance(value, str) and RUN_ID.fullmatch(value) else None

    def page(self, before=None):
        self.refresh()
        if before is not None and (type(before) is not int or not 1 <= before <= len(self.turns)):
            raise ValueError
        end = len(self.turns) if before is None else before
        remaining = 512 * 1024
        recent = []
        for turn in reversed(self.turns[max(0, end - 50):end]):
            prompt = turn["prompt"]
            reply = turn.get("reply", "")
            remaining -= json_text_size(prompt) + json_text_size(reply)
            if remaining < 0:
                if not recent:
                    recent.append({"prompt": bounded_text(prompt, 64 * 1024),
                                   "reply": bounded_text(reply, 448 * 1024),
                                   "status": turn["status"], "truncated": True})
                break
            recent.append({"prompt": prompt, "reply": reply, "status": turn["status"]})
        return {"turns": list(reversed(recent)), "before": end - len(recent) or None}

    def snapshot(self):
        return {**self.page(), "origin": self.origin, "activity": self.activity[-100:],
                "run_id": self.run_id, "status": self.status, "connection_status": self.connection_status,
                "testing": self.testing, "editable": self.pending is None and not self.store_error,
                "busy": self.busy, "acknowledge": self.acknowledge}

    @staticmethod
    def _write(path, payload):
        try:
            file = QSaveFile(str(path))
            data = json.dumps(payload, ensure_ascii=False).encode()
            if file.open(QIODevice.OpenModeFlag.WriteOnly) and file.write(data) == len(data) and file.commit():
                return
        except (OSError, UnicodeError):
            pass
        raise VoiceError("Could not save Hermes chat.")

    def persist(self, origin=None):
        """Save the reloaded chat while its store lock is held."""
        self._write(self.path, {"origin": origin or self.origin, "turns": self.turns})

    def connection_key(self):
        if self.origin == DEFAULT_ORIGIN:
            try:
                key = (self.settings.local / "hermes-local" / "api.key").read_text("ascii").strip()
            except FileNotFoundError:
                pass
            except (OSError, UnicodeError):
                raise VoiceError("Could not read the local Hermes gateway key.") from None
            else:
                if len(key) == 64 and all(char in "0123456789abcdef" for char in key):
                    return key
                raise VoiceError("The local Hermes gateway key is invalid.")
        try:
            return self.settings.reply_key("HERMES_API_KEY")
        except VoiceError:
            raise VoiceError("Start the local Hermes gateway or set HERMES_API_KEY in the local .env.") from None

    def save(self, origin):
        if not isinstance(origin, str):
            raise ValueError
        origin = local_origin(origin)
        with self._edit():
            if self.pending:
                raise VoiceError("Finish or check the current Hermes run before changing settings.")
            self.persist(origin)
            self.origin = origin
        self.connection_status = "Hermes settings saved."

    def test(self):
        if self.testing:
            raise VoiceError("The Hermes connection test is already running.")
        self.refresh()
        key = self.connection_key()
        origin = self.origin
        self.testing = True
        self.connection_status = f"Checking saved endpoint {origin}…"

        def checked(code, data):
            self.testing = False
            if self.closed or origin != self.origin:
                return
            endpoints = data.get("endpoints")
            detail = f" (HTTP {code})" if code else ""
            self.connection_status = ("Connected to Hermes Runs API." if code == 200 and
                                      isinstance(endpoints, dict) and "runs" in endpoints else
                                      f"Hermes Runs API unavailable{detail}.")

        self.api.json(origin, key, "/v1/capabilities", checked)

    def send(self, prompt):
        if not isinstance(prompt, str) or not 1 <= len(prompt.strip()) <= 12000:
            raise VoiceError("Enter a Hermes message of up to 12,000 characters.")
        with self._edit():
            if self.pending:
                raise VoiceError("Check or finish the previous Hermes run.")
            key = self.connection_key()
            if not self.submission.tryLock(0):
                raise VoiceError("Hermes is still accepting a submission.")
            turn = {"prompt": prompt.strip(), "status": "pending", "claim": uuid4().hex}
            self.turns.append(turn)
            try:
                self.persist()
            except VoiceError:
                self.turns.pop()
                self.submission.unlock()
                raise
            self.pending, self.activity = turn, []
        context = []
        remaining = 24000
        previous = [entry for entry in self.turns[:-1] if entry["status"] == "completed" and entry.get("reply")]
        for turn in reversed(previous[-8:]):
            remaining -= len(turn["prompt"]) + len(turn["reply"])
            if remaining < 0:
                break
            context[0:0] = [{"role": "user", "content": turn["prompt"]},
                            {"role": "assistant", "content": turn["reply"]}]
        self.acknowledge = False
        self.status = "Submitting to Hermes…"
        try:
            self.api.json(self.origin, key, "/v1/runs", self.admitted, claim=turn["claim"],
                          body={"input": turn["prompt"], "conversation_history": context})
        except (OSError, ValueError):
            self.admitted(0, {})

    def admitted(self, code, data):
        try:
            if not self.closed and self.pending:
                self._admitted(code, data)
        finally:
            self.submission.unlock()

    def _admitted(self, code, data):
        run = data.get("run_id")
        if code == 202 and isinstance(run, str) and RUN_ID.fullmatch(run):
            claim = self.claim
            self.pending["run"] = run
            saved = False
            try:
                self._write(self.receipt, {"claim": claim, "run": run})
                saved = True
            except VoiceError:
                pass
            try:
                with self._edit():
                    if self.claim != claim:
                        return
                    self.persist()
                    saved = True
            except VoiceError:
                if not saved:
                    self.activity.append("Could not save the run ID.")
            self.activity.append(f"Run accepted · {run}")
            self.status = "Hermes is working…"
            self.attach()
            self.poll.start()
            return
        if code in {400, 401, 403, 404, 405, 422, 429}:
            self.finish("failed", detail=f"Hermes declined the request (HTTP {code}).")
        else:
            detail = f" (HTTP {code})" if code else ""
            self.status = f"Could not confirm submission{detail}. Check Hermes before acknowledging it."
            self.acknowledge = True

    def attach(self):
        if self.watched != self.run_id:
            try:
                key = self.connection_key()
            except VoiceError:
                return
            self.watched = self.run_id
            self.stream = self.api.events(self.origin, key, self.run_id, self.receive_event, self.stream_closed)

    def stream_closed(self, reply):
        if self.stream is reply:
            self.stream = self.watched = None

    def receive_event(self, event, data):
        phases = {b"tool.started": "Started", b"tool.completed": "Finished", b"tool.failed": "Failed"}
        if event in phases:
            phase = "Failed" if data.get("error") else phases[event]
            self.activity.append(f"{phase} · {str(data.get('tool', 'Tool'))[:100]}")
        elif event == b"message.interim" and isinstance(data.get("text"), str):
            self.activity.append(data["text"][:500])
        del self.activity[:-100]

    def check(self):
        self.refresh()
        if self.closed or not self.run_id or self.busy:
            return
        self.poll.stop()
        try:
            key = self.connection_key()
        except VoiceError as exc:
            self.status = str(exc)
            return
        self.busy = True
        self.attach()
        self.api.json(self.origin, key, f"/v1/runs/{self.run_id}", self._current_reply(self.checked))

    def _current_reply(self, callback):
        pending = self.claim, self.run_id

        def receive(code, data):
            self.refresh()
            if not self.closed and self.pending and pending == (self.claim, self.run_id):
                callback(code, data)

        return receive

    def checked(self, code, data):
        if self.closed:
            return
        self.busy = False
        if code != 200 or data.get("run_id") != self.run_id:
            detail = f" (HTTP {code})" if code else ""
            self.status = f"Could not check the run{detail}. Check again or verify it in Hermes."
            self.acknowledge = code == 404
            if code == 0 or 500 <= code < 600:
                self.poll.start()
        elif (state := str(data.get("status"))) in TERMINAL:
            reply = data.get("output")
            self.finish(state, reply if isinstance(reply, str) and state in {"completed", "incomplete"} else "")
        elif state == "unknown":
            self.status = "Hermes reports an unknown outcome. Verify the run before acknowledging it."
            self.acknowledge = True
        else:
            self.status = "Hermes status · " + state.replace("_", " ")[:100]
            self.acknowledge = False
            self.poll.start()

    def cancel(self):
        self.refresh()
        if self.closed or not self.run_id or self.busy:
            return
        key = self.connection_key()
        self.poll.stop()
        self.busy = True
        self.status = "Requesting cancellation…"
        self.api.json(self.origin, key, f"/v1/runs/{self.run_id}/stop", self._current_reply(self.cancelled), body={})

    def cancelled(self, code, _data):
        if self.closed:
            return
        self.busy = False
        if code in {200, 202}:
            self.status = "Waiting for Hermes to stop…"
            self.poll.start()
        else:
            self.status = "Could not confirm cancellation. Check the run status."
            if code == 0 or 500 <= code < 600:
                self.poll.start()

    def acknowledge_run(self):
        self.refresh()
        if self.pending and not self.busy and self.acknowledge:
            if not self.submission.tryLock(0):
                raise VoiceError("Hermes is still accepting this submission.")
            try:
                self.finish("outcome unknown", detail="Unknown run outcome acknowledged.")
            finally:
                self.submission.unlock()

    def finish(self, state, reply="", *, detail=None):
        identity = self.claim, self.run_id
        try:
            with self._edit():
                if not self.pending or identity != (self.claim, self.run_id):
                    return
                self.poll.stop()
                self.detach()
                previous = dict(self.pending)
                self.pending.update(status=state, reply=reply)
                try:
                    self.persist()
                except VoiceError:
                    self.pending.clear()
                    self.pending.update(previous)
                    raise
                self.pending = None
        except VoiceError as exc:
            self.status = str(exc)
            return
        self.acknowledge = False
        self.status = detail or f"Hermes run {state}."

    def detach(self):
        self.watched = None
        if self.stream is not None:
            stream, self.stream = self.stream, None
            stream.abort()

    def close(self):
        self.closed = True
        self.submission.unlock()
        self.poll.stop()
        self.detach()
