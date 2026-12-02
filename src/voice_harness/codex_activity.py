"""Reduce Codex events to the bounded, displayable part of a conversation."""

MAX_TURNS = 8
MAX_ITEMS = 48
MAX_TEXT = 6000
DELTAS = {
    "item/agentMessage/delta": ("assistant", "Codex"),
    "item/reasoning/summaryTextDelta": ("reasoning", "Reasoning summary"),
    "item/commandExecution/outputDelta": ("tool", "Command"),
    "item/fileChange/outputDelta": ("tool", "File changes"),
}
TOOLS = {
    "commandExecution": "Command", "fileChange": "File changes",
    "mcpToolCall": "MCP tool", "dynamicToolCall": "Tool",
    "webSearch": "Web search", "collabAgentToolCall": "Agent tool",
    "imageView": "View image", "imageGeneration": "Generate image",
    "plan": "Plan",
}


def bounded(value):
    value = value if isinstance(value, str) else ""
    return value if len(value) <= MAX_TEXT else value[:MAX_TEXT] + "\n[Display limit reached]"


def item_view(item):
    kind = item.get("type")
    if kind == "userMessage":
        return "user", "You", "\n".join(part["text"] for part in item.get("content", [])
                                         if part.get("type") == "text")
    if kind == "agentMessage":
        return "assistant", "Codex", item.get("text")
    if kind == "reasoning":
        return "reasoning", "Reasoning summary", "\n".join(item.get("summary", []))
    if kind in TOOLS:
        title = item.get("command") or item.get("tool") or TOOLS[kind]
        if item.get("server"):
            title = f"{item['server']} · {title}"
        details = item.get("aggregatedOutput") or item.get("query") or item.get("text") or ""
        if kind == "fileChange":
            details = "\n\n".join(f"{change.get('path', '')}\n{change.get('diff', '')}"
                                   for change in item.get("changes", []))
        if kind == "mcpToolCall":
            result = item.get("result") or {}
            details = "\n".join(part["text"] for part in result.get("content", [])
                                if part.get("type") == "text")
        if item.get("exitCode") is not None:
            details += f"\nExit code {item['exitCode']}"
        return "tool", title, details
    return None


def put_item(turn, ident, kind, title, text, status, *, image_count=0):
    items = turn["items"]
    previous = items.get(ident, {})
    if ident not in items and len(items) >= MAX_ITEMS:
        # Keep the prompt and latest reply while rolling off earlier activity.
        earliest = next((key for key, item in items.items() if item["kind"] in ("tool", "reasoning")),
                        list(items)[1])
        items.pop(earliest)
        turn["summaries"].pop(earliest, None)
        turn["truncated"] = True
    if kind == "reasoning" and status == "completed":
        turn["summaries"].pop(ident, None)
    else:
        text = text or previous.get("text", "")
    items[ident] = {"id": ident, "kind": kind, "title": bounded(title)[:400],
                    "text": bounded(text), "status": status}
    if image_count:
        items[ident]["imageCount"] = image_count


def update_item(turn, item, status):
    display = item_view(item)
    if display is not None:
        image_count = 0
        if display[0] == "user":
            turn["items"].pop("prompt", None)
            image_count = sum(part.get("type") in ("image", "localImage") for part in item.get("content", []))
        put_item(turn, item["id"], *display, item.get("status", status), image_count=image_count)


def update_delta(turn, method, params):
    ident = params["itemId"]
    kind, title = DELTAS[method]
    previous = turn["items"].get(ident, {})
    before = previous.get("text", "")
    if len(before) <= MAX_TEXT:
        if kind == "reasoning":
            sections = turn["summaries"].setdefault(ident, {})
            index = params["summaryIndex"]
            sections[index] = (sections.get(index, "") + params["delta"])[:MAX_TEXT + 1]
            text = "\n".join(sections[key] for key in sorted(sections))
        else:
            text = before + params["delta"]
        put_item(turn, ident, kind, previous.get("title", title), text, "running")


def turn_view(turn):
    display = {"id": turn["id"], "status": turn["status"], "items": {}, "truncated": False, "summaries": {}}
    for item in turn.get("items", []):
        update_item(display, item, "completed")
    return display


def turn_snapshot(turn):
    return {key: value for key, value in turn.items() if key != "summaries"} | {
        "items": list(turn["items"].values())
    }
