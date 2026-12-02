"""Provision and verify the Git checkout owned by an isolated Codex task."""

import os
from pathlib import Path
import re
import subprocess

from .codex_rpc import NO_WINDOW
from .contracts import VoiceError


WORKTREE_SECONDS = 40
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
        raise VoiceError("Install Git on the selected machine to create an isolated task.") from None
    except subprocess.TimeoutExpired:
        raise VoiceError("Git timed out while preparing the isolated worktree. Try again.") from None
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
