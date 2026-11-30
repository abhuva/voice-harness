"""Review explicitly selected committed text files through Voice Harness."""

import argparse
import json
from pathlib import Path
import subprocess
import sys
from uuid import uuid4

from .contracts import VoiceError
from .harness import Harness
from .review import RemoteReview, submit_review
from .review_contract import snapshot, valid_path
from .state import State


def committed_snapshot(repo, revision, task, paths):
    def git(*args):
        return subprocess.check_output(["git", "-C", str(repo), *args], stderr=subprocess.DEVNULL,
                                       timeout=10, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))

    if not 1 <= len(paths) <= 32 or any(not valid_path(path) for path in paths):
        raise ValueError("Choose 1 to 32 exact Git paths using forward slashes.")
    commit = git("rev-parse", "--verify", "--end-of-options", revision + "^{commit}").strip().decode("ascii")
    files = {}
    for path in paths:
        records = git("--literal-pathspecs", "ls-tree", "--full-tree", "-z", commit, "--", path)
        header, _, name = records.removesuffix(b"\x00").partition(b"\t")
        fields = header.split()
        if len(fields) != 3 or fields[0] not in {b"100644", b"100755"} or name != path.encode("utf-8"):
            raise ValueError(f"Select a committed regular file: {path}")
        object_id = fields[2].decode("ascii")
        if int(git("cat-file", "-s", object_id)) > 96 * 1024:
            raise ValueError(f"File exceeds the review limit: {path}")
        files[path] = git("cat-file", "blob", object_id).decode("utf-8")
    return snapshot({"revision": commit, "task": task, "files": files})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--repo", type=Path, default=Path.cwd())
    parser.add_argument("--revision", default="HEAD")
    parser.add_argument("--task")
    parser.add_argument("--file", action="append", default=[])
    parser.add_argument("--status", action="store_true")
    args = parser.parse_args()

    def progress(message):
        print(message, file=sys.stderr, flush=True)

    reports = []
    try:
        config = json.loads(args.config.read_text(encoding="utf-8-sig"))
        key = (args.config.parent / config["key_file"]).read_text(encoding="ascii").strip()
        remote = RemoteReview(config["origin"], config["node"], key, progress=progress, completed=reports.append)
        if args.status:
            print(json.dumps(remote.status(), indent=2))
            return 0
        if not args.task or not args.file:
            parser.error("Supply --task and at least one --file.")
        progress(f"Reading {len(args.file)} selected files from Git.")
        data = committed_snapshot(args.repo, args.revision, args.task, args.file)
        harness = Harness(State(args.config.parent / "runs" / uuid4().hex))
        work = submit_review(harness, data)
        progress(f"Review queued ({work.scope.job_id}).")
        try:
            harness.run_next(remote.worker(), waiting=progress)
        except KeyboardInterrupt:
            harness.cancel_work(work)
            progress("Review interrupted.")
            return 130
        status = harness.queue.status(work.scope.job_id)
        if status == "queued":
            harness.cancel_work(work)
            status = "cancelled"
        progress(f"Review {status}. Records in {harness.state.path.parent}")
        if status == "completed" and reports:
            report = reports[0]["report"]
            print("".join(char for char in report if char in "\n\r\t" or char.isprintable()))
            return 0
        return 1
    except (OSError, ValueError, KeyError, subprocess.SubprocessError, VoiceError) as exc:
        progress(f"Review unavailable: {exc}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
