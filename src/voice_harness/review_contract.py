"""Versioned, bounded snapshots for the read-only review capability."""

import json
import re


CAPABILITY = "review.code"
MEDIA_TYPE = "application/vnd.voice-harness.review+json"
ROUTE = "/review"
MAX_REQUEST = 384 * 1024
MAX_REPORT = 48 * 1024
JOB_SECONDS = 240
PORT = 18773
PI_VERSION = "1.7.0"
RUNTIME_VERSION = "prism-b12178-03ec600"
MODEL_FILE = "Ternary-Bonsai-2.5-27B-PTQ1_0-mtp.gguf"
MODEL_ID = "bonsai-review"
CONTEXT = 32768
JOB_ID = re.compile(r"[0-9a-f]{32}")
KEY = re.compile(r"[0-9a-f]{64}")


def encode(value):
    return json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode()


def valid_path(path):
    return (isinstance(path, str) and 0 < len(path) <= 240 and "\\" not in path
            and all(part not in {"", ".", ".."} for part in path.split("/"))
            and all(character.isprintable() for character in path))


def snapshot(value):
    if not isinstance(value, dict) or set(value) != {"revision", "task", "files"}:
        raise ValueError("Expected a revision, task, and file map.")
    revision, task, files = value["revision"], value["task"], value["files"]
    if not isinstance(revision, str) or not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", revision):
        raise ValueError("A full Git commit ID is required.")
    if not isinstance(task, str) or not task.strip() or len(task) > 4000:
        raise ValueError("A review task between 1 and 4000 characters is required.")
    if not isinstance(files, dict) or not 1 <= len(files) <= 32:
        raise ValueError("Choose between 1 and 32 files.")
    for path, content in files.items():
        if (not valid_path(path) or not isinstance(content, str) or "\x00" in content
                or len(content) > 96 * 1024):
            raise ValueError("Each input must be a bounded UTF-8 text file.")
    if len(encode(value)) > MAX_REQUEST - 1024:
        raise ValueError("The review snapshot exceeds its size limit.")
    return value


def lineage(scope):
    if not isinstance(scope, dict) or set(scope) != {"job_id", "workflow_id", "turn_id"}:
        raise ValueError("Invalid job lineage.")
    if not isinstance(scope["job_id"], str) or not JOB_ID.fullmatch(scope["job_id"]):
        raise ValueError("Invalid job ID.")
    if not isinstance(scope["workflow_id"], str) or not 0 < len(scope["workflow_id"]) <= 128:
        raise ValueError("Invalid workflow ID.")
    turn = scope["turn_id"]
    if turn is not None and (not isinstance(turn, str) or not 0 < len(turn) <= 128):
        raise ValueError("Invalid turn ID.")
    return scope


def submission(value):
    if not isinstance(value, dict) or set(value) != {"scope", "input"}:
        raise ValueError("Invalid review submission.")
    lineage(value["scope"])
    snapshot(value["input"])
    return value
