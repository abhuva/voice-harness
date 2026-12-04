"""Provision and verify the Git checkout owned by an isolated Codex task."""

import os
from pathlib import Path
import re
import stat
import subprocess
from time import monotonic

from .codex_rpc import NO_WINDOW
from .contracts import VoiceError


WORKTREE_SECONDS = 40
INSPECT_SECONDS = 10
COMMIT = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?")


def git(root, *arguments, timeout=4):
    environment = {key: value for key, value in os.environ.items() if not key.upper().startswith("GIT_")}
    environment["GIT_TERMINAL_PROMPT"] = "0"
    try:
        return subprocess.run(
            ["git", "-c", f"core.hooksPath={os.devnull}", "-c", "core.fsmonitor=false",
             "-C", str(root), *arguments],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            encoding="utf-8", errors="replace", timeout=timeout, creationflags=NO_WINDOW, env=environment,
        )
    except FileNotFoundError:
        raise VoiceError("Install Git on the selected machine to manage isolated worktrees.") from None
    except subprocess.TimeoutExpired:
        raise VoiceError("Git timed out while checking or changing the isolated worktree.") from None
    except OSError:
        raise VoiceError("Could not run Git on the selected machine.") from None


def git_paths(root):
    result = git(root, "rev-parse", "--path-format=absolute", "--show-toplevel", "--git-common-dir")
    paths = result.stdout.splitlines()
    if result.returncode or len(paths) != 2:
        raise VoiceError("Choose the top-level folder of a Git repository.")
    return tuple(Path(path).resolve() for path in paths)


def plan(source):
    checkout, common = git_paths(source)
    if checkout != Path(source) or not common.is_dir():
        raise VoiceError("Choose the top-level folder of a Git repository.")
    revision = git(source, "rev-parse", "--verify", "HEAD^{commit}")
    base = revision.stdout.strip()
    if revision.returncode or not COMMIT.fullmatch(base):
        raise VoiceError("The Git repository needs a commit before starting an isolated task.")
    return {"source": source, "base": base, "common": str(common)}


def git_directory(root, common, branch):
    try:
        path = Path(root)
        pointer = path / ".git"
        if pointer.is_symlink() or path.resolve(strict=True) != path:
            raise ValueError
        prefix, separator, target = pointer.read_text(encoding="utf-8").strip().partition(": ")
        if prefix != "gitdir" or not separator or not target:
            raise ValueError
        git_dir = (path / target).resolve(strict=True)
        if git_dir.parent != Path(common) / "worktrees":
            raise ValueError
        backlink = (git_dir / "gitdir").read_text(encoding="utf-8").strip()
        if (git_dir / backlink).resolve(strict=True) != pointer:
            raise ValueError
        head = (git_dir / "HEAD").read_text(encoding="utf-8").strip()
    except (OSError, ValueError, RuntimeError):
        raise VoiceError("The isolated Git worktree is unavailable at its saved path.") from None
    if head != f"ref: refs/heads/{branch}":
        raise VoiceError("Switch the isolated worktree back to its task branch before resuming.")
    return str(git_dir)


def prepare(root, branch, planned):
    path = Path(root)
    source, base, common = (planned[key] for key in ("source", "base", "common"))
    if git_paths(source) != (Path(source), Path(common)):
        raise VoiceError("The source Git repository for this task has changed.")
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.parent.resolve(strict=True) != path.parent:
        raise VoiceError("The managed worktree directory is unavailable.")
    resuming = path.exists() or path.is_symlink()
    if not resuming:
        ref = git(source, "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}")
        if ref.returncode == 0 and ref.stdout.strip() != base:
            raise VoiceError("The isolated task branch already points to a different commit.")
        arguments = [str(path), branch] if ref.returncode == 0 else ["-b", branch, str(path), base]
        result = git(source, "worktree", "add", *arguments, timeout=WORKTREE_SECONDS)
        if result.returncode:
            raise VoiceError("Git could not create this worktree. Check the saved task and retry setup.")
    git_dir = git_directory(root, common, branch)
    revision = git(root, "rev-parse", "--verify", "HEAD")
    if revision.returncode or revision.stdout.strip() != base:
        raise VoiceError("The saved worktree points to a different commit. Review it before starting a new task.")
    if resuming:
        status = git(root, "status", "--porcelain", "--untracked-files=no")
        if status.returncode or status.stdout:
            raise VoiceError("The saved worktree has changes. Review it before starting a new task.")
    return git_dir


def reparse(info):
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def estimate(root, deadline):
    size = 0
    pending = [root]
    while pending:
        if monotonic() >= deadline:
            return None, False
        with os.scandir(pending.pop()) as entries:
            for entry in entries:
                if monotonic() >= deadline:
                    return None, False
                info = entry.stat(follow_symlinks=False)
                if reparse(info):
                    return None, False
                if stat.S_ISDIR(info.st_mode):
                    pending.append(entry.path)
                else:
                    size += info.st_size
    return size, True


def verify_registration(root, worktree):
    source, common, branch = (worktree[key] for key in ("source", "common", "branch"))
    if (git_paths(source) != (Path(source), Path(common))
            or git_directory(root, common, branch) != worktree["gitDir"]):
        raise VoiceError("The repository or checkout no longer matches the saved task.")


def inspect(root, worktree):
    """Verify ownership and report whether removing this checkout would discard work."""
    deadline = monotonic() + INSPECT_SECONDS
    path = Path(root)
    if worktree.get("removed"):
        return {"state": "removed", "reason": "Worktree removed"}
    try:
        info = path.lstat()
    except FileNotFoundError:
        git_dir = worktree.get("gitDir")
        if worktree.get("removalPending") and git_dir and not os.path.lexists(git_dir):
            return {"state": "ready", "finalizing": True,
                    "reason": "Removal completed on disk. Confirm to update the session."}
        return {"state": "missing", "reason": "Checkout folder is missing. Review its Git registration."}
    if reparse(info) or not stat.S_ISDIR(info.st_mode) or path.resolve(strict=True) != path:
        return {"state": "review", "reason": "The checkout path cannot be verified."}
    if not worktree.get("gitDir"):
        return {"state": "pending", "reason": "Worktree setup is incomplete."}
    verify_registration(root, worktree)
    if os.path.lexists(Path(worktree["gitDir"]) / "locked"):
        return {"state": "review", "reason": "Git has locked this worktree."}
    size, inspected = estimate(root, deadline)
    result = {"bytes": size}
    if not inspected:
        return {**result, "state": "review",
                "reason": "The checkout contains links or could not be fully scanned in time."}
    index = git(root, "ls-files", "-v", "-z")
    if index.returncode:
        return {**result, "state": "review", "reason": "Git could not inspect the worktree index."}
    if any(entry.startswith("S ") or entry[:1].islower() for entry in index.stdout.split("\0")):
        return {**result, "state": "review", "reason": "Git is configured to skip checking some tracked files."}
    status = git(root, "--no-optional-locks", "-c", "status.renames=false", "status", "--porcelain=v1", "-z",
                 "--untracked-files=normal", "--ignored=matching", "--ignore-submodules=none")
    if status.returncode:
        return {**result, "state": "review", "reason": "Git could not check for local changes."}
    if status.stdout:
        kinds = set()
        for item in status.stdout.split("\0"):
            if item.startswith("??"):
                kinds.add("untracked files")
            elif item.startswith("!!"):
                kinds.add("ignored files")
            elif len(item) >= 2:
                if item[0] != " ":
                    kinds.add("staged changes")
                if item[1] != " ":
                    kinds.add("unstaged changes")
        return {**result, "state": "dirty", "reason": "Contains " + ", ".join(sorted(kinds)) + "."}
    tip = git(root, "rev-parse", "--verify", "HEAD")
    if tip.returncode or not COMMIT.fullmatch(tip.stdout.strip()):
        return {**result, "state": "review", "reason": "Git could not verify the task commit."}
    if tip.stdout.strip() == worktree["base"]:
        return {**result, "state": "ready", "reason": "Clean checkout at the original commit."}
    integrated = git(worktree["source"], "merge-base", "--is-ancestor", tip.stdout.strip(), "HEAD")
    if integrated.returncode == 0:
        return {**result, "state": "ready", "reason": "Clean checkout. Its tip is in the source checkout’s HEAD."}
    if integrated.returncode == 1:
        return {**result, "state": "commits", "reason": "The task tip is outside the source checkout’s HEAD."}
    return {**result, "state": "review", "reason": "Git could not compare the task and source commits."}


def remove(root, worktree, *, finalizing=False):
    path = Path(root)
    try:
        info = path.lstat()
    except FileNotFoundError:
        if not os.path.lexists(worktree["gitDir"]):
            return
        raise VoiceError("The checkout is missing, but its Git registration remains.")
    if finalizing:
        raise VoiceError("A checkout reappeared at the saved path. Refresh the inventory to review it.")
    if reparse(info) or not stat.S_ISDIR(info.st_mode):
        raise VoiceError("The checkout path cannot be verified.")
    verify_registration(root, worktree)
    result = git(worktree["source"], "worktree", "remove", "--", root, timeout=WORKTREE_SECONDS)
    if result.returncode or os.path.lexists(root) or os.path.lexists(worktree["gitDir"]):
        raise VoiceError("Git could not complete worktree removal. Refresh the inventory to review its state.")
