"""Machine identity and installed model offers."""

from dataclasses import dataclass
from hashlib import file_digest, sha256
import json
import os
from socket import gethostname
from uuid import uuid4

from .contracts import VoiceError
from .engine import cuda_command
from .fluid_vulkan import MODEL as FLUID_MODEL, MODEL_BYTES
from .jevos import MODEL, installation
from .jevos_vulkan import VULKAN_DIRECTORY, vulkan_installation
from .node_protocol import Offer, TtsChoice, TtsVoice, node_id
from .presets import SILENCIO_VOICES, SynthesisSettings, TTS_MODELS, VoiceLibrary
from .recognizer import FLUID_PROFILE


@dataclass(frozen=True)
class NodeIdentity:
    ident: str
    name: str


def identity(directory):
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "node-id"
    if not path.exists():
        value = str(uuid4())
        tmp = directory / f".node-{value}.tmp"
        try:
            tmp.write_text(value, encoding="ascii")
            try:
                os.link(tmp, path)
            except FileExistsError:
                pass
        finally:
            tmp.unlink(missing_ok=True)
    try:
        return NodeIdentity(node_id(path.read_text("ascii").strip()), gethostname())
    except (OSError, ValueError):
        raise VoiceError("Could not read this machine's Voice Harness node ID.") from None


def stt_offer(options):
    return Offer("stt", options.model, options.stt_backend)


def decision_offer(backend):
    return Offer("decision", MODEL, backend)


def tts_offer(options, library):
    model, preset = options.model, options.preset
    version = ""
    if preset != "alba" and preset not in SILENCIO_VOICES:
        try:
            _, voice = library.resolve(options, check_assets=False)
            if model == "silencio2":
                recipe = library.recipes()[preset]
                digest = sha256(repr(recipe).encode())
                for clip in recipe.samples:
                    with (library.samples / clip).open("rb") as source:
                        digest.update(file_digest(source, "sha256").digest())
                version = digest.hexdigest()
            else:
                with (library.root / voice).open("rb") as source:
                    version = file_digest(source, "sha256").hexdigest()
        except (OSError, KeyError, VoiceError):
            version = "missing"
    return Offer("tts", model, options.backend, preset, version)


def tts_catalogue(offers, library):
    recipes = library.recipes()
    by_model = {model: library.voices(model, recipes) for model in TTS_MODELS}
    voices = []
    for offer in offers:
        if offer.kind == "tts":
            label, temperature = by_model[offer.model].get(offer.preset, (offer.preset, 0.3))
            label = "".join(char if char.isprintable() else " " for char in label)
            voices.append(TtsVoice(TtsChoice(offer, temperature), label))
    return tuple(voices)


def _complete(directory, entries):
    return all((directory / entry["name"]).is_file() and (directory / entry["name"]).stat().st_size == entry["bytes"]
               for entry in entries)


def _recognition_offers(settings):
    root = settings.dictate
    if (root / "upstream/local_stt.py").is_file():
        try:
            registry = json.loads((root / "model-registry.json").read_text("utf-8"))
            for item in registry["models"]:
                if item["id"] in ("german", "multilingual") and _complete(root / "models" / item["id"], item["files"]):
                    yield Offer("stt", item["id"], "cpu")
        except (OSError, ValueError, KeyError, TypeError):
            pass
        try:
            if _complete(root / "models/fluid-speech-pro", json.loads(FLUID_PROFILE.read_text("utf-8"))["files"]):
                yield Offer("stt", "fluid-speech-pro", "cpu")
        except (OSError, ValueError, KeyError, TypeError):
            pass
    model = settings.fluid_vulkan / FLUID_MODEL
    if ((settings.fluid_vulkan / "parakeet-server.exe").is_file()
            and model.is_file() and model.stat().st_size == MODEL_BYTES):
        yield Offer("stt", "fluid-speech-pro", "vulkan")


def _synthesis_offers(settings):
    factory = settings.synthesis
    root = settings.pocket
    library = VoiceLibrary(root)
    try:
        cuda_command(factory.cuda_runtime, python=factory.cuda_python)
        python_runtime = True
    except VoiceError:
        python_runtime = False
    recipes = library.recipes()
    for model in ("18m", "7m"):
        for preset in library.voices(model, recipes):
            voice = SynthesisSettings(model, preset)
            config, profile = library.resolve(voice, check_assets=False)
            weights = {"english.yaml": "model.safetensors", "cloning.yaml": "cloning.safetensors",
                       "english-7m.yaml": "model-7m.safetensors"}[config]
            if all((root / item).is_file() for item in (config, profile, weights, "tokenizer.model")):
                offer = tts_offer(voice, library)
                if offer.voice_version == "missing":
                    continue
                if (root / "voice-engine.exe").is_file():
                    yield offer
                if python_runtime:
                    yield Offer("tts", model, "cuda", preset, offer.voice_version)
    silencio = factory.silencio_directory
    if python_runtime and silencio and all((silencio / item).is_file() for item in (
            "config.yaml", "model.safetensors", "tokenizer.model", "silencio2/__init__.py")):
        for preset in library.voices("silencio2", recipes):
            if preset in SILENCIO_VOICES and not (silencio / "voices" / f"{preset}.wav").is_file():
                continue
            offer = tts_offer(SynthesisSettings("silencio2", preset), library)
            if offer.voice_version != "missing":
                yield offer
                yield Offer("tts", "silencio2", "cuda", preset, offer.voice_version)


def inventory(settings, decision_directory):
    result = set(_recognition_offers(settings)) | set(_synthesis_offers(settings))
    for backend, lookup, directory in (
        ("cpu", installation, decision_directory),
        ("vulkan", vulkan_installation, settings.local / VULKAN_DIRECTORY),
    ):
        try:
            lookup(directory)
            result.add(decision_offer(backend))
        except (OSError, VoiceError):
            pass
    return tuple(sorted(result, key=lambda row: (row.kind, row.model, row.backend, row.preset)))
