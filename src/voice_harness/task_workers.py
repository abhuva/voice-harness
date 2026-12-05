"""Task capability adapters. A worker receives the pinned brief from its job grant."""

from http.client import HTTPConnection, HTTPException
import json
from pathlib import Path
from time import monotonic, sleep

from . import codex_worktrees
from .codex_bridge import CodexBridge
from .codex_service import FRAME_LIMIT, PORT
from .codex_sessions import BACKGROUND_TASKS_PROTOCOL, CATALOG_RPC_SECONDS
from .completion import CompletionRequest, GenerationSettings
from .completion_work import run_remote_completion
from .contracts import VoiceError
from .harness import WorkerSpec
from .model_discovery import MIB
from .node_protocol import Offer
from .placement import AUTO
from .review import RemoteReview, submit_review
from .review_cli import committed_snapshot
from .review_contract import KEY
from .work_types import DataGrant, ResourceProfile, WorkRequest


PLAN = "tasks.plan"
PATCH = "tasks.patch"
DISPATCH = ResourceProfile(resident_bytes=0, extra_bytes=0, cpu_threads=1, basis="Local service dispatch")
CODEX_TERMINAL = {"completed", "failed", "interrupted", "persistence_failed"}
CODEX_STOP_SECONDS = 8
CODEX_RESULT_SAVE_SECONDS = 8


def load_office(config, progress):
    path = Path(config)
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        key_file = data["key_file"]
        if Path(key_file).name != key_file:
            raise ValueError
        key = (path.parent / key_file).read_text(encoding="ascii").strip()
        if not KEY.fullmatch(key):
            raise ValueError
        return RemoteReview(data["origin"], data["node"], key, progress=progress)
    except (OSError, ValueError, TypeError, KeyError, VoiceError):
        raise VoiceError("Check the selected Office review configuration and enrollment.") from None


class CodexStopUnconfirmed(VoiceError):
    pass


class CodexTransportError(VoiceError):
    pass


class TaskWorkers:
    def __init__(self, harness, completion, codex, placement):
        self.harness, self.completion, self.codex, self.placement = harness, completion, codex, placement

    def prepare(self, task, rules, progress, evidence, stop):
        attempt = task["attempt"]
        if attempt["kind"] == "plan":
            return self.plan(task, rules["model"], rules["planningPrompt"], progress, stop)
        brief = (f"# {task['title']}\n\n{task['description']}\n\n"
                 f"## Acceptance criteria\n\n{task['acceptance']}\n\n"
                 f"## Accepted prerequisite results\n\n{evidence or 'None'}")
        if attempt["kind"] == "report":
            if len(brief) > 4000:
                raise VoiceError("Shorten the report brief and prerequisite evidence to 4,000 characters.")
            progress("Reading the approved files at a committed Git revision.")
            remote = load_office(rules["officeConfig"], progress)
            repository = Path(rules["repository"]).resolve()
            revision = codex_worktrees.plan(str(repository))["base"]
            try:
                request = committed_snapshot(repository, revision, brief, rules["reportPaths"])
            except UnicodeError:
                raise VoiceError("Choose UTF-8 files for Office review.") from None
            except ValueError as exc:
                raise VoiceError(str(exc)) from None
            work = submit_review(self.harness, request, workflow_id=task["id"], job_id=attempt["id"], targeted=True)
            return work, remote.worker(), False
        payload = {"brief": brief, "repository": str(Path(rules["repository"]).resolve()), "title": task["title"],
                   "previousSessions": task.get("sessions", [])[:-1]}

        def run(work, artifacts, stop):
            grant = work.request.grants[0]
            if not grant.allow_cloud:
                raise VoiceError("The task brief has no Codex grant.")
            data = json.loads(artifacts.read(grant.ref))
            try:
                result = self.codex.run(work.scope.job_id, data, stop, progress)
            except CodexStopUnconfirmed as exc:
                progress(str(exc), stop_unconfirmed=True)
                raise
            except VoiceError as exc:
                progress(str(exc))
                raise
            if result:
                return artifacts.save_result(json.dumps(result, ensure_ascii=True).encode(), media_type="application/json")
            return None

        return self.submit(task, PATCH, payload, run, DISPATCH, allow_cloud=True)

    def submit(self, task, capability, data, run, profile, *, allow_cloud=False):
        ref = self.harness.catalog.save(json.dumps(data, ensure_ascii=True).encode(), media_type="application/json",
                                        source=task["id"], revision=str(task["attempt"]["revision"]))
        request = WorkRequest(capability, (DataGrant(ref, allow_cloud=allow_cloud),),
                              yield_to_interactive=capability == PLAN, targeted=True,
                              retain_result_on_cancel=capability == PATCH)
        work = self.harness.submit_work(request, workflow_id=task["id"], job_id=task["attempt"]["id"])
        return work, WorkerSpec(capability, {capability: run}, lambda _work: profile), bool(profile.accelerator_bytes)

    def plan(self, task, model, prompt, progress, stop):
        if not model:
            raise VoiceError("Choose a planning model in Task Settings.")
        if isinstance(model, str):
            # Existing local settings retain their original scope until the operator selects an offer.
            matches = [(offer, target) for offer, target in self.completion.inventory().targets.items()
                       if model in (offer.model, f"{offer.backend}/{offer.model}")]
            if len(matches) != 1:
                raise VoiceError("Choose an advertised planning model in Task Settings.")
            offer, target = matches[0]
            node = None
        else:
            offer = Offer(**model)
            progress(f"Finding an approved worker for {offer.model} ({offer.backend}).")
            node = self.placement.choose(AUTO, offer, stop)
            if node is None or stop.is_set():
                return None
            target = self.completion.inventory().targets.get(offer) if node.client is None else None
            if node.client is None and target is None:
                raise VoiceError("The selected planning model is no longer available on this machine.")
        destination = node.name if node and node.client else "This machine"
        generation = GenerationSettings(max_tokens=1800, thinking="off")
        profile = DISPATCH if target is None else ResourceProfile(
            resident_bytes=0, extra_bytes=target.ram_mib * MIB, cpu_threads=1,
            accelerator_bytes=target.vram_mib * MIB, basis="Local planning model estimate")

        def report(kind, message):
            if kind == "stage":
                progress(f"{offer.model} on {destination} · {message}")

        def run(work, artifacts, stop):
            data = json.loads(artifacts.read(work.request.grants[0].ref))
            request = CompletionRequest(data["note"], data["prompt"], generation)
            report("stage", "Planning the inbox note.")
            try:
                if target is not None:
                    result = self.completion.generate(offer, request, stop, report, target=target)
                else:
                    result = run_remote_completion(node, offer, request, work.scope, stop, report)
            except VoiceError as exc:
                progress(str(exc))
                raise
            if result is None:
                return None
            return artifacts.save_result(result.text.encode(), media_type="text/plain")

        data = {"note": task["source"], "prompt": prompt.body}
        return self.submit(task, PLAN, data, run, profile)


class CodexTaskWorker:
    def __init__(self, root):
        self.bridge = CodexBridge(root / "var")

    def request(self, method, path, body=None, timeout=5):
        http = HTTPConnection("127.0.0.1", PORT, timeout=timeout)
        try:
            encoded = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
            key = self.bridge.authenticate_local(http)
            http.request(method, path, encoded,
                         {"Authorization": f"Bearer {key}", "Content-Type": "application/json"})
            with http.getresponse() as response:
                payload = json.loads(response.read(FRAME_LIMIT + 1))
                if response.status >= 400:
                    raise VoiceError(payload.get("error") or "The local Codex service declined this task.")
                return payload
        except (OSError, HTTPException, ValueError):
            raise CodexTransportError("The local Codex service did not confirm the task request. Check the saved session.") from None
        finally:
            http.close()

    def confirm_stop(self, path, key, progress):
        progress("Waiting for Codex to confirm the stop.")
        deadline = monotonic() + CODEX_STOP_SECONDS
        unsaved = None
        while (remaining := deadline - monotonic()) > 0:
            if unsaved is None:
                try:
                    self.request("PUT", path + "/stop", {"id": key}, timeout=min(2, remaining))
                except VoiceError:
                    # The exact request remains safe to retry even if the acknowledgement was lost.
                    pass
            if (remaining := deadline - monotonic()) <= 0:
                break
            try:
                result = self.task_result(path, timeout=min(2, remaining))
                if result["status"] == "persistence_failed":
                    unsaved = result
                elif result["status"] in CODEX_TERMINAL:
                    return result
            except VoiceError:
                pass
            sleep(max(0, min(.25, deadline - monotonic())))
        if unsaved is not None:
            return unsaved
        raise CodexStopUnconfirmed("Codex did not confirm the stop. Open the saved session and check the turn before retrying.")

    def task_result(self, path, *, timeout):
        result = self.request("GET", path + "/task-result", timeout=timeout)
        status = result.get("status") if isinstance(result, dict) else None
        if not isinstance(status, str) or status not in CODEX_TERMINAL | {"ready", "running"}:
            raise VoiceError("The local Codex service returned an invalid task status.")
        return result

    def wait_for_result(self, path, stop, progress):
        deadline = monotonic() + 900
        save_deadline = None
        while not stop.is_set() and (remaining := deadline - monotonic()) > 0:
            try:
                result = self.task_result(path, timeout=min(5, remaining))
            except CodexTransportError:
                progress("Reconnecting to Codex for the task result.")
            else:
                if result["status"] == "persistence_failed":
                    if save_deadline is None:
                        save_deadline = monotonic() + CODEX_RESULT_SAVE_SECONDS
                        progress("Waiting for Codex to save the task result.")
                    if monotonic() >= save_deadline:
                        return result
                elif result["status"] in CODEX_TERMINAL:
                    return result
            stop.wait(1)
        if stop.is_set():
            return None
        raise VoiceError("Codex reached the task deadline. Inspect the saved session before retrying.")

    def run(self, key, data, stop, progress):
        if stop.is_set():
            return {}
        progress("Starting the local Codex service.")
        self.bridge.startup.ensure()
        if data["previousSessions"]:
            previous = set(data["previousSessions"])
            for session in self.request("GET", "/v1/sessions")["sessions"]:
                if session["id"] in previous and session["active"]:
                    raise VoiceError(f"Earlier Codex session {session['id']} is still active. Open it and stop it before retrying.")
        catalog = self.request("GET", "/v1/catalog", timeout=CATALOG_RPC_SECONDS + 4)
        if (catalog.get("backgroundTasks") is not True
                or catalog.get("backgroundTasksProtocol") != BACKGROUND_TASKS_PROTOCOL):
            raise VoiceError("Restart the local Codex service on this checkout to enable restricted background tasks.")
        if catalog.get("signedIn") is False:
            raise VoiceError("Sign in to the local Codex CLI before running this task.")
        models = catalog.get("models", [])
        chosen = next((model for model in models if model.get("default")), models[0] if models else None)
        if not chosen or not chosen.get("efforts"):
            raise VoiceError("The local Codex service has no model available for background work.")
        effort = "medium" if "medium" in chosen["efforts"] else chosen["efforts"][0]
        progress("Preparing an isolated Git worktree.")
        info = self.request("PUT", "/v1/sessions", {"id": key, "root": data["repository"],
                            "name": data["title"][:80], "model": chosen["id"], "effort": effort,
                            "access": "restricted", "worktree": True, "backgroundTask": True}, timeout=55)["session"]
        if (info.get("id") != key or info.get("backgroundTask") is not True or info.get("access") != "restricted"
                or not info.get("worktree") or info["worktree"].get("pending")):
            raise VoiceError("Codex did not confirm the restricted task worktree. Check the local service before retrying.")
        base = f"/v1/sessions/{key}"
        if stop.is_set():
            return {}
        prompt = ("Work only within the assigned worktree. Leave the proposed patch for review. "
                  "Use local checks relevant to the task. Avoid commits, pushes, external writes, credential access, "
                  "and changes beyond the brief. If work requires additional input or authority, report the blocker. "
                  "End with a concise progress note describing what changed, why, checks and outcomes, and any blocker.\n\n"
                  + data["brief"])
        if len(prompt) > 6000:
            raise VoiceError("Shorten the task and accepted prerequisite evidence for Codex.")
        progress("Codex is working in the isolated checkout.")
        # A failed or ambiguous send is reconciled by session ID. It is never replayed here.
        try:
            self.request("PUT", base + "/send", {"id": key, "text": prompt})
            result = self.wait_for_result(base, stop, progress)
        except VoiceError:
            result = self.confirm_stop(base, key, progress)
            if result["status"] != "completed":
                raise
        if result is None:
            result = self.confirm_stop(base, key, progress)
        if result["status"] != "completed":
            if stop.is_set():
                return {}
            raise VoiceError(result.get("notice") or
                             "Codex stopped before producing a result. Open the saved session and inspect the worktree.")
        revision = info["worktree"]["base"]
        changes, has_changes = self.worktree_changes(base, info["root"], revision)
        summary = (f"{result.get('summary') or 'Codex returned without a progress note.'}\n\n"
                   f"Worktree: `{info['root']}`\n\nBranch: `{info['branch']}` · Base: `{revision}`\n\n"
                   f"### Git changes\n\n```text\n{changes}\n```")
        return {"summary": summary, "revision": revision, "session": key, "worktree": info["root"],
                "branch": info["branch"], "hasChanges": has_changes}

    def worktree_changes(self, path, root, revision):
        unavailable = "The worktree is unavailable for inspection. The saved Codex result is above."
        try:
            if self.request("GET", path + "/location").get("root") != root:
                return unavailable, None
            status = codex_worktrees.git(root, "status", "--short")
            diff = codex_worktrees.git(root, "diff", "--stat", revision)
            if status.returncode or diff.returncode:
                return unavailable, None
        except VoiceError:
            return unavailable, None
        changes = "\n".join(filter(None, (diff.stdout.strip(), status.stdout.strip())))[:5000]
        return changes or "No changes reported.", bool(changes)
