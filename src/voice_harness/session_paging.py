"""Bounded transcript pages shared by operator clients."""

from dataclasses import asdict


def session_page(app, ident=None, before=None):
    if before is not None and (type(before) is not int or before < 1):
        raise ValueError
    current = app.sessions.get(ident)
    limit = 50
    while True:
        rows, previous, reply_id, has_reply = app.sessions.transcript_page(current.id, limit=limit, before=before)
        if sum(len(row.body.encode()) for row in rows) <= 1024 * 1024 or limit == 1:
            break
        limit = max(1, limit // 2)
    messages = [asdict(row) for row in rows]
    if limit == 1:
        for row in messages:
            if len(row["body"]) > 250_000:
                row["body"] = row["body"][-250_000:]
                row["status"] = (row["status"] + " · Showing the last 250,000 characters").strip(" ·")
    if before is None and app.controls().busy:
        indices = {row["id"]: index for index, row in enumerate(messages)}
        for ident, message in app.session_live.copy().values():
            if ident == current.id:
                row = asdict(message)
                index = indices.get(message.id)
                if index is None:
                    messages.append(row)
                else:
                    messages[index] = row
    return {"id": current.id, "messages": messages, "before": previous, "has_reply": has_reply}, reply_id
