"""Saved model configuration and the effective settings pinned to a session."""

from dataclasses import asdict, dataclass
import re

from .completion import GenerationSettings
from .contracts import VoiceError
from .llm import LlmProfile
from .node_protocol import Offer


def profile_name(name):
    if not isinstance(name, str) or name != name.strip() or not re.fullmatch(r"[^\x00-\x1f\x7f]{1,60}", name):
        raise VoiceError("Enter a name of up to 60 characters.")
    return name


@dataclass(frozen=True)
class ModelProfile:
    name: str
    provider: str
    settings: dict

    def __post_init__(self):
        profile_name(self.name)
        try:
            if self.provider == "local":
                offer, generation = self.local()
                if offer.kind != "completion":
                    raise ValueError
                normalized = {"offer": asdict(offer), "generation": asdict(generation)}
            elif self.provider == "kindroid":
                normalized = {field: self.settings[field] for field in ("key", "ai_id")}
                if any(not isinstance(value, str) or not re.fullmatch(r"[A-Z_][A-Z0-9_]{0,79}", value)
                       for value in normalized.values()) or normalized["key"] == normalized["ai_id"]:
                    raise ValueError
            elif self.provider == "chat_api":
                normalized = asdict(self.api())
                del normalized["name"], normalized["system_prompt"]
            else:
                raise ValueError
            if normalized.keys() != self.settings.keys():
                raise ValueError
        except (TypeError, KeyError, ValueError):
            raise VoiceError("Enter valid settings for this model provider.") from None
        object.__setattr__(self, "settings", normalized)

    def local(self):
        return Offer(**self.settings["offer"]), GenerationSettings(**self.settings["generation"])

    def api(self, prompt=""):
        config = LlmProfile(name="Session profile", system_prompt=prompt, **self.settings).validate()
        return LlmProfile(self.name, config.endpoint, config.model, config.stream, config.temperature,
                          config.max_tokens, config.system_prompt, config.credential)

    @classmethod
    def with_local(cls, name, offer, generation):
        return cls(name, "local", {"offer": asdict(offer), "generation": asdict(generation)})

    @classmethod
    def with_api(cls, profile):
        options = asdict(profile)
        del options["name"], options["system_prompt"]
        return cls(profile.name, "chat_api", options)


DEFAULT_KINDROID = ModelProfile("Kindroid", "kindroid", {"key": "KINDROID_API_KEY", "ai_id": "KINDROID_AI_ID"})


@dataclass(frozen=True)
class SessionConfig:
    model: ModelProfile
    prompt: str = ""
    prompt_name: str = ""
    model_id: str | None = None
    prompt_id: str | None = None

    def __post_init__(self):
        if not isinstance(self.prompt, str) or len(self.prompt) > 8192:
            raise VoiceError("Use up to 8,192 characters for the system prompt.")
        if self.model.provider == "kindroid" and self.prompt.strip():
            raise VoiceError("Kindroid uses its configured persona. Leave the system prompt empty.")

    @property
    def label(self):
        return f"{self.prompt_name} · {self.model.name}" if self.prompt_name else self.model.name

    def encode(self):
        return asdict(self)

    @classmethod
    def decode(cls, values):
        return cls(**{**values, "model": ModelProfile(**values["model"])})
