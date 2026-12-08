"""Bounded transcript pages shared by operator clients."""

from dataclasses import asdict

from .display_text import bounded_text, json_text_size


def session_page(app, ident=None, before=None):
    if before is not None and (type(before) is not int or not 0 < abs(before) < 2**63):
        raise ValueError
    current = app.sessions.get(ident)
    limit = 50
    while True:
        rows, previous, reply_id, has_reply = app.sessions.transcript_page(current.id, limit=limit, before=before)
        if sum(json_text_size(row.body) for row in rows) <= 1024 * 1024 or limit == 1:
            break
        limit = max(1, limit // 2)
    messages = [asdict(row) for row in rows]
    if limit == 1:
        for row in messages:
            row["body"] = bounded_text(row["body"], 512 * 1024)
    if before is None and app.controls().busy:
        indices = {row["id"]: index for index, row in enumerate(messages)}
        for ident, message in app.session_live.copy().values():
            if ident == current.id:
                row = asdict(message)
                row["body"] = bounded_text(row["body"], 128 * 1024)
                index = indices.get(message.id)
                if index is None:
                    messages.append(row)
                else:
                    messages[index] = row
    return {"id": current.id, "messages": messages, "before": previous, "has_reply": has_reply}, reply_id
