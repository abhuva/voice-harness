"""Operator session, completion, and decision commands for the Monitor socket."""

from dataclasses import asdict

from .completion import CompletionRequest, GenerationSettings
from .contracts import VoiceError
from .decisions import DEVICES, QUESTIONS
from .llm import LlmProfile
from .monitor_voice import route_snapshot, routed_choice
from .node_protocol import ModelChoice, Offer
from .presets import OutputSettings
from .session_profiles import ModelProfile
from .session_store import PromptProfile


HERMES_COMMANDS = {
    "hermes_send": ("send", True), "hermes_cancel": ("cancel", False),
    "hermes_check": ("check", False), "hermes_ack": ("acknowledge_run", False),
    "hermes_save": ("save", True), "hermes_test": ("test", False),
}


def session_page(app, ident=None, before=None):
    if before is not None and (type(before) is not int or before < 1):
        raise ValueError
    current = app.sessions.get(ident)
    limit = 50
    while True:
        rows, previous = app.sessions.transcript(current.id, limit=limit, before=before)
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
    return {"id": current.id, "messages": messages, "before": previous, "has_reply": bool(app.sessions.latest_reply(current.id))}


class OperatorService:
    def __init__(self, application, hermes):
        self.app = application
        self.hermes = hermes
        self.decision_tick = None
        self.scores = []

    def snapshot(self):
        app = self.app
        current = app.sessions.get()
        controls = app.controls()
        target = app.placement.routes["completion"]
        offers, notice = app.completion_models(target)
        default = app.completion_preferences.last.get(target)
        decision = app.decisions.settings
        results = app.decision_status(self.decision_tick)
        if results.rows is not None:
            self.scores = [asdict(row) for row in results.rows]
            self.decision_tick = results.tick
        return {
            "sessions": [{"id": row.id, "title": row.title} for row in app.sessions.list(limit=-1)],
            "session": {"id": current.id, "title": current.title, "label": current.config.label,
                        "provider": current.config.model.provider, "model_id": current.config.model_id,
                        "prompt_id": current.config.prompt_id, "page": session_page(app, current.id),
                        "operation": app.operation_status, "controls": asdict(controls),
                        "startup_error": app.startup_error,
                        "mic": app.mic_levels, "speaker": app.speaker_levels},
            "models": {ident: asdict(profile) for ident, profile in app.sessions.models().items()},
            "cloud_defaults": ModelProfile.with_api(LlmProfile()).settings,
            "prompts": {ident: asdict(profile) for ident, profile in app.sessions.prompts().items()},
            "playback": asdict(app.output),
            "completion": {"target": target, "label": dict(app.completion_routes()).get(target, target),
                           "notice": notice or app.completion_preferences.error, "default": asdict(default) if default else None,
                           "models": [{"offer": asdict(offer), "generation": asdict(app.completion_preferences.for_model(target, offer))}
                                      for offer in offers],
                           "result": app.completion_live, "recent": app.completion_recent},
            "decision": {"enabled": decision.enabled, "backend": decision.backend, "directory": decision.directory,
                         "questions": decision.questions, "defaults": QUESTIONS, "devices": DEVICES,
                         "route": route_snapshot(app, "decision", app.routed_model("decision")),
                         "status": results.status, "busy": results.busy, "error": results.error,
                         "scores": self.scores if decision.enabled else []},
            "hermes": self.hermes.snapshot(),
        }

    def dispatch(self, command, argument):
        app = self.app
        if command in HERMES_COMMANDS:
            method, accepts_arg = HERMES_COMMANDS[command]
            getattr(self.hermes, method)(*((argument,) if accepts_arg else ()))
            return None
        if command == "hermes_page":
            return self.hermes.page(argument)
        match command:
            case "session_page":
                return {"page": session_page(app, argument["id"], argument.get("before"))}
            case "session_select":
                app.select_session(argument)
            case "session_configure":
                app.configure_session(**argument)
            case "session_send":
                app.send_session_text(argument["id"], argument["text"])
            case "session_play":
                if not app.play_session_reply(argument):
                    raise VoiceError(app.operation_status.get("stage") or "Could not play the saved reply.")
            case "session_call":
                if not app.start_call(session_id=argument):
                    raise VoiceError(app.operation_status.get("stage") or "Could not start the call.")
            case "session_stop":
                if not isinstance(argument, str) or not app.stop(expected_job=argument):
                    raise VoiceError("The selected operation has already ended.")
            case "acknowledge_delivery":
                app.acknowledge_delivery()
            case "save_model_profile":
                return {"profile_id": app.save_model_profile(ModelProfile(**argument["profile"]), argument.get("id"))}
            case "save_prompt_profile":
                return {"prompt_id": app.save_prompt_profile(PromptProfile(**argument["profile"]), argument.get("id"))}
            case "tune_playback" | "save_playback":
                output = OutputSettings(**argument).validate()
                if command == "save_playback":
                    app.save_output(output)
                else:
                    app.tune_output(output)
            case "completion_settings" | "completion_start":
                target = argument["target"]
                if target != app.placement.routes["completion"]:
                    raise VoiceError("The completion destination changed. Review the current route.")
                offer = Offer(**argument["offer"])
                generation = GenerationSettings(**argument["generation"])
                if command == "completion_settings":
                    app.save_completion_settings(target, offer, generation)
                else:
                    request = CompletionRequest(argument["prompt"], argument["system"], generation)
                    if type(argument["include_history"]) is not bool:
                        raise ValueError
                    app.start_completion(target, offer, request, include_history=argument["include_history"])
            case "completion_stop":
                app.stop_completion()
            case "completion_clear":
                app.clear_completion()
            case "decision_save":
                route = app.routed_model("decision")
                if argument["target"] != (route.target if route else None) or type(argument["enabled"]) is not bool:
                    raise VoiceError("The Jevos destination changed. Review the current route.")
                choice = argument["choice"]
                if not isinstance(argument["questions"], list) or not all(isinstance(line, str) for line in argument["questions"]):
                    raise ValueError
                app.save_decisions(argument["enabled"], argument["directory"], tuple(argument["questions"]),
                                   argument["backend"], routed_choice(choice, ModelChoice.decode) if choice else None)
            case "decision_worker_read" | "decision_worker_save":
                choice = ModelChoice.decode(argument["choice"]) if command == "decision_worker_save" else None
                revision = argument["revision"] if choice else None
                if choice and (type(revision) is not int or revision < 0):
                    raise ValueError
                if not app.worker_model_settings("decision", argument["target"], revision, choice):
                    raise VoiceError(app.operation_status.get("stage") or "Could not read the Jevos worker settings.")
            case _:
                raise ValueError
        return None

    def close(self):
        self.hermes.close()
