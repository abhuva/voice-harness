"""Publish readable Markdown for each task and subtask."""

import os
from tempfile import NamedTemporaryFile

from .contracts import VoiceError
from .task_store import ident


def markdown(task, tasks):
    def links(keys):
        return "\n".join(f"- [{key[:8]}]({key}.md) {tasks[key]['title']} · {tasks[key]['state']}" for key in keys)

    key = task["id"]
    parts = [f"# {task['title']}", f"Task `{key}` · {task['kind']} · {task['state']}",
             f"Project: {task['project'] or 'Unassigned'} · Priority: {task['priority']}",
             "## Description", task["description"], "## Acceptance criteria", task["acceptance"]]
    if task["reason"]:
        parts += ["## Current status", task["reason"]]
    if task["parent"]:
        parts += ["## Parent", links([task["parent"]])]
    for name, keys in (("Subtasks", [key for key, item in tasks.items() if item["parent"] == task["id"]]),
                       ("Dependencies", task["dependencies"]),
                       ("Blocks", [key for key, item in tasks.items() if task["id"] in item["dependencies"]])):
        if keys:
            parts += [f"## {name}", links(keys)]
    if task["source"]:
        parts += ["## Original inbox note", task["source"]]
    if task["updates"]:
        parts += ["## Progress", *(f"### {note['at']} · {note['author']}\n\n{note['text']}"
                                    for note in task["updates"])]
    if task["results"]:
        parts += ["## Results", *(f"Git revision `{result['revision']}` · Job `{result['job']}`\n\n{result['summary']}"
                                  for result in task["results"])]
    return "\n\n".join(part for part in parts if part) + "\n"


def publish_documents(store, key=None):
    """Serialize projections alongside changes so an older job cannot replace newer notes."""
    with store.connect(write=True) as db:
        tasks = store.tasks(db)
        if key is not None and ident(key) not in tasks:
            raise VoiceError("This task no longer exists.")
        store.documents.mkdir(exist_ok=True)
        if store.documents.resolve() != store.documents:
            raise VoiceError("The task document directory must be local to the task store.")
        for task in ([tasks[key]] if key is not None else tasks.values()):
            target = store.documents / f"{task['id']}.md"
            content = markdown(task, tasks).encode("utf-8")
            if not target.is_symlink() and target.is_file() and target.read_bytes() == content:
                continue
            temporary = None
            try:
                with NamedTemporaryFile(dir=store.documents, prefix=".task-", suffix=".tmp", delete=False) as file:
                    temporary = file.name
                    file.write(content)
                os.replace(temporary, target)
            finally:
                if temporary is not None and os.path.exists(temporary):
                    os.unlink(temporary)
    return store.documents / f"{key}.md" if key is not None else None
