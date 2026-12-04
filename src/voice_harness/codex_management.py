"""Local operator inventory and maintenance for Harness-owned Codex sessions."""

from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from time import monotonic

from . import codex_worktrees
from .codex_activity import MAX_TURNS, turn_view
from .codex_rpc import CodexRpc, CodexRpcError
from .contracts import VoiceError


MANAGER_RPC_SECONDS = 20


class CodexManagement:
    def __init__(self, owner):
        self.owner = owner

    def inventory(self):
        with self.owner.lock:
            sessions = tuple(self.owner.sessions.values())
        directory = self.owner.directory.parent.resolve() / "codex-worktrees"
        claimed = {session.id for session in sessions if session.record.get("worktree")}
        unmatched = []
        if directory.exists() and directory.resolve(strict=True) == directory:
            unmatched = sorted(str(path) for path in directory.iterdir() if path.name.lower() not in claimed)
        return {"sessions": [session.info() for session in sessions
                             if session.record["scope"] == "local"], "unmatched": unmatched}

    def session(self, ident):
        with self.owner.lock:
            session = self.owner.sessions.get(ident)
        if session is None or session.record["scope"] != "local":
            raise VoiceError("Choose a session owned by this machine’s local Codex service.")
        return session

    def settings(self, session, data):
        if len(data) != 1 or any(key not in ("favorite", "done", "archived") or type(value) is not bool
                                 for key, value in data.items()):
            raise ValueError
        with session.changed:
            if session.closed or session.maintaining or session.record.get("deleted"):
                raise VoiceError("This session is unavailable for updates.")
            if session.record.get("deletionPending"):
                raise VoiceError("Resolve the pending conversation deletion first.")
            if (session.active or session.loading) and ("done" in data or "archived" in data):
                raise VoiceError("Wait for the session to become idle before updating it.")
            session.replace_record(**data)
            return session.info()

    def worktree(self, session):
        with session.changed:
            if (session.active or session.loading or session.maintaining) and session.record.get("worktree"):
                return {"state": "busy", "reason": "The session is in use."}
        return self.inspect(session)

    def folder(self, session):
        root = Path(session.record["root"])
        if not session.record.get("worktree") or str(root) != self.owner.worktree_path(session.id):
            raise VoiceError("This session has no Harness-owned worktree.")
        if (not root.is_dir() or root.resolve(strict=True) != root or codex_worktrees.reparse(root.lstat())
                or session.record["worktree"].get("removed")):
            raise VoiceError("The worktree folder is unavailable.")
        return str(root)

    def inspect(self, session):
        worktree, root = session.record.get("worktree"), session.record["root"]
        if not worktree or root != self.owner.worktree_path(session.id):
            raise VoiceError("This session has no Harness-owned worktree.")
        try:
            if self.shared_checkout(session, Path(root)):
                return {"state": "review", "reason": "Another session still uses this checkout."}
            result = codex_worktrees.inspect(root, worktree)
            if result["state"] == "missing" and session.worktree_pending():
                return {"state": "pending", "reason": "Worktree setup is incomplete."}
            return result
        except VoiceError as exc:
            return {"state": "review", "reason": str(exc)}
        except (OSError, RuntimeError):
            return {"state": "review", "reason": "The checkout could not be inspected."}

    def shared_checkout(self, session, root):
        with self.owner.lock:
            others = tuple(self.owner.sessions.values())
        for other in others:
            if other is session:
                continue
            record = other.record
            task = record.get("worktree")
            if (task and task.get("removed")) or (not task and record.get("deleted")):
                continue
            paths = [record["root"], task["source"]] if task else [record["root"]]
            if any(Path(path).is_relative_to(root) for path in paths):
                return True
        return False

    @contextmanager
    def maintain(self, session):
        with session.changed:
            if session.active or session.loading or session.maintaining or session.closed:
                raise VoiceError("Wait for the session to become idle before maintenance.")
            session.maintaining = True
            session.signal()
        try:
            with session.io:
                yield
        finally:
            with session.changed:
                session.maintaining = False
                session.signal()

    def detach(self, session):
        with session.changed:
            rpc, session.rpc = session.rpc, None
        if rpc:
            rpc.close()

    def remove_worktree(self, session):
        with self.maintain(session), self.owner.checkout_lock:
            worktree = session.record.get("worktree")
            if worktree and worktree.get("removed"):
                return
            if session.record.get("deletionPending"):
                raise VoiceError("Resolve the pending conversation deletion first.")
            self.detach(session)
            inspection = self.inspect(session)
            if inspection["state"] != "ready":
                raise VoiceError(inspection["reason"])
            with session.changed:
                worktree = {**worktree, "removalPending": True}
                session.replace_record(worktree=worktree)
            codex_worktrees.remove(session.record["root"], worktree, finalizing=inspection.get("finalizing", False))
            with session.changed:
                session.replace_record(worktree={**worktree, "removalPending": False,
                                                 "removed": datetime.now(timezone.utc).isoformat()})

    def profile_call(self, method, parameters):
        def decline(rpc, message):
            if "id" in message:
                rpc.write({"id": message["id"], "error": {"code": -32600, "message": "No turn is active."}}, wait=False)

        deadline = monotonic() + MANAGER_RPC_SECONDS
        rpc = CodexRpc(self.owner.command, self.owner.root, decline, lambda _: None)
        try:
            rpc.initialize(deadline=deadline)
            return rpc.call(method, parameters, deadline=deadline)
        finally:
            rpc.close()

    def history(self, thread, expected):
        if not thread:
            return []
        try:
            page = self.profile_call("thread/turns/list", {"threadId": thread, "limit": MAX_TURNS,
                                                         "itemsView": "full", "sortDirection": "desc"})
        except CodexRpcError as exc:
            if not expected and str(exc) == f"no rollout found for thread id {thread}":
                return []
            raise
        history = [turn_view(turn) for turn in reversed(page["data"])]
        for turn in history:
            if turn["status"] == "inProgress":
                turn["status"] = "interrupted"
        return history

    def delete(self, session):
        with self.maintain(session):
            if session.record.get("deleted"):
                return
            if session.record.get("worktree", {}).get("removalPending"):
                raise VoiceError("Resolve pending worktree removal before deleting the conversation.")
            thread = session.record["thread"]
            if thread:
                self.detach(session)
                pending = bool(session.record.get("deletionPending"))
                with session.changed:
                    session.replace_record(deletionPending=True)
                try:
                    self.profile_call("thread/delete", {"threadId": thread})
                except CodexRpcError as exc:
                    unsupported = exc.code == -32601 or (
                        exc.code == -32600 and "unknown variant" in str(exc) and "thread/delete" in str(exc))
                    if unsupported:
                        if not pending:
                            with session.changed:
                                session.replace_record(deletionPending=False)
                        raise VoiceError("The installed Codex App Server does not support deleting conversations.") from exc
                    missing = exc.code == -32600 and str(exc) == f"no rollout found for thread id {thread}"
                    if not missing or (not pending and session.record["has_history"]):
                        raise
            with session.changed:
                session.replace_record(deleted=True, deletionPending=False, thread=None,
                                       has_history=False, receipts=[], notice="")
                session.turns.clear()
