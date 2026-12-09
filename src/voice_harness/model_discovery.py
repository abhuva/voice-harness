"""Build public model inventory from local files and configured loopback servers."""

from dataclasses import dataclass, replace
import json
from pathlib import Path, PureWindowsPath
import re
import shutil
from threading import Event
from urllib.parse import urlunsplit

from .completion import DEFAULT_ENDPOINT, loopback_endpoint
from .contracts import VoiceError
from .lfm3_prompt import metadata
from .local_llama import LlamaProfile, bonsai_profile, gpu_in_use, runtime_home
from .node_protocol import DiscoveredModel, Offer
from .strata_runtime import StrataProfile

MODEL_FILES = {"lfm3-local": "LFM3-1.7B-Q4_K_M.gguf",
               "lfm3-abliterated": "LFM3-1.7B-abliterated-Q4_K_M.gguf"}
MIB = 1024 ** 2
LFM3_RAM_MIB = 1536
LFM3_VRAM_MIB = 1792
DEFAULT_RAM, DEFAULT_VRAM = LFM3_RAM_MIB * MIB, LFM3_VRAM_MIB * MIB
MAX_DISCOVERED = 128
BONSAI_COMPLETION_ID = "bonsai-2.5-27b"


@dataclass(frozen=True)
class Endpoint:
    url: str
    backend: str
    ram_mib: int
    vram_mib: int


@dataclass(frozen=True)
class Target:
    ram_mib: int
    vram_mib: int
    endpoint: str = ""
    profile: LlamaProfile | None = None


@dataclass(frozen=True)
class Catalogue:
    targets: dict[Offer, Target]
    models: tuple[DiscoveredModel, ...]


def model_alias(value):
    return (isinstance(value, str) and value.isprintable() and not any(c.isspace() for c in value)
            and not value.startswith("/") and "\\" not in value and not PureWindowsPath(value).drive)


def server_offers(url, backend, stop):
    parsed = loopback_endpoint(url)
    path = parsed.path.removesuffix("/chat/completions") + "/models"
    models_url = urlunsplit((parsed.scheme, parsed.netloc, path, "", ""))
    try:
        result = metadata("GET", models_url, stop, timeout=2)
        offers = []
        for item in result["data"][:MAX_DISCOVERED]:
            try:
                model = item["id"]
                if model_alias(model):
                    offers.append(Offer("completion", model, backend))
            except (ValueError, TypeError, KeyError):
                continue
        return tuple(dict.fromkeys(offers))
    except (ValueError, KeyError, TypeError, VoiceError):
        return ()


class ModelDiscovery:
    def __init__(self, local):
        self.local = local
        self.pi_root = runtime_home() / "pi-review"
        self.error = ""
        try:
            self.directories, self.endpoints, self.gguf = self.read_configuration()
        except (OSError, KeyError, TypeError, ValueError, VoiceError, AttributeError):
            self.error = "Could not read model-inventory.json or completion-endpoint.json."
            self.directories, self.endpoints, self.gguf = (), (), ()

    def local_path(self, value):
        path = Path(value)
        return path if path.is_absolute() else self.local / path

    @staticmethod
    def estimate(row):
        backend, ram, vram = row["backend"], row["ram_mib"], row.get("vram_mib", 0)
        if (backend not in ("cpu", "cuda", "vulkan") or type(ram) is not int or not 1 <= ram <= 262144
                or type(vram) is not int or not 0 <= vram <= 262144 or bool(vram) != (backend != "cpu")):
            raise ValueError("Invalid model resource estimate.")
        return backend, ram, vram

    @staticmethod
    def launch_flags(row, backend):
        flags = []
        device = row.get("device")
        if device is not None:
            prefix = {"cuda": "CUDA", "vulkan": "Vulkan"}.get(backend)
            if prefix is None or not isinstance(device, str) or not re.fullmatch(prefix + r"[0-9]{1,2}", device):
                raise ValueError("Invalid GGUF GPU device.")
            flags.extend(("--device", device))
        for field, option, low, high in (("cpu_moe_layers", "--n-cpu-moe", 0, 256),
                                         ("ubatch_size", "--ubatch-size", 16, 512)):
            value = row.get(field)
            if value is not None:
                if type(value) is not int or not low <= value <= high:
                    raise ValueError(f"Invalid GGUF {field}.")
                flags.extend((option, str(value)))
        warmup, auto_fit = row.get("warmup"), row.get("auto_fit")
        if any(value is not None and type(value) is not bool for value in (warmup, auto_fit)):
            raise ValueError("Invalid GGUF warmup or automatic fitting setting.")
        if warmup is not None:
            flags.append("--warmup" if warmup else "--no-warmup")
        if auto_fit is not None:
            flags.extend(("--fit", "on" if auto_fit else "off"))
        flash_attention = row.get("flash_attention")
        if flash_attention is not None:
            if flash_attention not in ("on", "off", "auto"):
                raise ValueError("Invalid GGUF flash attention setting.")
            flags.extend(("--flash-attn", flash_attention))
        kv_cache_type = row.get("kv_cache_type")
        if kv_cache_type is not None:
            if kv_cache_type not in ("f16", "q8_0"):
                raise ValueError("Invalid GGUF KV cache type.")
            if kv_cache_type == "q8_0" and flash_attention == "off":
                raise ValueError("The q8_0 KV cache requires flash attention.")
            flags.extend(("--cache-type-k", kv_cache_type, "--cache-type-v", kv_cache_type))
        return tuple(flags)

    def read_configuration(self):
        def read(file, default):
            try:
                return json.loads((self.local / file).read_text("utf-8-sig"))
            except FileNotFoundError:
                return default

        config = read("model-inventory.json", {})
        roots, servers, profiles = (config.get(field, []) for field in ("directories", "endpoints", "gguf"))
        if any(not isinstance(rows, list) or len(rows) > limit
               for rows, limit in ((roots, 16), (servers, 3), (profiles, 32))):
            raise ValueError("Too many model discovery sources.")
        old = read("completion-endpoint.json", None)
        if old is not None:
            servers = [old, *servers]
        endpoints = []
        for row in servers:
            url = row["endpoint"]
            loopback_endpoint(url)
            endpoints.append(Endpoint(url, *self.estimate(row)))
        gguf = []
        for row in profiles:
            backend, ram, vram = self.estimate(row)
            alias, context = row["id"], row["context"]
            Offer("completion", alias, backend)
            if (not model_alias(alias)
                    or type(context) is not int or not 512 <= context <= 262144):
                raise ValueError("Invalid GGUF launch profile.")
            model, runner = self.local_path(row["file"]), self.local_path(row["runner"])
            engine = row.get("engine", "llama.cpp")
            formats = (".gguf", ".strata") if engine == "strata" else (".gguf",)
            if model.suffix.casefold() not in formats:
                raise ValueError("Unsupported model file for this engine.")
            zero_thinking_budget = row.get("zero_thinking_budget", engine != "strata")
            if type(zero_thinking_budget) is not bool:
                raise ValueError("Invalid GGUF thinking budget setting.")
            args = (model, runner, alias, backend, context, ram, vram)
            if engine == "strata" and backend == "cuda":
                flags = []
                for field in ("vram_experts_gib", "ram_experts_gib"):
                    value = row[field]
                    if type(value) not in (float, int) or not 0 < value <= 128:
                        raise ValueError("Invalid Strata expert memory allocation.")
                    flags.extend(("--" + field.replace("_", "-").removesuffix("-gib") + "-gb", str(value)))
                python = self.local_path(row["python"]) if row.get("python") else None
                gguf.append(StrataProfile(*args, tuple(flags), zero_thinking_budget=zero_thinking_budget,
                                          source=self.local_path(row["strata_source"]), python=python))
            elif engine == "llama.cpp":
                gguf.append(LlamaProfile(*args, self.launch_flags(row, backend),
                                         zero_thinking_budget=zero_thinking_budget))
            else:
                raise ValueError("Unsupported completion model engine or backend.")
        return tuple(self.local_path(root) for root in roots), tuple(endpoints), tuple(gguf)

    def scan(self):
        models, targets, known = [], {}, set()
        gpu_busy = gpu_in_use()

        def record(model, backend, source, target=None, reason="", review=False):
            if len(models) >= MAX_DISCOVERED:
                return
            offer = Offer("completion", model, backend) if target else None
            if offer in targets:
                return
            abilities = (("completion",) if target else ()) + (("review",) if review else ())
            estimates = (target.ram_mib, target.vram_mib) if target else (0, 0)
            reserve = (target.profile.gpu_reserve_mib if target.profile else 256) if target and target.vram_mib else 0
            item = DiscoveredModel(model, backend, source, reason, abilities, *estimates,
                                   gpu_reserve_mib=reserve, busy=bool(gpu_busy and target and target.vram_mib))
            if item not in models:
                models.append(item)
            if offer is not None:
                targets[offer] = target

        runner = self.local / "jevos-vulkan/b12777/llama-server.exe"
        bundled_ready = runner.is_file()
        missing_bundled = []
        for alias, file in MODEL_FILES.items():
            path = self.local / "lfm3" / file
            if path.is_file():
                known.add(path.resolve())
                if bundled_ready:
                    profile = LlamaProfile(path, runner, alias, "vulkan", 4096, LFM3_RAM_MIB, LFM3_VRAM_MIB,
                                           ("--device", "Vulkan0", "--fit", "off", "-t", "2", "--threads-batch", "2",
                                            "--reasoning", "off", "--no-warmup", "--no-cache-prompt", "--cache-ram", "0"),
                                           gpu_reserve_mib=256, allow_unknown_vram=True)
                    record(alias, "vulkan", "file", Target(LFM3_RAM_MIB, LFM3_VRAM_MIB, profile=profile))
                else:
                    missing_bundled.append(alias)
        if missing_bundled:
            running = server_offers(DEFAULT_ENDPOINT, "vulkan", Event())
            for alias in missing_bundled:
                if Offer("completion", alias, "vulkan") in running:
                    record(alias, "vulkan", "server", Target(LFM3_RAM_MIB, LFM3_VRAM_MIB, DEFAULT_ENDPOINT))
                else:
                    record(alias, "vulkan", "file", reason="Missing bundled LFM3 runner")

        bonsai = replace(bonsai_profile(self.pi_root), alias=BONSAI_COMPLETION_ID)
        for profile in (bonsai, *self.gguf):
            if profile.model.is_file():
                known.add(profile.model.resolve())
                if profile.installed:
                    review = profile is bonsai and bool(shutil.which("node")) and (
                        self.pi_root / "pi/node_modules/@earendil-works/pi-coding-agent/dist/cli.js").is_file()
                    record(profile.alias, profile.backend, "file",
                           Target(profile.ram_mib, profile.vram_mib, profile=profile), review=review)
                else:
                    reason = ("Missing Strata server, Python, or tokenizer" if isinstance(profile, StrataProfile)
                              else "Missing configured runner")
                    record(profile.alias, profile.backend, "file", reason=reason)

        for endpoint in self.endpoints:
            for offer in server_offers(endpoint.url, endpoint.backend, Event()):
                record(offer.model, offer.backend, "server", Target(endpoint.ram_mib, endpoint.vram_mib, endpoint.url))

        for root in dict.fromkeys((self.local / "lfm3", self.local / "models", self.pi_root, *self.directories)):
            if len(models) >= MAX_DISCOVERED:
                break
            try:
                for path in root.glob("*.gguf"):
                    if len(models) >= MAX_DISCOVERED:
                        break
                    if path.is_file() and path.name.isprintable() and len(path.name) <= 160 and path.resolve() not in known:
                        known.add(path.resolve())
                        record(path.name, "", "file", reason="No compatible launch profile configured")
            except OSError:
                continue

        return Catalogue(targets, tuple(models))
