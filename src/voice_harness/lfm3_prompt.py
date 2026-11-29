"""Read lab prompt files and check the formatted request against llama.cpp's context."""

from dataclasses import dataclass
import json
from pathlib import Path
from time import monotonic
from urllib.parse import urlencode, urlsplit, urlunsplit

from .completion_http import CompletionHttpError, packets
from .contracts import VoiceError


SYSTEM_LIMIT = 1024 * 1024
METADATA_LIMIT = 4 * 1024 * 1024


def read_system_file(path):
    try:
        with Path(path).open("rb") as source:
            data = source.read(SYSTEM_LIMIT + 1)
        if len(data) > SYSTEM_LIMIT:
            raise VoiceError("Choose a prompt file of up to 1 MiB.")
        return data.decode("utf-8-sig")
    except (OSError, UnicodeError):
        raise VoiceError("Could not read the system prompt file. Use UTF-8 text.") from None


@dataclass(frozen=True)
class PromptBudget:
    prompt: int | None
    context: int

    def display(self, output_tokens):
        if self.prompt is None:
            return f"{self.context:,} context tokens. The server checks the formatted prompt."
        return f"{self.prompt:,} prompt + {output_tokens:,} output / {self.context:,} context tokens"


def metadata(method, url, stop, payload=None, *, timeout=10):
    if stop.is_set():
        return None
    stream = packets(method, url, payload, stop, monotonic() + timeout)
    try:
        data = bytearray()
        for block in stream:
            data.extend(block)
            if len(data) > METADATA_LIMIT:
                raise VoiceError("The formatted prompt is too large to check. Shorten the system prompt or history.")
        return json.loads(data) if data and not stop.is_set() else None
    except (CompletionHttpError, ValueError):
        return None
    finally:
        stream.close()


def context_budget(endpoint, payload, stop):
    url = urlsplit(endpoint)
    root = urlunsplit((url.scheme, url.netloc, "", "", ""))
    try:
        model = payload["model"]
        props = metadata("GET", root + "/props?" + urlencode({"model": model}), stop, timeout=25)
        if props is None:
            return None
        limit = props["default_generation_settings"]["n_ctx"]
        if type(limit) is not int or limit <= 0:
            return None
        formatted = metadata("POST", root + "/apply-template", stop, payload)
        if formatted is None:
            return PromptBudget(None, limit)
        tokens = metadata("POST", root + "/tokenize", stop,
                          {"model": model, "content": formatted["prompt"], "add_special": False,
                           "parse_special": True})
        if tokens is None or not isinstance(tokens["tokens"], list):
            return PromptBudget(None, limit)
        return PromptBudget(len(tokens["tokens"]), limit)
    except (KeyError, TypeError, ValueError):
        return None
