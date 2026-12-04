"""Private HTTPS-proxied phone controls and push-to-talk audio."""

import asyncio
from concurrent.futures import Future
from hmac import compare_digest
from ipaddress import ip_address
import json
from pathlib import Path
from queue import Empty
from sqlite3 import Error as StateError
import struct
from threading import Lock, Thread

from aiohttp import WSMsgType, web

from .contracts import VoiceError
from .phone_audio import OUTPUT_RATE, PhoneAudio, SavedPhoneReplies
from .phone_chat import PhoneChat, session_id as valid_session_id
from .phone_rtc import PhonePeer
from .receiver import PlaybackReceiver, receiver_id
from .windows_services import tailscale_proxy


ASSETS = Path(__file__).with_name("phone_web")
FILES = {"/": ("index.html", "text/html"), "/phone.css": ("phone.css", "text/css"),
         "/phone.js": ("phone.js", "text/javascript"), "/capture.js": ("capture.js", "text/javascript"),
         "/listen": ("listen.html", "text/html"), "/listen.js": ("listen.js", "text/javascript"),
         "/pcm.js": ("pcm.js", "text/javascript")}
MAX_SOCKETS = 8


def action(message):
    if message.type == WSMsgType.TEXT:
        try:
            payload = json.loads(message.data)
            if isinstance(payload, dict):
                return payload
        except (ValueError, RecursionError):
            pass
    return {}


def valid_volume(value):
    return type(value) is int and 0 <= value <= 200


def client_address(request):
    forwarded = request.headers.get("X-Forwarded-For", "").rsplit(",", 1)[-1].strip()
    try:
        return str(ip_address(forwarded or request.remote or ""))
    except ValueError:
        return None


def authenticated_login(request, origin, verify_proxy=tailscale_proxy):
    if request.remote != "127.0.0.1":
        raise web.HTTPForbidden()
    logins = request.headers.getall("Tailscale-User-Login", [])
    if origin.startswith("https://"):
        transport = request.transport
        if (len(logins) != 1 or not logins[0].strip() or transport is None or
                not verify_proxy(transport.get_extra_info("peername"), transport.get_extra_info("sockname"))):
            raise web.HTTPForbidden()
        return logins[0].strip()
    if logins or any(name in request.headers for name in ("Forwarded", "X-Forwarded-For")):
        raise web.HTTPForbidden()
    return None


class PhoneGateway:
    def __init__(self, origin, ice_address, start_call, stop_call, *, sessions=None, application=None,
                 verify_proxy=tailscale_proxy):
        self.origin = origin
        self.verify_proxy = verify_proxy
        self.ice_address = ice_address
        self.start_call, self.stop_call = start_call, stop_call
        self.sessions = sessions
        self.saved_replies = SavedPhoneReplies()
        self.chat = PhoneChat(application, self.authorize, self.saved_replies) if application is not None else None
        self.active = None
        self.active_login = None
        self.sockets = set()
        self._receivers = {}
        self._receivers_lock = Lock()

    def receivers(self):
        with self._receivers_lock:
            return tuple(self._receivers.values())

    def receiver(self, ident):
        with self._receivers_lock:
            return self._receivers.get(ident)

    def app(self):
        app = web.Application(client_max_size=64 * 1024)
        for path in FILES:
            app.router.add_get(path, self.asset)
        app.router.add_get("/session", self.handle)
        app.router.add_get("/replay/{id}", self.replay)
        if self.chat is not None:
            self.chat.register(app.router)
        app.on_shutdown.append(self.shutdown)
        return app

    async def asset(self, request):
        asset, content_type = FILES[request.path]
        socket_origin = self.origin.replace("http", "ws", 1)
        return web.Response(body=(ASSETS / asset).read_bytes(), content_type=content_type, headers={
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
            "Referrer-Policy": "no-referrer",
            "Content-Security-Policy": ("default-src 'none'; script-src 'self'; style-src 'self'; "
                                        f"worker-src 'self'; media-src 'self' blob:; connect-src 'self' {socket_origin}; "
                                        "base-uri 'none'; frame-ancestors 'none'; form-action 'none'"),
        })

    async def shutdown(self, _app):
        await asyncio.gather(*(socket.close(code=1001) for socket in tuple(self.sockets)))

    async def replay(self, request):
        login = authenticated_login(request, self.origin, self.verify_proxy)
        audio = self.active
        auth = request.headers.get("Authorization", "").encode("utf-8")
        if (audio is None or login != self.active_login or audio.closed.is_set() or audio.finished.is_set()
                or not compare_digest(auth, ("Bearer " + audio.replay_key).encode("ascii"))):
            raise web.HTTPForbidden()
        clip = audio.replay(request.match_info["id"])
        if clip is None:
            raise web.HTTPNotFound()
        header = struct.pack("<4sI4s4sIHHIIHH4sI", b"RIFF", len(clip) + 36, b"WAVE", b"fmt ",
                             16, 1, 1, OUTPUT_RATE, OUTPUT_RATE * 2, 2, 16, b"data", len(clip))
        return web.Response(body=header + clip, content_type="audio/wav", headers={"Cache-Control": "no-store"})

    def authorize(self, request):
        if request.headers.get("Origin") != self.origin:
            raise web.HTTPForbidden()
        return authenticated_login(request, self.origin, self.verify_proxy)

    async def handle(self, request):
        login = self.authorize(request)
        if len(self.sockets) >= MAX_SOCKETS:
            raise web.HTTPServiceUnavailable()
        socket = web.WebSocketResponse(heartbeat=12, max_msg_size=64 * 1024, compress=False)
        self.sockets.add(socket)
        audio = peer = updates = None
        started = False
        try:
            await socket.prepare(request)
            connect = action(await socket.receive(timeout=8))
            if connect.get("type") == "receiver":
                await self.listen(socket, connect, client_address(request))
                return socket
            if connect.get("type") == "sessions" and self.sessions is not None:
                await socket.send_json({"type": "sessions", "items": self.sessions()})
                return socket
            playing = connect.get("type") == "play_reply" and self.chat is not None
            if not playing and connect.get("type") != "call":
                return socket
            session_id = connect.get("session")
            if (session_id is not None or playing) and (self.sessions is None or not valid_session_id(session_id)):
                raise VoiceError("Choose one of the laptop’s saved sessions.")
            mode = "rtc" if playing else connect.get("mode")
            if mode not in ("ptt", "rtc"):
                raise VoiceError("Choose push-to-talk or WebRTC.")
            if self.active is not None:
                raise VoiceError("Another phone call is already active.")
            volume = connect.get("reply_volume")
            if volume is not None and not valid_volume(volume):
                raise VoiceError("Choose a reply volume from 0% to 200%.")
            clip = None
            if playing:
                if not isinstance(connect.get("offer"), str):
                    raise VoiceError("Update Hannah to play the original reply.")
                clip = self.chat.last_reply_audio(login, session_id)
                if clip is None:
                    raise VoiceError("The original audio for this reply is no longer available.")
                if volume is None:
                    volume = 100
            retain = None
            if not playing:
                def retain(call_session, ident, data):
                    self.saved_replies.save((login, call_session, ident), data)
            audio = PhoneAudio(mode, client_address(request), retain_reply=retain)
            self.active, self.active_login = audio, login
            if mode == "rtc":
                offer = connect.get("offer")
                if not isinstance(offer, str):
                    raise VoiceError("The phone did not send a WebRTC audio offer.")
                peer = PhonePeer(audio, self.ice_address, clip=clip, volume=volume)
                answer = await asyncio.wait_for(peer.answer(offer), timeout=8)
                await socket.send_json({"type": "answer", "sdp": answer})
                await asyncio.wait_for(peer.connected.wait(), timeout=12)
                if audio.closed.is_set() or socket.closed:
                    raise VoiceError("The WebRTC audio connection closed.")
            updates = asyncio.create_task(self.send_updates(socket, audio, stream_pcm=mode != "rtc"))
            if playing:
                audio.say("Playing original reply")
            else:
                if session_id is None:
                    self.start_call(audio)
                else:
                    self.start_call(audio, session_id=session_id)
                started = True
            async for message in socket:
                if mode == "ptt" and message.type == WSMsgType.BINARY:
                    if not (0 < len(message.data) <= 640 and len(message.data) % 2 == 0):
                        raise VoiceError("The phone sent an invalid audio frame.")
                    if not audio.feed(message.data):
                        break
                    continue
                data = action(message)
                command = data.get("type")
                if command == "hangup":
                    break
                if command == "reply_volume" and peer is not None and peer.reply.volume is not None:
                    volume = data.get("percent")
                    if valid_volume(volume):
                        peer.reply.volume = volume
                if mode == "ptt" and command in ("press", "release", "cancel"):
                    if not audio.feed(command):
                        break
        except asyncio.TimeoutError:
            if not socket.closed:
                text = ("WebRTC audio timed out. Check the laptop’s Tailscale address and UDP connectivity."
                        if peer is not None else "Phone connection timed out.")
                await socket.send_json({"type": "ended", "text": text})
        except VoiceError as exc:
            if not socket.closed:
                await socket.send_json({"type": "ended", "text": str(exc)})
        except StateError:
            if not socket.closed:
                await socket.send_json({"type": "ended", "text": "Could not read the laptop’s conversation."})
        except (ConnectionError, asyncio.CancelledError):
            pass
        finally:
            if audio is not None:
                audio.disconnect()
            if started and not audio.finished.is_set():
                self.stop_call(audio)
            if updates is not None:
                updates.cancel()
                await asyncio.gather(updates, return_exceptions=True)
            if peer is not None:
                await peer.close()
            if self.active is audio:
                self.active = None
                self.active_login = None
            self.sockets.discard(socket)
            if socket.prepared:
                await socket.close()
        return socket

    async def listen(self, socket, connect, address):
        ident = receiver_id(connect.get("id"))
        name = connect.get("name")
        if not ident or not isinstance(name, str) or not 1 <= len(name.strip()) <= 48 or not name.isprintable():
            raise VoiceError("Enter a device name of 1 to 48 characters.")
        receiver = PlaybackReceiver(ident, name.strip(), address)
        with self._receivers_lock:
            if ident in self._receivers:
                raise VoiceError("This playback receiver is already connected.")
            self._receivers[ident] = receiver
        updates = None
        try:
            await socket.send_json({"type": "ready"})
            updates = asyncio.create_task(self.send_updates(socket, receiver, stream_pcm=True))
            async for message in socket:
                if action(message).get("type") == "hangup":
                    break
        finally:
            receiver.disconnect()
            with self._receivers_lock:
                del self._receivers[ident]
            if updates is not None:
                updates.cancel()
                await asyncio.gather(updates, return_exceptions=True)

    async def send_updates(self, socket, audio, *, stream_pcm):
        clock = asyncio.get_running_loop().time
        next_audio = clock()
        try:
            while not socket.closed:
                while audio.events:
                    event = audio.events.popleft()
                    await socket.send_json(event)
                    if event["type"] == "ended":
                        await socket.close()
                        return
                if audio.closed.is_set():
                    await socket.close()
                    return
                if stream_pcm and clock() >= next_audio:
                    try:
                        frame = audio.output.get_nowait()
                    except Empty:
                        pass
                    else:
                        await socket.send_bytes(frame)
                        next_audio = clock() + 0.02
                await asyncio.sleep(0.005)
        except ConnectionError:
            await socket.close()


class PhoneServer:
    def __init__(self, port, origin, ice_address, start_call, stop_call, *, sessions=None, application=None):
        self.gateway = PhoneGateway(origin, ice_address, start_call, stop_call, sessions=sessions,
                                    application=application)
        self.port = port
        self.ready = Future()
        self.thread = Thread(target=self._run, name="phone-server", daemon=True)

    def start(self):
        self.thread.start()
        try:
            self.ready.result(timeout=5)
        except (OSError, TimeoutError):
            raise VoiceError("Could not start the local phone server. Check the port and restart.") from None

    def _run(self):
        try:
            asyncio.run(self._serve())
        except Exception as exc:
            if not self.ready.done():
                self.ready.set_exception(exc)

    async def _serve(self):
        self.loop = asyncio.get_running_loop()
        self.stopped = asyncio.Event()
        runner = web.AppRunner(self.gateway.app(), access_log=None, shutdown_timeout=2)
        await runner.setup()
        try:
            await web.TCPSite(runner, "127.0.0.1", self.port).start()
            self.ready.set_result(None)
            await self.stopped.wait()
        finally:
            await runner.cleanup()

    def close(self):
        if self.ready.done() and self.ready.exception() is None and self.thread.is_alive():
            self.loop.call_soon_threadsafe(self.stopped.set)
            self.thread.join(timeout=4)
