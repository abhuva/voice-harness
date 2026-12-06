"""Browse the skills discovered by Codex on its execution host."""

from hashlib import sha256
from pathlib import Path
import re
from threading import Lock
from time import monotonic

from .codex_rpc import CodexRpc, reject_unsolicited
from .contracts import VoiceError
from .local_files import DocumentVersion, local_file, path_parts


SKILLS_SECONDS = 12


class CodexSkills:
    def __init__(self, sessions):
        self.sessions = sessions
        self.lock = Lock()

    def targets(self, scope):
        if scope == "local":
            projects = [{"id": "default", "label": "Monitor project"}]
        else:
            projects = [{"id": f"project:{name}", "label": name} for name in sorted(self.sessions.roots)]
        sessions = [{"id": f"session:{item['id']}", "label": item["name"] or item["root"],
                     "worktree": "worktree" in item}
                    for item in self.sessions.list(scope)
                    if not item["readOnly"] and not item.get("worktree", {}).get("pending")]
        return {"projects": projects, "sessions": sessions, "projectSkillsOnly": scope == "remote"}

    def checkout(self, scope, target):
        if not isinstance(target, str):
            raise ValueError
        if scope == "local" and target == "default":
            return self.sessions.root_for(scope, str(self.sessions.root))
        kind, _, key = target.partition(":")
        if scope == "remote" and kind == "project":
            return self.sessions.root_for(scope, key)
        if kind == "session" and re.fullmatch(r"[0-9a-f]{32}", key):
            return self.sessions.get(scope, key).record["root"]
        raise VoiceError("Choose a Codex project or session.")

    def read(self, scope, data):
        ident = data.get("skill")
        if ident is not None and (not isinstance(ident, str) or not re.fullmatch(r"[0-9a-f]{64}", ident)):
            raise ValueError
        root = Path(self.checkout(scope, data.get("target")))
        entry = self.discover(root)
        skills = {}
        for item in entry["skills"]:
            if not isinstance(item, dict) or not all(isinstance(item.get(key), str)
                                                    for key in ("name", "description", "scope", "path")):
                continue
            if scope == "remote" and (item["scope"] != "repo" or not self.project_skill(root, item["path"])):
                continue
            key = sha256(f"{item['scope']}\0{item['path']}".encode("utf-8")).hexdigest()
            skills[key] = item
        if ident is not None:
            if ident not in skills:
                raise VoiceError("This skill is no longer available for the selected checkout. Refresh the list.")
            return self.detail(scope, root, skills[ident])
        diagnostics = [{"path": item["path"], "message": item["message"]} for item in entry["errors"]
                       if isinstance(item, dict) and isinstance(item.get("path"), str)
                       and isinstance(item.get("message"), str)
                       and (scope == "local" or self.project_skill(root, item["path"]))]
        return {"root": str(root), "skills": [{"id": key, **self.summary(item)} for key, item in skills.items()],
                "errors": diagnostics}

    def discover(self, root):
        deadline = monotonic() + SKILLS_SECONDS
        if not self.lock.acquire(timeout=SKILLS_SECONDS):
            raise VoiceError("Skills discovery is busy. Refresh to try again.")
        try:
            if monotonic() >= deadline:
                raise VoiceError("Skills discovery is busy. Refresh to try again.")
            rpc = CodexRpc(self.sessions.command, root, reject_unsolicited, lambda _: None)
            try:
                rpc.initialize(deadline=deadline)
                result = rpc.call("skills/list", {"cwds": [str(root)], "forceReload": True}, deadline=deadline)
            finally:
                rpc.close()
        finally:
            self.lock.release()
        entries = result.get("data") if isinstance(result, dict) else None
        if not isinstance(entries, list) or len(entries) != 1 or not isinstance(entries[0], dict):
            raise VoiceError("Codex returned an invalid skills catalog.")
        entry = entries[0]
        if not isinstance(entry.get("skills"), list) or not isinstance(entry.get("errors"), list):
            raise VoiceError("Codex returned an invalid skills catalog.")
        return entry

    @staticmethod
    def summary(item):
        summary = {key: item[key] for key in ("name", "description", "scope", "path")}
        summary["enabled"] = item.get("enabled") is True
        if isinstance(item.get("pluginId"), str):
            summary["pluginId"] = item["pluginId"]
        return summary

    @staticmethod
    def project_skill(root, raw):
        path = Path(raw)
        if path.name != "SKILL.md" or not path.is_relative_to(root):
            return None
        try:
            return local_file(root, path_parts(list(path.relative_to(root).parts)))
        except VoiceError:
            return None

    def detail(self, scope, root, item):
        skill = self.summary(item) | {key: item.get(key) for key in ("interface", "dependencies", "shortDescription")}
        path = self.project_skill(root, item["path"]) if scope == "remote" else Path(item["path"])
        try:
            if path is None or not path.is_absolute() or path.name != "SKILL.md" or not path.is_file():
                raise VoiceError("The skill has no readable local SKILL.md.")
            skill["text"] = DocumentVersion.read(path).text
        except (VoiceError, OSError, ValueError):
            skill["notice"] = "Could not read SKILL.md as a UTF-8 file up to 1 MiB."
        return {"skill": skill}
