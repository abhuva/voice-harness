"""Synthetic App Server with per-thread history and an approval-gated turn."""

import json
from pathlib import Path
import sys
from uuid import uuid4


def emit(**message):
    print(json.dumps(message), flush=True)


def notify(method, **params):
    emit(method=method, params={"threadId": thread, **params})


def complete(status):
    turn.update(status=status)
    if status == "completed":
        notify("item/agentMessage/delta", turnId=turn["id"], itemId="reply", delta="Fixture **reply**")
        turn["items"].append({"type": "agentMessage", "id": "reply", "text": "Fixture **reply**"})
    archive = Path(f"{thread}.json")
    history = json.loads(archive.read_text()) if archive.exists() else []
    archive.write_text(json.dumps([turn, *history]))
    notify("turn/completed", turn=turn)


thread, turn = None, None
for line in sys.stdin:
    request = json.loads(line)
    ident = request.get("id")
    if ident is None:
        continue
    method = request.get("method")
    params = request.get("params", {})
    result = {}
    if method == "model/list":
        result = {"data": [{"model": "fixture", "displayName": "Fixture", "isDefault": True,
                            "supportedReasoningEfforts": [{"reasoningEffort": "low"}],
                            "defaultReasoningEffort": "low"}]}
    elif method == "account/read":
        result = {"account": {"type": "fixture"}, "requiresOpenaiAuth": True}
    elif method == "thread/start":
        assert params["sandbox"] in ("workspace-write", "danger-full-access")
        assert params["approvalPolicy"] == ("on-request" if params["sandbox"] == "workspace-write" else "never")
        thread = uuid4().hex
        result = {"thread": {"id": thread}}
    elif method == "thread/resume":
        thread = params["threadId"]
        if not Path(f"{thread}.json").exists():
            emit(id=ident, error={"code": -32600, "message": f"no rollout found for thread id {thread}"})
            continue
        result = {"thread": {"id": thread}}
    elif method == "thread/turns/list":
        archive = Path(f"{thread}.json")
        result = {"data": json.loads(archive.read_text()) if archive.exists() else []}
    elif method == "turn/start":
        assert thread == params["threadId"] and params["summary"] == "concise"
        turn = {"id": uuid4().hex, "status": "inProgress",
                "items": [{"type": "userMessage", "id": "user", "content": params["input"]}]}
        notify("turn/started", turn=turn)
        reasoning = {"type": "reasoning", "id": "summary", "summary": ["Checking fixture"],
                     "content": ["Must never be exposed"]}
        notify("item/reasoning/summaryTextDelta", turnId=turn["id"], itemId="summary",
               summaryIndex=0, delta="Checking fixture")
        notify("item/completed", turnId=turn["id"], item=reasoning)
        item = {"type": "commandExecution", "id": "tool", "command": "fixture command", "status": "inProgress"}
        notify("item/started", turnId=turn["id"], item=item)
        notify("item/commandExecution/outputDelta", turnId=turn["id"], itemId="tool", delta="live fixture output")
        turn["items"].extend([reasoning, item])
        emit(id="approval", method="item/commandExecution/requestApproval",
             params={"threadId": thread, "turnId": turn["id"], "itemId": "tool", "command": "fixture command",
                     "availableDecisions": ["accept", "decline"]})
        result = {"turn": turn}
    elif method == "turn/interrupt":
        assert params == {"threadId": thread, "turnId": turn["id"]}
        complete("interrupted")
    elif ident == "approval":
        decision = request["result"]["decision"]
        notify("serverRequest/resolved", requestId=ident)
        item = turn["items"][-1]
        item.update(status="completed" if decision == "accept" else "declined",
                    aggregatedOutput="live fixture output", exitCode=0)
        notify("item/completed", turnId=turn["id"], item=item)
        complete("completed")
        continue
    emit(id=ident, result=result)
