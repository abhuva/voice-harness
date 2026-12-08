"""Private handset access to saved conversations and typed turns."""

import json
import re
from sqlite3 import Error as StateError

from aiohttp import web

from .contracts import VoiceError


def session_id(value):
    return isinstance(value, str) and re.fullmatch("[a-f0-9]{32}", value) is not None


def reply(body, *, status=200):
    return web.json_response(body, status=status, headers={"Cache-Control": "no-store"},
                             dumps=lambda value: json.dumps(value, ensure_ascii=False))


class PhoneChat:
    def __init__(self, application, authorize, saved_replies):
        self.application = application
        self.authorize = authorize
        self.saved_replies = saved_replies
        # A typed turn occupies the single foreground slot. Only its initiating login
        # may cancel it from the phone; desktop controls retain their existing scope.
        self.owner = None

    def register(self, router):
        router.add_get("/mobile/v1/sessions", self.sessions)
        router.add_get("/mobile/v1/session/{id}", self.view)
        router.add_get("/mobile/v1/session/{id}/submissions/{request_id}", self.submission)
        router.add_post("/mobile/v1/session/{id}/submissions/{request_id}", self.send)
        router.add_post("/mobile/v1/session/{id}/send", self.send)
        router.add_post("/mobile/v1/session/{id}/stop", self.stop)

    def scope(self, request):
        login = self.authorize(request)
        ident = request.match_info["id"]
        if not session_id(ident):
            raise web.HTTPNotFound()
        return login, ident

    async def sessions(self, request):
        self.authorize(request)
        try:
            return reply({"items": self.application.phone_sessions()})
        except VoiceError as exc:
            return reply({"error": str(exc)}, status=409)

    async def view(self, request):
        login, ident = self.scope(request)
        before = request.query.get("before")
        if before is not None and (not re.fullmatch("-?[1-9][0-9]{0,18}", before) or abs(int(before)) >= 2**63):
            raise web.HTTPBadRequest()
        try:
            state = self.application.phone_session_view(ident, int(before) if before else None)
            job = state.pop("job")
            state["stop_job"] = job if state["busy"] and job and self.owner == (login, ident, job) else None
            state["replay_available"] = bool(self.saved_replies.get((login, ident, state.pop("reply_id", None))))
            return reply(state)
        except VoiceError as exc:
            return reply({"error": str(exc)}, status=409)
        except StateError:
            return reply({"error": "Could not read the laptop’s conversation."}, status=503)

    def last_reply_audio(self, login, ident):
        reply_id = self.application.sessions.latest_reply_id(ident)
        return self.saved_replies.get((login, ident, reply_id))

    async def submission(self, request):
        login, ident = self.scope(request)
        request_id = request.match_info["request_id"]
        if not session_id(request_id):
            raise web.HTTPNotFound()
        try:
            return reply({"receipt": self.application.phone_submission(login or "", ident, request_id)})
        except StateError:
            return reply({"error": "Could not read the laptop’s submission receipt."}, status=503)

    async def send(self, request):
        login, ident = self.scope(request)
        data = await self.read_body(request)
        text = data.get("text")
        request_id = request.match_info.get("request_id")
        if request_id is not None and not session_id(request_id):
            raise web.HTTPBadRequest()
        if not isinstance(text, str) or not text.strip():
            return reply({"error": "Enter a message to send."}, status=400)
        try:
            text.encode("utf-8")
        except UnicodeEncodeError:
            return reply({"error": "The message contains invalid text."}, status=400)
        try:
            if request_id is not None:
                receipt = self.application.send_session_text(ident, text, phone_submission=(login or "", request_id))
                if receipt["job"] is not None:
                    self.owner = login, ident, receipt["job"]
                return reply({"job": receipt["job"], "receipt": receipt}, status=202)
            job = self.application.send_session_text(ident, text)
            self.owner = login, ident, job
            return reply({"job": job}, status=202)
        except VoiceError as exc:
            return reply({"error": str(exc)}, status=409)
        except StateError:
            return reply({"error": "The laptop could not record the request. Check the conversation before sending again."},
                         status=503)

    async def stop(self, request):
        login, ident = self.scope(request)
        data = await self.read_body(request)
        job = data.get("job")
        if not isinstance(job, str) or self.owner != (login, ident, job):
            raise web.HTTPNotFound()
        if not self.application.stop(expected_job=job):
            return reply({"error": "The selected reply has already ended."}, status=409)
        self.owner = None
        return reply({}, status=202)

    @staticmethod
    async def read_body(request):
        if request.content_type != "application/json":
            raise web.HTTPUnsupportedMediaType()
        try:
            data = await request.json()
        except (ValueError, RecursionError):
            raise web.HTTPBadRequest() from None
        if not isinstance(data, dict):
            raise web.HTTPBadRequest()
        return data
