"""Headless ownership of Codex threads, turns and approval decisions."""

from datetime import datetime, timezone
from functools import lru_cache
import json
import logging
import os
from pathlib import Path
import re
import subprocess
from threading import Condition, Lock, Thread
from time import monotonic
from uuid import uuid4

from .codex_activity import DELTAS, MAX_TEXT, MAX_TURNS, bounded, put_item, turn_snapshot, turn_view, update_delta, update_item
from .codex_media import MAX_IMAGE_BYTES, MAX_IMAGES, image_inputs
from .codex_rpc import CodexRpc, NO_WINDOW, reject_unsolicited
from .codex_skills import CodexSkills
from . import codex_worktrees
from .codex_management import CodexManagement
from .contracts import VoiceError


IDENT = re.compile(r"[0-9a-f]{32}")
APPROVALS = {
    "item/commandExecution/requestApproval": "Run a command",
    "item/fileChange/requestApproval": "Apply file changes",
    "item/permissions/requestApproval": "Grant permissions for this turn",
}
PERMISSIONS = "item/permissions/requestApproval"
CATALOG_RPC_SECONDS = 48
BACKGROUND_TASKS_PROTOCOL = 2
USAGE_SECONDS = 8
LOG = logging.getLogger(__name__)


def background(target, *args):
    Thread(target=target, args=args, name="codex-session", daemon=True).start()


def branch(root):
    try:
        result = subprocess.run(["git", "-C", root, "rev-parse", "--abbrev-ref", "HEAD"],
                                capture_output=True, timeout=2, creationflags=NO_WINDOW)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    name = result.stdout.decode("utf-8", "replace").strip()
    return ("Detached HEAD" if name == "HEAD" else name[:240]) if result.returncode == 0 else ""


@lru_cache(maxsize=1)
def source_revision():
    root = Path(__file__).resolve().parents[2]
    try:
        result = subprocess.run(["git", "-C", str(root), "rev-parse", "--short", "HEAD"],
                                capture_output=True, timeout=1, creationflags=NO_WINDOW)
    except (OSError, subprocess.TimeoutExpired):
        return None
    revision = result.stdout.decode("ascii", "replace").strip()
    return revision if result.returncode == 0 and re.fullmatch(r"[a-f0-9]{7,64}", revision) else None


class CodexSessions:
    def __init__(self, directory, root, command, remote_config=None):
        self.directory, self.root, self.command = directory, root, command
        self.source_revision = source_revision()
        self.directory.mkdir(parents=True, exist_ok=True)
        self.roots = (remote_config or {}).get("roots", {})
        self.remote_full = (remote_config or {}).get("allow_full") is True
        self.lock = Lock()
        self.checkout_lock = Lock()
        self.catalog_lock = Lock()
        self.catalog_cache = None
        self.usage_lock = Lock()
        self.usage_cache = None
        self.sessions = {}
        self.preparing = set()
        self.closed = False
        for path in directory.glob("*.json"):
            if IDENT.fullmatch(path.stem):
                record = json.loads(path.read_text(encoding="utf-8"))
                self.sessions[path.stem] = CodexSession(self, path.stem, record)
        self.management = CodexManagement(self)
        self.skills = CodexSkills(self)

    def root_for(self, scope, value):
        raw = self.roots.get(value) if scope == "remote" else value
        if (not raw or not Path(raw).is_absolute() or raw.startswith(("\\\\", "//"))
                or not (root := Path(raw).resolve()).is_dir() or str(root).startswith(("\\\\", "//"))):
            raise VoiceError("Choose an available project directory on the selected machine.")
        return str(root)

    def catalog(self, scope):
        deadline = monotonic() + CATALOG_RPC_SECONDS
        with self.catalog_lock:
            if self.catalog_cache is None or monotonic() - self.catalog_cache[0] > 45:
                if monotonic() >= deadline:
                    raise VoiceError("Timed out waiting for the Codex model catalog.")
                rpc = CodexRpc(self.command, self.root, reject_unsolicited, lambda _: None)
                try:
                    rpc.initialize(deadline=deadline)
                    models = []
                    cursor = None
                    while True:
                        page = rpc.call("model/list", {"limit": 100, "cursor": cursor}, deadline=deadline)
                        models.extend({
                            "id": model["model"], "name": model["displayName"],
                            "efforts": [effort["reasoningEffort"] for effort in model["supportedReasoningEfforts"]],
                            "defaultEffort": model["defaultReasoningEffort"], "default": model["isDefault"],
                        } for model in page["data"] if not model.get("hidden"))
                        cursor = page.get("nextCursor")
                        if not cursor or len(models) >= 300:
                            break
                    auth = rpc.call("account/read", {"refreshToken": False}, deadline=deadline)
                    ready = bool(auth.get("account")) or not auth.get("requiresOpenaiAuth", True)
                    self.catalog_cache = monotonic(), {"models": models, "signedIn": ready}
                finally:
                    rpc.close()
            return {**self.catalog_cache[1], "roots": sorted(self.roots) if scope == "remote" else [],
                    "defaultRoot": str(self.root) if scope == "local" else "",
                    "fullAccess": scope == "local" or self.remote_full, "turnSettings": True,
                    "isolatedWorktrees": True, "backgroundTasks": scope == "local",
                    "backgroundTasksProtocol": BACKGROUND_TASKS_PROTOCOL if scope == "local" else None,
                    "imageAttachments": {"count": MAX_IMAGES, "bytes": MAX_IMAGE_BYTES}}

    def list(self, scope):
        with self.lock:
            sessions = reversed(list(self.sessions.values()))
        return [session.info() for session in sessions
                if session.record["scope"] == scope and not session.record.get("deleted")]

    def processes(self):
        with self.lock:
            sessions = tuple(self.sessions.values())
        children = [row for session in sessions if (row := session.runtime_process()) is not None]
        return {"pid": os.getpid(), "revision": self.source_revision, "sessions": children}

    def usage(self):
        deadline = monotonic() + USAGE_SECONDS
        if not self.usage_lock.acquire(timeout=USAGE_SECONDS):
            return {"windows": []}
        try:
            if self.usage_cache and monotonic() - self.usage_cache[0] < 55:
                return self.usage_cache[1]
            windows = []
            try:
                rpc = CodexRpc(self.command, self.root, reject_unsolicited, lambda _: None)
                try:
                    rpc.initialize(deadline=deadline)
                    result = rpc.call("account/rateLimits/read", None, deadline=deadline)
                finally:
                    rpc.close()
                limits = (result.get("rateLimitsByLimitId") or {}).get("codex") or result.get("rateLimits") or {}
                for key in ("primary", "secondary"):
                    window = limits.get(key)
                    if not isinstance(window, dict):
                        continue
                    used, duration, reset = (window.get(field) for field in
                                             ("usedPercent", "windowDurationMins", "resetsAt"))
                    if type(used) is int and type(duration) is int and duration > 0:
                        windows.append({"remainingPercent": max(0, min(100, 100 - used)),
                                        "durationMinutes": duration, "resetsAt": reset if type(reset) is int else None})
            except (VoiceError, OSError):
                pass
            response = {"windows": windows}
            self.usage_cache = monotonic(), response
            return response
        finally:
            self.usage_lock.release()

    def lookup(self, scope, ident):
        with self.lock:
            session = self.sessions.get(ident)
        if session is None or session.record["scope"] != scope:
            raise VoiceError("This Codex session is unavailable on the selected machine.")
        return session

    def get(self, scope, ident, *, for_stop=False, for_events=False):
        session = self.lookup(scope, ident)
        if for_events and session.read_only():
            return session
        if session.record.get("deleted"):
            raise VoiceError("This Codex conversation was deleted.")
        if not (for_stop and session.record.get("backgroundTask")):
            session.check_root(for_stop=for_stop)
        return session

    def check_settings(self, scope, model, effort, access, catalog=None):
        if access not in ("restricted", "full") or access == "full" and scope == "remote" and not self.remote_full:
            raise VoiceError("Full access is disabled on this machine.")
        if catalog is None:
            cached = self.catalog_cache
            catalog = cached[1] if cached else self.catalog(scope)
        if not any(item["id"] == model and effort in item["efforts"] for item in catalog["models"]):
            raise VoiceError("Choose a supported Codex model and reasoning effort.")

    def create(self, scope, data):
        ident = data.get("id")
        if not isinstance(ident, str) or not IDENT.fullmatch(ident):
            raise VoiceError("Invalid Codex session settings.")
        with self.lock:
            if self.closed:
                raise VoiceError("The Codex service is stopping.")
            if ident in self.preparing:
                raise VoiceError("This Codex task is already being prepared. Try again shortly.")
            session = self.sessions.get(ident)
            if session is not None and session.record["scope"] != scope:
                raise VoiceError("This Codex session is unavailable on the selected machine.")
            prepare = session is None or session.worktree_pending()
            if prepare:
                self.preparing.add(ident)
        if not prepare:
            return self.get(scope, ident).info()
        try:
            if session is None:
                session = self.new_session(scope, ident, data)
            if session.worktree_pending():
                session.prepare_worktree()
            return self.get(scope, ident).info()
        finally:
            with self.lock:
                self.preparing.remove(ident)

    def worktree_path(self, ident):
        return str(self.directory.parent.resolve() / "codex-worktrees" / ident)

    def new_session(self, scope, ident, data):
        place, model, effort, access = (data.get(key) for key in ("root", "model", "effort", "access"))
        name = data.get("name", "")
        isolated = data.get("worktree", False)
        background_task = data.get("backgroundTask", False)
        if (not all(isinstance(value, str) for value in (place, model, effort, access, name))
                or len(name) > 80 or type(isolated) is not bool or type(background_task) is not bool
                or background_task and (scope != "local" or not isolated or access != "restricted")):
            raise VoiceError("Invalid Codex session settings.")
        source = self.root_for(scope, place)
        catalog = self.catalog(scope)
        self.check_settings(scope, model, effort, access, catalog)
        record = {"scope": scope, "place": place, "model": model,
                  "effort": effort, "access": access, "name": name.strip() or Path(source).name or source,
                  "created": datetime.now(timezone.utc).isoformat(),
                  "thread": None, "has_history": False, "pending": None, "receipts": [], "notice": ""}
        if isolated:
            record.update(root=self.worktree_path(ident), worktree=codex_worktrees.plan(source))
        else:
            record.update(root=source, branch=branch(source))
        if background_task:
            record.update(backgroundTask=True, taskResult=None)
        session = CodexSession(self, ident, record)
        with self.checkout_lock:
            if self.root_for(scope, place) != source:
                raise VoiceError("The project directory changed during session creation.")
            with self.lock:
                if self.closed:
                    raise VoiceError("The Codex service is stopping.")
                session.save()
                self.sessions[ident] = session
        return session

    def close(self):
        with self.lock:
            self.closed = True
            sessions = list(self.sessions.values())
        for session in sessions:
            session.close()


class CodexSession:
    def __init__(self, owner, ident, record):
        self.owner, self.id, self.record = owner, ident, record
        if worktree := record.get("worktree"):
            # Older records only saved a branch field that could be overwritten by observation.
            record["branch"] = worktree.setdefault("branch", f"codex/task-{ident}")
        self.changed = Condition()
        self.io = Lock()
        self.rpc = None
        self.rpc_access = None
        self.revision = 0
        self.turns = []
        self.active = None
        self.approvals = {}
        self.hydrated = not record["thread"]
        self.loading = False
        self.closed = False
        self.pending_task_result = None
        self.maintaining = False
        if record["pending"]:
            record["notice"] = "The service stopped during a turn. Check the conversation before sending again."
            record["pending"] = None
            self.save()

    def save(self, record=None):
        path = self.owner.directory / f"{self.id}.json"
        temporary = path.with_suffix(".tmp")
        with temporary.open("w", encoding="utf-8") as file:
            json.dump(self.record if record is None else record, file, ensure_ascii=False)
            file.flush()
            os.fsync(file.fileno())
        temporary.replace(path)

    def check_root(self, *, for_stop=False):
        if self.read_only():
            raise VoiceError("This Codex conversation is read-only.")
        scope, place, root = (self.record[key] for key in ("scope", "place", "root"))
        worktree = self.record.get("worktree")
        if self.owner.root_for(scope, place) != (worktree["source"] if worktree else root):
            raise VoiceError("The session’s directory is no longer authorized on this machine.")
        if worktree:
            if self.worktree_pending():
                raise VoiceError("Complete the isolated worktree setup from Saved session first.")
            if root != self.owner.worktree_path(self.id):
                raise VoiceError("The isolated Git worktree is unavailable at its saved path.")
            if not for_stop and codex_worktrees.git_directory(
                    root, worktree["common"], worktree["branch"]) != worktree["gitDir"]:
                raise VoiceError("The isolated Git worktree is unavailable at its saved path.")

    def worktree_pending(self):
        worktree = self.record.get("worktree")
        return worktree is not None and "gitDir" not in worktree

    def read_only(self):
        worktree = self.record.get("worktree", {})
        return bool(self.record.get("archived") or self.record.get("deletionPending")
                    or self.record.get("deleted") or worktree.get("removed") or worktree.get("removalPending"))

    def replace_record(self, **changes):
        record = {**self.record, **changes}
        self.save(record)
        self.record = record
        self.signal()

    def prepare_worktree(self):
        scope, place, root, worktree = (self.record[key] for key in ("scope", "place", "root", "worktree"))
        if self.owner.root_for(scope, place) != worktree["source"] or root != self.owner.worktree_path(self.id):
            raise VoiceError("The source project is no longer authorized on this machine.")
        git_dir = codex_worktrees.prepare(root, worktree["branch"], worktree)
        with self.changed:
            ready = {**self.record, "worktree": {**worktree, "gitDir": git_dir}}
            self.save(ready)
            self.record = ready

    def allowed_access(self):
        if self.record["scope"] == "remote" and not self.owner.remote_full:
            return "restricted"
        return self.record["access"]

    def info(self):
        with self.changed:
            info = {"id": self.id, **{key: self.record[key] for key in
                    ("root", "branch", "model", "effort", "name", "created")},
                    "access": self.allowed_access(), "active": self.active is not None}
            if self.record.get("backgroundTask"):
                info["backgroundTask"] = True
            info.update(updated=self.record.get("updated", info["created"]), favorite=bool(self.record.get("favorite")),
                        done=bool(self.record.get("done")), archived=bool(self.record.get("archived")),
                        deleted=bool(self.record.get("deleted")), deletionPending=bool(self.record.get("deletionPending")),
                        waiting=bool(self.approvals), readOnly=self.read_only(), maintaining=self.maintaining)
            if worktree := self.record.get("worktree"):
                info["worktree"] = {"base": worktree["base"], "source": worktree["source"],
                                    "pending": self.worktree_pending()}
                for key in ("removed", "removalPending"):
                    if worktree.get(key):
                        info["worktree"][key] = worktree[key]
            return info

    def runtime_process(self):
        with self.changed:
            rpc = self.rpc
            if self.record["scope"] != "local" or rpc is None or rpc.closed or rpc.process.poll() is not None:
                return None
            state = ("Waiting for approval" if self.approvals else "Running" if self.active
                     else "Opening" if self.loading else "Idle")
            return {"pid": rpc.process.pid, "name": self.record["name"], "state": state,
                    "folder": Path(self.record["root"]).name, "branch": self.record["branch"]}

    def signal(self):
        self.revision += 1
        self.changed.notify_all()

    def frames(self):
        self.load()
        last = -1
        last_keys = None
        deadline = monotonic() + 30
        while monotonic() < deadline:
            with self.changed:
                if self.closed or self.record.get("deleted"):
                    return
                if last == self.revision:
                    self.changed.wait_for(lambda: last != self.revision or self.closed, timeout=1.5)
                if self.closed or self.record.get("deleted"):
                    return
                if last == self.revision:
                    frame = None
                else:
                    last = self.revision
                    keys = tuple(turn.get("key", turn["id"]) for turn in self.turns)
                    reset = keys != last_keys
                    last_keys = keys
                    turns = self.turns if reset else self.turns[-1:]
                    frame = {
                        "session": self.info(), "loading": self.loading,
                        "activeRequest": self.record["pending"],
                        "starting": bool(self.active and not self.active["id"]),
                        "stopping": bool(self.active and self.active["stopping"]),
                        "notice": self.record["notice"],
                        "approvals": [request["view"] for request in self.approvals.values()],
                        "reset": reset,
                        "turns": [turn_snapshot(turn) for turn in turns],
                    }
                    frame = json.dumps(frame, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            yield (frame or b"") + b"\n"
            # Coalesce token bursts while retaining the latest state for reconnect.
            if frame:
                with self.changed:
                    self.changed.wait_for(lambda: self.closed, timeout=0.1)

    def load(self):
        with self.changed:
            if self.hydrated or self.loading or self.active or self.closed or self.maintaining:
                return
            self.loading = True
            self.signal()
        background(self._load)

    def _load(self):
        try:
            if self.read_only():
                with self.io:
                    thread = self.record["thread"]
                    history = self.owner.management.history(thread, self.record["has_history"])
                    with self.changed:
                        self.turns = history
                        self.hydrated = True
            else:
                self.connect(create=False)
        except (VoiceError, OSError) as exc:
            with self.changed:
                self.record["notice"] = bounded(str(exc))
        finally:
            with self.changed:
                self.loading = False
                self.signal()

    def options(self, access):
        full = access == "full"
        options = {"cwd": self.record["root"], "model": self.record["model"], "approvalsReviewer": "user",
                   "sandbox": "danger-full-access" if full else "workspace-write",
                   "approvalPolicy": "never" if full else "on-request"}
        if self.record.get("backgroundTask"):
            options.update(approvalPolicy="never", config={"sandbox_workspace_write.network_access": False,
                                                            "sandbox_workspace_write.writable_roots": [],
                                                            "shell_environment_policy.inherit": "core",
                                                            "web_search": "disabled", "features.apps": False,
                                                            "features.plugins": False, "features.hooks": False,
                                                            "features.plugin_hooks": False,
                                                            "orchestrator.mcp.enabled": False})
        return options

    def disable_background_integrations(self, rpc, options):
        # App Server merges tables recursively. Disable each effective entry by name.
        response = rpc.call("config/read", {"cwd": self.record["root"], "includeLayers": False})
        config = response.get("config") if isinstance(response, dict) else None
        if not isinstance(config, dict):
            raise VoiceError("Codex could not confirm the background task's integration configuration.")
        for key in ("mcp_servers", "plugins"):
            entries = config.get(key, {})
            if not isinstance(entries, dict):
                raise VoiceError("Codex returned an invalid background integration configuration.")
            options["config"][key] = {name: {"enabled": False} for name in entries}
        options["config"]["plugins"]["_default"] = {"enabled": False}

    @staticmethod
    def verify_background_integrations(rpc, thread):
        params = {"threadId": thread, "detail": "toolsAndAuthOnly", "limit": 16}
        deadline = monotonic() + 12
        cursors = set()
        while True:
            status = rpc.call("mcpServerStatus/list", params, deadline=deadline)
            data = status.get("data") if isinstance(status, dict) else None
            if not isinstance(data, list) or any(not isinstance(server, dict) or
                    server.get("runtimeStatus") != "disabled" or server.get("tools") != {} for server in data):
                raise VoiceError("Codex reported an available MCP server. Background work requires disabled integrations.")
            cursor = status.get("nextCursor")
            if cursor is None:
                return
            if not isinstance(cursor, str) or not cursor or cursor in cursors:
                raise VoiceError("Codex could not confirm the background task's MCP server list.")
            cursors.add(cursor)
            params["cursor"] = cursor

    def connect(self, create=True):
        with self.io:
            self.check_root()
            with self.changed:
                if self.closed:
                    raise VoiceError("The Codex service is stopping.")
                original = self.rpc
                access = self.allowed_access()
                if original and not original.closed and self.rpc_access == access:
                    return original
                self.rpc = None
                thread = self.record["thread"]
            if original:
                original.close()
            rpc = CodexRpc(self.owner.command, self.record["root"], self.event, self.disconnected)
            try:
                rpc.initialize()
                options = self.options(access)
                is_task = self.record.get("backgroundTask")
                if is_task:
                    self.disable_background_integrations(rpc, options)
                history = []
                if thread:
                    try:
                        rpc.call("thread/resume", {**options, "threadId": thread, "excludeTurns": True})
                    except VoiceError as exc:
                        # Codex assigns an ID before it writes the first-turn rollout.
                        if self.record["has_history"] or str(exc) != f"no rollout found for thread id {thread}":
                            raise
                        thread = None
                    if thread:
                        if is_task:
                            self.verify_background_integrations(rpc, thread)
                        page = rpc.call("thread/turns/list", {"threadId": thread, "limit": MAX_TURNS,
                                                              "itemsView": "full", "sortDirection": "desc"})
                        history = [turn_view(turn) for turn in reversed(page["data"])]
                        for turn in history:
                            if turn["status"] == "inProgress":
                                turn["status"] = "interrupted"
                if not thread and create:
                    result = rpc.call("thread/start", options)
                    thread = result["thread"]["id"]
                    if is_task:
                        self.verify_background_integrations(rpc, thread)
                with self.changed:
                    if self.closed or rpc.closed:
                        raise VoiceError("Codex disconnected before the session opened.")
                    self.record["thread"] = thread
                    self.record["has_history"] |= bool(history)
                    self.save()
                    provisional = [turn for turn in self.turns if turn["id"] == "pending"]
                    self.turns = (history + provisional)[-MAX_TURNS:]
                    self.hydrated = True
                    self.rpc = rpc if thread else None
                    self.rpc_access = access
                    self.signal()
                if thread:
                    return rpc
                rpc.close()
                return None
            except BaseException:
                rpc.close()
                raise

    def send(self, data, *, media=False):
        ident, prompt = data.get("id"), data.get("text")
        if not isinstance(ident, str) or not IDENT.fullmatch(ident) or not isinstance(prompt, str) \
                or (not prompt.strip() and not media) or len(prompt) > MAX_TEXT:
            raise VoiceError(f"Enter a prompt of 1–{MAX_TEXT} characters.")
        try:
            prompt.encode("utf-8")
        except UnicodeEncodeError as exc:
            raise VoiceError("The prompt contains invalid Unicode text.") from exc
        settings = data.get("settings")
        if self.record.get("backgroundTask") and (ident != self.id or settings is not None or media):
            raise VoiceError("This session belongs to an isolated background task.")
        with self.changed:
            if not self.check_send(ident):
                return
        images = image_inputs(data.get("images")) if media else []
        if not media and "images" in data:
            raise VoiceError("Use the Codex media submission route for attachments.")
        if settings is not None:
            if not isinstance(settings, dict) or not all(isinstance(settings.get(key), str)
                                                         for key in ("model", "effort", "access")):
                raise VoiceError("Invalid Codex turn settings.")
            model, effort, access = (settings[key] for key in ("model", "effort", "access"))
            self.owner.check_settings(self.record["scope"], model, effort, access)
        with self.changed:
            if not self.check_send(ident):
                return
            receipt = {"id": None, "rpc": None, "stopping": False, "interrupting": False}
            old = self.record.copy()
            self.record.update(pending=ident, receipts=[*old["receipts"], ident], notice="", done=False,
                               updated=datetime.now(timezone.utc).isoformat())
            if settings is not None:
                self.record.update(model=model, effort=effort, access=access)
            self.record["access"] = self.allowed_access()
            try:
                self.save()
            except OSError:
                self.record = old
                raise
            self.active = receipt
            display = turn_view({"id": "pending", "status": "inProgress"})
            display["key"] = ident
            put_item(display, "prompt", "user", "You", prompt, "completed", image_count=len(images))
            self.turns = (self.turns + [display])[-MAX_TURNS:]
            self.signal()
        background(self._send, receipt, prompt, images)

    def check_send(self, ident):
        if self.maintaining or self.read_only():
            raise VoiceError("This Codex conversation is read-only or undergoing maintenance.")
        if ident in self.record["receipts"]:
            return False
        if self.closed or self.active or self.loading:
            raise VoiceError("This session already has an active turn, is loading or is stopping.")
        return True

    def _send(self, receipt, prompt, images=()):
        rpc = None
        try:
            rpc = self.connect()
            worktree = self.record.get("worktree")
            current_branch = worktree["branch"] if worktree else branch(self.record["root"])
            with self.changed:
                if self.active is not receipt:
                    return
                if receipt["stopping"]:
                    self.finish("interrupted")
                    return
                receipt["rpc"] = rpc
                self.record["branch"] = current_branch
                thread = self.record["thread"]
            inputs = [{"type": "text", "text": prompt}] if prompt.strip() else []
            inputs.extend(images)
            params = {"threadId": thread, "input": inputs, "model": self.record["model"],
                      "effort": self.record["effort"], "summary": "concise"}
            if self.record.get("backgroundTask"):
                params.update(approvalPolicy="never", sandboxPolicy={"type": "workspaceWrite", "writableRoots": [],
                                                                    "networkAccess": False, "excludeTmpdirEnvVar": True,
                                                                    "excludeSlashTmp": True})
            result = rpc.call("turn/start", params)
            with self.changed:
                if self.active is receipt:
                    self.bind_turn(result["turn"]["id"])
                    if result["turn"]["status"] != "inProgress":
                        self.finish(result["turn"]["status"])
                    else:
                        self.interrupt_if_ready()
        except (VoiceError, OSError) as exc:
            # An ambiguous send must retire this transport before another turn is admitted.
            with self.changed:
                if self.active is not receipt:
                    return
                if rpc is not None and rpc is self.rpc:
                    self.rpc = None
                    receipt["rpc"] = None
                    self.approvals.clear()
                    self.signal()
            try:
                if rpc:
                    rpc.close()
            finally:
                with self.changed:
                    if self.active is receipt:
                        self.finish("failed", str(exc))

    def bind_turn(self, ident):
        self.active["id"] = ident
        self.turns[-1]["id"] = ident
        self.signal()

    def finish(self, status, notice=""):
        self.turns[-1]["status"] = status
        if self.turns[-1]["id"] == "pending":
            self.turns[-1]["id"] = self.record["pending"]
        self.active = None
        self.approvals.clear()
        terminal = {**self.record, "pending": None, "notice": bounded(notice),
                    "updated": datetime.now(timezone.utc).isoformat()}
        is_task = terminal.get("backgroundTask")
        if is_task:
            output = "\n\n".join(item["text"] for item in self.turns[-1]["items"].values()
                                  if item["kind"] == "assistant")
            terminal["taskResult"] = {"status": status, "summary": bounded(output), "notice": bounded(notice)}
        try:
            self.save(terminal)
        except OSError:
            LOG.exception("Could not save terminal Codex session metadata.")
            if is_task:
                self.pending_task_result = terminal["taskResult"]
                self.turns[-1]["status"] = "failed"
                self.record.update(pending=None, updated=terminal["updated"],
                                   notice="Codex could not save the background task's terminal result.")
            else:
                self.record = terminal
        else:
            self.record = terminal
        self.signal()

    def task_result(self):
        with self.changed:
            if not self.record.get("backgroundTask"):
                raise VoiceError("This session does not belong to a background task.")
            if self.active:
                return {"status": "running"}
            if self.pending_task_result is not None:
                terminal = {**self.record, "taskResult": self.pending_task_result,
                            "notice": self.pending_task_result["notice"]}
                try:
                    self.save(terminal)
                except OSError:
                    return {"status": "persistence_failed", "notice": self.record["notice"]}
                self.record = terminal
                self.pending_task_result = None
                if self.turns:
                    self.turns[-1]["status"] = self.record["taskResult"]["status"]
                self.signal()
            if self.record["taskResult"]:
                return self.record["taskResult"]
            return {"status": "interrupted" if self.record["receipts"] else "ready"}

    def stop(self, data):
        with self.changed:
            if self.active and data.get("id") == self.record["pending"]:
                self.active["stopping"] = True
                self.interrupt_if_ready()
                self.signal()
            elif self.active:
                raise VoiceError("That turn is no longer active.")
            elif self.record.get("backgroundTask") and not self.record["receipts"]:
                if data.get("id") != self.id:
                    raise VoiceError("Choose the request ID for this background task.")
                # A cancel can arrive while a timed-out send is still being admitted.
                # Persist the receipt before acknowledging the cancel so a late send is a no-op.
                terminal = {**self.record, "receipts": [self.id],
                            "taskResult": {"status": "interrupted", "summary": "",
                                           "notice": "Cancelled before a Codex turn started."}}
                self.save(terminal)
                self.record = terminal
                self.signal()

    def interrupt_if_ready(self):
        receipt = self.active
        if receipt["stopping"] and receipt["id"] and receipt["rpc"] and not receipt["interrupting"]:
            receipt["interrupting"] = True
            background(self._interrupt, receipt["rpc"], receipt)

    def _interrupt(self, rpc, receipt):
        try:
            rpc.call("turn/interrupt", {"threadId": self.record["thread"], "turnId": receipt["id"]})
        except VoiceError as exc:
            with self.changed:
                if self.active is receipt:
                    receipt.update(stopping=False, interrupting=False)
                    self.record["notice"] = bounded(str(exc))
                    self.signal()

    def approve(self, data):
        ident, decision = data.get("id"), data.get("decision")
        with self.changed:
            request = self.approvals.get(ident) if isinstance(ident, str) else None
            if not request or decision not in ("accept", "decline") or decision not in request["decisions"]:
                raise VoiceError("This approval is no longer available.")
            result = {"decision": decision}
            if request["permissions"] is not None:
                result = {"permissions": request["permissions"] if decision == "accept" else {}, "scope": "turn"}
            self.rpc.write({"id": request["rpc_id"], "result": result})
            del self.approvals[ident]
            self.signal()

    def event(self, rpc, message):
        method, params = message["method"], message.get("params") or {}
        with self.changed:
            if rpc is self.rpc and method == "serverRequest/resolved":
                for ident, request in list(self.approvals.items()):
                    if params.get("requestId") == request["rpc_id"]:
                        del self.approvals[ident]
                        self.signal()
                return
            if (rpc is not self.rpc or not self.active or self.active["rpc"] is not rpc
                    or params.get("threadId") != self.record["thread"]):
                reject_unsolicited(rpc, message)
                return
            ident = (params.get("turn") or {}).get("id") or params.get("turnId")
            if not self.active["id"] and method in ("turn/started", "turn/completed"):
                self.bind_turn(ident)
            if not ident or self.active["id"] != ident:
                reject_unsolicited(rpc, message)
                return
            display = self.turns[-1]
            if "id" in message:
                if method in APPROVALS and self.record.get("backgroundTask"):
                    result = {"scope": "turn", "permissions": {}} if method == PERMISSIONS else {"decision": "decline"}
                    rpc.write({"id": message["id"], "result": result}, wait=False)
                elif method in APPROVALS:
                    self._approval(message["id"], method, params, display)
                else:
                    reject_unsolicited(rpc, message)
            elif method in ("item/started", "item/completed"):
                update_item(display, params["item"], "running" if method == "item/started" else "completed")
            elif method in DELTAS:
                update_delta(display, method, params)
            elif method == "turn/diff/updated":
                put_item(display, "turn-diff", "tool", "Turn diff", params["diff"], "running")
            elif method == "turn/completed":
                turn = params["turn"]
                if "turn-diff" in display["items"]:
                    display["items"]["turn-diff"]["status"] = turn["status"]
                self.record["has_history"] = True
                for item in turn.get("items", []):
                    update_item(display, item, "completed")
                self.finish(turn["status"], (turn.get("error") or {}).get("message", ""))
                return
            elif method == "turn/started":
                self.interrupt_if_ready()
            else:
                return
            self.signal()

    def _approval(self, rpc_id, method, params, turn):
        ident = uuid4().hex
        item = turn["items"].get(params.get("itemId"), {})
        details = [params.get("command") or item.get("title"), params.get("cwd") or params.get("grantRoot"),
                   params.get("reason"), item.get("text") if method.startswith("item/fileChange") else None]
        permissions = None
        if method == PERMISSIONS:
            permissions = params.get("permissions") or {}
            details.append(json.dumps(permissions, ensure_ascii=False, indent=2))
        network = params.get("networkApprovalContext") or {}
        if network.get("host"):
            details.append(f"Network destination: {network['host']} ({network.get('protocol', '')})")
        allowed = params.get("availableDecisions")
        decisions = [value for value in ("accept", "decline") if allowed is None or value in allowed]
        text = "\n".join(filter(None, details))
        can_inspect = (method == PERMISSIONS or method.startswith("item/fileChange") and item.get("text")
                       or method.startswith("item/commandExecution") and (params.get("command") or network.get("host")))
        if not can_inspect or len(text) > MAX_TEXT:
            decisions = [value for value in decisions if value != "accept"]
            text = "Full approval details are unavailable.\n" + text
        if not decisions:
            reject_unsolicited(self.rpc, {"id": rpc_id})
            return
        self.approvals[ident] = {"rpc_id": rpc_id, "decisions": decisions, "permissions": permissions,
                                 "view": {"id": ident, "title": APPROVALS[method], "decisions": decisions,
                                          "text": bounded(text)}}

    def disconnected(self, rpc):
        with self.changed:
            if rpc is self.rpc and self.active and self.active["rpc"] is rpc:
                self.finish("interrupted", "Codex disconnected during a turn. Check the conversation before sending again.")

    def close(self):
        with self.changed:
            self.closed = True
            if self.active:
                self.finish("interrupted", "The Codex service stopped during a turn.")
            self.signal()
        with self.io:
            rpc = self.rpc
            if rpc:
                rpc.close()
