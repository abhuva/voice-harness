"""Run the pinned Strata Inkling engine behind a private, job-owned HTTP server."""

from contextlib import contextmanager
from dataclasses import dataclass
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

from .contracts import VoiceError
from .gpu_identity import cuda_uuid
from .hardware import available_nvidia_vram
from .local_llama import LlamaProfile, open_loopback


@dataclass(frozen=True)
class StrataProfile(LlamaProfile):
    source: Path | None = None
    python: Path | None = None

    def gpu_capacity(self):
        uuid = cuda_uuid(0)  # Strata's server config pins CUDA device 0.
        return "CUDA0", available_nvidia_vram(gpu_uuid=uuid) if uuid is not None else None

    @property
    def tokenizer(self):
        return self.runner.parent / "tokenizers" / self.alias

    @property
    def installed(self):
        if not (super().installed and self.source is not None
                and (self.source / "terminal/serve/server.py").is_file()
                and (self.python is None or self.python.is_file())):
            return False
        if self.model.suffix.casefold() == ".strata" or (self.tokenizer / "vocab.json").is_file():
            return True
        return any((directory / "chat_template.jinja").is_file() and
                   any((directory / name).is_file() for name in ("tokenizer.json", "tokenizer.hf.json"))
                   for directory in (self.model.parent, self.tokenizer, self.tokenizer.parent))

    def config(self, tokenizer):
        return {"exe": str(self.runner), "cwd": str(self.runner.parent), "backend": "cuda", "gpu": "0",
                "model_name": self.alias, "tokenizer": str(tokenizer), "parallel": 1,
                "args": ["--serve", "--native", str(self.model), "--max-context", str(self.context),
                         "--kv", "fp8", "--draft", "off", "--vram-reserve-mib", str(self.gpu_reserve_mib), *self.flags]}


@contextmanager
def open_strata(profile, stop, *, resident=None, extra_vram=0):
    if stop.is_set():
        yield None
        return
    if not profile.installed:
        raise VoiceError("The selected model or its Strata server is missing.")
    profile.require_capacity(extra_vram=extra_vram)
    with TemporaryDirectory(prefix="voice-harness-strata-") as directory:
        settings = Path(directory) / "server.json"
        settings.write_text(json.dumps(profile.config(profile.tokenizer)), encoding="utf-8")
        terminal = profile.source / "terminal"
        bootstrap = "import sys,runpy; sys.path.insert(0,sys.argv.pop(1)); runpy.run_module('serve.server',run_name='__main__')"

        def command(port):
            return [str(profile.python or sys.executable), "-c", bootstrap, str(terminal), "--engine", "strata",
                    "--config", str(settings), "--host", "127.0.0.1", "--port", str(port), "--offline", "--no-api-key"]

        env = {**os.environ, "PYTHONUTF8": "1"}
        with open_loopback(command, stop, timeout=110, label="Strata", env=env, cwd=terminal,
                           resident=resident) as base:
            yield base
