"""Headless chat completion requests, validation, and local inference."""

from dataclasses import asdict, dataclass
from math import isfinite
from time import monotonic

from .completion_http import loopback_url, packets
from .contracts import ReplyCompleted, ReplyFailed, ReplyText, TurnRequest, VoiceError
from .lfm3_prompt import SYSTEM_LIMIT, context_budget
from .llm import DEFAULT_HISTORY_CHARS, MAX_REPLY, ChatClient, LlmProfile


DEFAULT_ENDPOINT = "http://127.0.0.1:18770/v1/chat/completions"
DEFAULT_SYSTEM = "Keep replies brief and natural for a voice conversation. Use plain text."
PROMPT_LIMIT = 16_384
GENERATION_TIMEOUT = 180
MAX_PROMPT_CHARS = 512 * 1024
MAX_GENERATION_SECONDS = 3600
COMPLETION_OVERHEAD_SECONDS = 160


def loopback_endpoint(value):
    url = loopback_url(value)
    if url.query or not url.path.endswith("/chat/completions"):
        raise VoiceError("Use a loopback chat completions endpoint on the execution node.")
    return url


@dataclass(frozen=True)
class GenerationSettings:
    temperature: float = 0.1
    max_tokens: int = 192
    top_p: float = 0.95
    top_k: int = 50
    repeat_penalty: float = 1.1
    seed: int = -1
    thinking: str = "off"
    thinking_limit: int = 64
    stream: bool = True
    prompt_limit: int = PROMPT_LIMIT
    timeout_seconds: int = GENERATION_TIMEOUT

    def __post_init__(self):
        for name, low, high in (("temperature", 0, 2), ("top_p", 0, 1), ("repeat_penalty", 0.5, 2)):
            value = getattr(self, name)
            if type(value) not in (int, float) or not low <= value <= high:
                raise VoiceError(f"Invalid generation setting: {name}.")
        for name, low, high in (("max_tokens", 1, 4096), ("top_k", 0, 512),
                                ("seed", -1, 2_147_483_647), ("thinking_limit", -1, 4096),
                                ("prompt_limit", 1, MAX_PROMPT_CHARS),
                                ("timeout_seconds", 1, MAX_GENERATION_SECONDS)):
            value = getattr(self, name)
            if type(value) is not int or not low <= value <= high:
                raise VoiceError(f"Invalid generation setting: {name}.")
        if self.thinking not in ("off", "on", "server") or type(self.stream) is not bool:
            raise VoiceError("Invalid thinking or streaming selection.")

    @property
    def history_chars(self):
        return max(DEFAULT_HISTORY_CHARS, self.prompt_limit)

    def sampling(self, *, zero_thinking_budget=True):
        values = {"top_p": self.top_p, "top_k": self.top_k, "repeat_penalty": self.repeat_penalty,
                  "seed": self.seed, "reasoning_format": "deepseek"}
        if self.thinking == "off":
            values.update(chat_template_kwargs={"enable_thinking": False}, reasoning_effort="none")
            if zero_thinking_budget:
                values["reasoning_budget_tokens"] = 0
        elif self.thinking == "on":
            values.update(chat_template_kwargs={"enable_thinking": True}, reasoning_budget_tokens=self.thinking_limit)
        return values


@dataclass(frozen=True)
class CompletionRequest:
    prompt: str
    system: str = DEFAULT_SYSTEM
    generation: GenerationSettings = GenerationSettings()
    history: tuple = ()

    def __post_init__(self):
        if not isinstance(self.generation, GenerationSettings) or not isinstance(self.history, (tuple, list)):
            raise VoiceError("Invalid completion settings or history.")
        limit = self.generation.prompt_limit
        if not isinstance(self.prompt, str) or not self.prompt.strip() or len(self.prompt) > limit:
            raise VoiceError(f"Enter a user prompt of 1 to {limit:,} characters.")
        if not isinstance(self.system, str) or len(self.system.encode("utf-8")) > SYSTEM_LIMIT:
            raise VoiceError("Use a system prompt of up to 1 MiB.")
        if len(self.history) > 8 or any(not isinstance(pair, (list, tuple)) or len(pair) != 2
                                       or any(not isinstance(text, str) for text in pair) for pair in self.history):
            raise VoiceError("Invalid completion history.")
        kept = []
        remaining = self.generation.history_chars
        for user, answer in reversed(self.history):
            remaining -= len(user) + len(answer)
            if remaining < 0:
                break
            kept.append((user, answer))
        object.__setattr__(self, "history", tuple(reversed(kept)))

    @classmethod
    def decode(cls, value):
        return cls(value["prompt"], value["system"], GenerationSettings(**value["generation"]), value["history"])

    def encode(self):
        value = asdict(self)
        # Older workers understand the original fields and retain their default limits.
        for name, default in (("prompt_limit", PROMPT_LIMIT), ("timeout_seconds", GENERATION_TIMEOUT)):
            if value["generation"][name] == default:
                del value["generation"][name]
        return value


def completion_job_seconds(payload):
    settings = GenerationSettings(**payload["generation"])
    return settings.timeout_seconds + COMPLETION_OVERHEAD_SECONDS


@dataclass(frozen=True)
class CompletionResult:
    text: str
    elapsed: float
    first: float | None = None

    def __post_init__(self):
        try:
            valid_elapsed = type(self.elapsed) in (int, float) and isfinite(self.elapsed) and self.elapsed >= 0
        except OverflowError:
            valid_elapsed = False
        if (not isinstance(self.text, str) or not self.text.strip() or len(self.text.encode()) > MAX_REPLY
                or not valid_elapsed
                or (self.first is not None and (type(self.first) not in (int, float) or not 0 <= self.first <= self.elapsed))):
            raise VoiceError("The model returned an invalid completion result.")

    def status(self):
        latency = f" · first text {self.first:.2f}s" if self.first is not None else ""
        return f"Complete{latency} · total {self.elapsed:.2f}s"


def generate(endpoint, model, request, stop, report=lambda *_: None, *, zero_thinking_budget=True):
    loopback_endpoint(endpoint)
    settings = request.generation
    profile = LlmProfile(name="Completion", endpoint=endpoint, model=model, stream=settings.stream,
                         temperature=settings.temperature, max_tokens=settings.max_tokens,
                         system_prompt=request.system, credential="").validate(system_limit=SYSTEM_LIMIT)
    start, first, saw_thinking = monotonic(), None, False

    def with_budget(_manager, url, _key, payload, stopped, **_options):
        counts = context_budget(url, payload, stopped)
        if stopped.is_set():
            return
        report("budget", counts.display(settings.max_tokens) if counts else "Token budget unavailable for this endpoint.")
        if counts is not None and counts.prompt is not None and counts.prompt + settings.max_tokens > counts.context:
            raise VoiceError("This request exceeds the context. Shorten the prompt or lower max output tokens.")
        yield from packets("POST", url, payload, stopped, monotonic() + settings.timeout_seconds)

    def received_first():
        nonlocal first
        first = monotonic() - start
        report("first", "")

    def received_thinking(text):
        nonlocal saw_thinking
        saw_thinking |= bool(text.strip())
        report("thinking", text)

    client = ChatClient(profile, "", post=with_budget, history_chars=settings.history_chars, sampling=settings.sampling(
        zero_thinking_budget=zero_thinking_budget))
    client.history.extend(request.history)
    pieces = []
    for event in client.send(TurnRequest(request.prompt, on_first_text=received_first), stop,
                             on_reasoning=received_thinking):
        if isinstance(event, ReplyText):
            pieces.append(event.text)
            report("text", event.text)
        elif isinstance(event, ReplyFailed):
            message = event.message
            if saw_thinking and message == "The LLM returned no reply text.":
                message = "The model returned thinking text only. Lower its limit or raise max output tokens."
            raise VoiceError(message)
        elif isinstance(event, ReplyCompleted):
            return CompletionResult("".join(pieces), monotonic() - start, first)
    if not stop.is_set():
        raise VoiceError("The local server closed the request.")
    return None
