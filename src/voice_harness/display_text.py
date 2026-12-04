"""Size limits for text sent in JSON snapshots."""

import json


def json_text_size(text):
    return len(json.dumps(text, ensure_ascii=False).encode("utf-8"))


def bounded_text(text, limit):
    if json_text_size(text) <= limit:
        return text
    notice = "[Earlier text omitted in this view]\n"
    # One Unicode character occupies at most six bytes including JSON escaping.
    return notice + text[-((limit - json_text_size(notice)) // 6):]
