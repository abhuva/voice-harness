"""Synthetic App Server with per-thread history and an approval-gated turn."""

import json
from pathlib import Path
import sys
from uuid import uuid4


history_root = Path(sys.argv[sys.argv.index("--history") + 1]) if "--history" in sys.argv else Path.cwd()


def transcript(ident):
    return history_root / f"{ident}.json"


def emit(**message):
    print(json.dumps(message), flush=True)


def notify(method, **params):
    emit(method=method, params={"threadId": thread, **params})


def complete(status):
    turn.update(status=status)
    if status == "completed":
        prompt = next((item["text"] for item in turn["items"][0]["content"] if item["type"] == "text"), "")
        edit = next((line for line in prompt.splitlines() if line.startswith("Edit shared fixture: ")), None)
        if edit:
            Path("shared.txt").write_text(edit.split(": ", 1)[1] + "\n", encoding="utf-8")
        reply = ("Fixture **reply**. [Guide](https://example.test/guide) and <https://example.test/notes>. "
                 "`https://example.test/literal` [Unsafe](javascript:alert(1))\n\n"
                 "## Fixture heading\n\n- First\n- Second\n\n> Quoted *text*\n\n"
                 "| Note | Status |\n| --- | ---: |\n| [[Fixture Notes|Read the note]] | **Ready** |\n\n"
                 "[Details](<Fixture Notes.md#Details>) and [[#Fixture heading|Jump to heading]].\n\n"
                 "<img src=x>")
        notify("item/agentMessage/delta", turnId=turn["id"], itemId="reply", delta=reply)
        turn["items"].append({"type": "agentMessage", "id": "reply", "text": reply})
    archive = transcript(thread)
    history = json.loads(archive.read_text()) if archive.exists() else []
    archive.write_text(json.dumps([turn, *history]))
    notify("turn/completed", turn=turn)


thread, turn, sandbox, background_task, mcp_checked = None, None, None, False, False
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
                            "defaultReasoningEffort": "low"},
                           {"model": "fixture-next", "displayName": "Fixture Next", "isDefault": False,
                            "supportedReasoningEfforts": [{"reasoningEffort": "high"}],
                            "defaultReasoningEffort": "high"},
                           {"model": "fixture-flex", "displayName": "Fixture Flex", "isDefault": False,
                            "supportedReasoningEfforts": [{"reasoningEffort": "low"}, {"reasoningEffort": "high"}],
                            "defaultReasoningEffort": "low"}]}
    elif method == "account/read":
        result = {"account": {"type": "fixture"}, "requiresOpenaiAuth": True}
    elif method == "skills/list":
        assert params["forceReload"] is True and len(params["cwds"]) == 1
        root = Path(params["cwds"][0])
        assert root.resolve() == Path.cwd().resolve()
        skills = []
        for directory, scope in ((root / ".agents" / "skills", "repo"), (history_root / "skills", "user")):
            for path in sorted(directory.glob("*/SKILL.md")):
                skills.append({"name": path.parent.name, "description": "Fixture skill for browsing.",
                               "path": str(path), "scope": scope, "enabled": path.parent.name != "disabled-skill",
                               "interface": {"displayName": "Fixture skill display name"},
                               "dependencies": {"tools": [{"type": "mcp", "value": "fixture"}]}})
        result = {"data": [{"cwd": str(root), "skills": skills, "errors": []}]}
    elif method == "account/rateLimits/read":
        assert params is None
        result = {"rateLimitsByLimitId": {"codex": {
            "primary": {"usedPercent": 12, "windowDurationMins": 300, "resetsAt": 1796202000},
            "secondary": {"usedPercent": 28, "windowDurationMins": 10080, "resetsAt": 1796317200},
        }}, "rateLimits": {}}
    elif method == "config/read":
        assert Path(params["cwd"]).resolve() == Path.cwd().resolve()
        assert params["includeLayers"] is False
        result = {"config": {"mcp_servers": {"fixture-server": {"enabled": True}},
                             "plugins": {"fixture@market": {"enabled": True}}}}
    elif method == "mcpServerStatus/list":
        assert background_task and params["threadId"] == thread and params["limit"] == 16
        assert params["detail"] == "toolsAndAuthOnly"
        if params.get("cursor") is None:
            result = {"data": [{"name": "fixture-server", "runtimeStatus": "disabled", "tools": {}}],
                      "nextCursor": "next"}
        else:
            assert params["cursor"] == "next"
            result = {"data": [{"name": "unexpected", "runtimeStatus": "notStarted", "tools": {}}]
                      if Path("fixture-unexpected-mcp").exists() else [], "nextCursor": None}
            mcp_checked = True
    elif method in ("thread/start", "thread/resume"):
        assert Path(params["cwd"]).resolve() == Path.cwd().resolve()
        sandbox = params["sandbox"]
        assert sandbox in ("workspace-write", "danger-full-access")
        background_task = bool(params.get("config"))
        assert params["approvalPolicy"] == ("on-request" if sandbox == "workspace-write" and not background_task else "never")
        if background_task:
            assert params["config"]["sandbox_workspace_write.network_access"] is False
            assert params["config"]["mcp_servers"]["fixture-server"]["enabled"] is False
            assert params["config"]["plugins"]["fixture@market"]["enabled"] is False
            assert params["config"]["features.apps"] is False
            assert params["config"]["features.plugins"] is False
            mcp_checked = False
        if method == "thread/resume":
            thread = params["threadId"]
            if not transcript(thread).exists():
                emit(id=ident, error={"code": -32600, "message": f"no rollout found for thread id {thread}"})
                continue
        else:
            thread = uuid4().hex
        result = {"thread": {"id": thread}}
    elif method == "thread/turns/list":
        assert not background_task or mcp_checked
        archive = transcript(params["threadId"])
        result = {"data": json.loads(archive.read_text()) if archive.exists() else []}
    elif method == "thread/delete":
        target = params["threadId"]
        try:
            transcript(target).unlink()
        except FileNotFoundError:
            emit(id=ident, error={"code": -32600, "message": f"no rollout found for thread id {target}"})
            continue
    elif method == "turn/start":
        assert thread == params["threadId"] and params["summary"] == "concise"
        assert (params["model"], params["effort"]) in (("fixture", "low"), ("fixture-next", "high"))
        if background_task:
            assert mcp_checked
            assert params["approvalPolicy"] == "never"
            assert params["sandboxPolicy"] == {"type": "workspaceWrite", "writableRoots": [], "networkAccess": False,
                                               "excludeTmpdirEnvVar": True, "excludeSlashTmp": True}
        prompt = next((item["text"] for item in params["input"] if item["type"] == "text"), "")
        if prompt.partition(" (")[0] == "Switch to full fixture":
            assert (params["model"], params["effort"], sandbox) == ("fixture-next", "high", "danger-full-access")
        elif prompt == "Restore restricted fixture":
            assert (params["model"], params["effort"], sandbox) == ("fixture", "low", "workspace-write")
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
        if background_task:
            assert decision == "decline"
        notify("serverRequest/resolved", requestId=ident)
        item = turn["items"][-1]
        item.update(status="completed" if decision == "accept" else "declined",
                    aggregatedOutput="live fixture output", exitCode=0)
        notify("item/completed", turnId=turn["id"], item=item)
        complete("completed")
        continue
    emit(id=ident, result=result)
