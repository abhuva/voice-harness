"""Host-owned voice settings and operations for the Monitor client."""

from dataclasses import asdict, replace

from .contracts import CallInput, VoiceError
from .node_protocol import ModelChoice, TtsChoice
from .presets import Recipe, SynthesisSettings, TTS_MODELS
from .recognizer import STT_MODELS
from .settings import WORKER_DEFAULT


VOICE_JOBS = {"Recording import", "Voice cloning", "Voice preview", "Worker TTS settings", "Worker SST settings"}


def voice_snapshot(app):
    recipes = app.library.recipes()
    return {
        "editable": not app.controls().busy and not app.closing,
        "operation": app.operation_status,
        "sst": {"saved": asdict(app.call_input), "strict_memory": app.strict_memory, "models": STT_MODELS,
                "route": route_snapshot(app, "stt", app.routed_model("stt"))},
        "tts": {"saved": asdict(app.voice), "models": TTS_MODELS,
                "voices": {model: app.library.voices(model, recipes) for model in TTS_MODELS},
                "route": route_snapshot(app, "tts", app.routed_tts())},
        "cloning": {"recordings": app.library.recordings(),
                    "recipes": {key: asdict(recipe) for key, recipe in recipes.items()}},
    }


def route_snapshot(app, kind, route):
    if route is None:
        return None
    update = app.worker_voice_defaults.get((kind, route.target))
    if route.defaults is not None and update is not None and update.revision >= route.defaults.revision:
        route = replace(route, defaults=update)
    return asdict(route)


def routed_choice(choice, decode):
    return choice if choice == WORKER_DEFAULT else decode(choice)


def synthesis(app, argument):
    route = app.routed_tts()
    if route is None:
        if argument["target"] is not None:
            raise VoiceError("The TTS route changed. Review the current selection.")
        voice = SynthesisSettings(**argument["choice"])
        app.library.resolve(voice, check_assets=False)
        return voice
    if argument["target"] != route.target:
        raise VoiceError("The TTS route changed. Review the current selection.")
    voice = routed_choice(argument["choice"], TtsChoice.decode)
    offer = route.defaults.choice.offer if voice == WORKER_DEFAULT and route.defaults else getattr(voice, "offer", None)
    if not any(item.choice.offer == offer for item in route.voices):
        raise VoiceError("Choose a TTS voice currently available on this route.")
    return voice


def dispatch_voice(app, command, argument):
    if command == "stop_voice":
        if app.operation_status.get("id") != argument or app.operation_status.get("label") not in VOICE_JOBS:
            raise VoiceError("The selected voice operation has already ended.")
        if not app.stop(expected_job=argument):
            raise VoiceError("The selected voice operation has already ended.")
        return
    if app.controls().busy or app.closing:
        raise VoiceError("Wait for the current harness operation to finish.")

    match command:
        case "save_sst":
            route = app.routed_model("stt")
            if argument["target"] != (route.target if route else None):
                raise VoiceError("The SST route changed. Review the current selection.")
            if type(argument["strict_memory"]) is not bool:
                raise ValueError
            choice = argument["choice"]
            app.save_sst(CallInput(**argument["call"]), argument["strict_memory"],
                         routed_choice(choice, ModelChoice.decode) if route else None)
            return
        case "save_tts":
            app.save_tts(synthesis(app, argument))
            return
        case "preview_voice":
            if not isinstance(argument["text"], str):
                raise ValueError
            accepted = app.start_preview(synthesis(app, argument), argument["text"])
        case "import_recordings":
            if not isinstance(argument, list) or not all(isinstance(path, str) for path in argument):
                raise ValueError
            accepted = app.start_import(argument)
        case "clone_voice":
            accepted = app.start_clone(Recipe(**argument))
        case "read_worker_sst":
            accepted = app.worker_model_settings("stt", argument["target"])
        case "save_worker_sst":
            if type(argument["revision"]) is not int or argument["revision"] < 0:
                raise ValueError
            accepted = app.worker_model_settings("stt", argument["target"], argument["revision"],
                                                 ModelChoice.decode(argument["choice"]))
        case "read_worker_tts":
            accepted = app.reload_worker_tts(argument["target"])
        case "save_worker_tts":
            if type(argument["revision"]) is not int or argument["revision"] < 0:
                raise ValueError
            accepted = app.save_worker_tts(argument["target"], argument["revision"], TtsChoice.decode(argument["choice"]))
        case _:
            raise ValueError
    if not accepted:
        raise VoiceError(app.operation_status.get("stage") or "The harness could not start voice work.")
