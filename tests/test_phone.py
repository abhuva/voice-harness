from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread
from time import sleep
from types import SimpleNamespace
from uuid import uuid4
import asyncio
import unittest
from unittest.mock import patch

import numpy as np

from voice_harness.call import run_call
from voice_harness.contracts import CallInput, DeliveryConfirmed, ReplyCompleted, ReplyFailed, ReplyText, VoiceError
from voice_harness.dictation import capture_turn
from voice_harness.echo import FRAME_SAMPLES, FRAME_SECONDS
from voice_harness.phone_audio import OUTPUT_RATE, PhoneAudio
from voice_harness.speaker import SynthesizedSpeech
from voice_harness.state import State
from voice_harness.synthesis import PCM


PHONE_MODULES = all(find_spec(name) for name in ("aiohttp", "aiortc"))
if PHONE_MODULES:
    from aiohttp import ClientSession, WSServerHandshakeError, WSMsgType, web
    from aiohttp.test_utils import TestServer
    from aiortc import RTCConfiguration, RTCPeerConnection, RTCSessionDescription
    from aiortc.sdp import SessionDescription

    from voice_harness.phone_rtc import ReplyTrack, local_ipv4
    from voice_harness.phone_chat import PhoneChat
    from voice_harness.phone_server import PhoneGateway, authenticated_login


ORIGIN = "http://127.0.0.1:8768"
TAILNET_ORIGIN = "https://host.fixture.ts.net"
IDENTITY = {"Tailscale-User-Login": "operator@example.invalid"}


class PhoneCaptureTests(unittest.TestCase):
    def test_hands_free_preserves_received_audio_across_loss(self):
        voice = np.full(FRAME_SAMPLES, 4000, dtype="<i2").tobytes()
        silence = bytes(len(voice))
        for gaps, breaks in (({20: 4, 140: 4, 259: 4, 273: 4}, 0),
                             ({20: 11}, 1), ({20: 4, 40: 4, 70: 4}, 1)):
            with self.subTest(gaps=gaps):
                audio = PhoneAudio("rtc")
                mic = audio.microphone(lambda *_: None)
                stop = Event()
                blocks = []

                def capture():
                    return mic.capture(CallInput(finish=0.25), stop, lambda *_: None,
                                       lambda block, _, **__: blocks.append(block),
                                       speech_started=lambda _: None, reply_pending=lambda: False)

                with mic.open():
                    for index in range(275):
                        frame = voice if index < 250 else silence
                        self.assertTrue(audio.feed((frame, index * FRAME_SECONDS, gaps.get(index, 0))))
                    audio.feed(None)
                    self.assertTrue(capture())
                    self.assertEqual(sum(block is None for block in blocks), breaks)
                    self.assertEqual(sum(np.count_nonzero(block) for block in blocks if block is not None),
                                     250 * FRAME_SAMPLES)

    def test_gap_preserves_confirmed_draft_and_requires_a_new_finish_pause(self):
        for first, last, pause, expected in (
                ("Include both sides", "second half", 90, "Include both sides [...] second half"),
                ("Include both sides", "", 59, ""),
                ("Include both sides", "", 90, "Include both sides [...]"),
                ("Two words", "two more", 90, ""),
                ("Two words", "Start over now", 90, "Start over now")):
            with self.subTest(first=first, last=last, pause=pause):
                audio = PhoneAudio("rtc")
                mic = audio.microphone(lambda *_: None)
                drafts = []
                gap_shown = Event()
                stop = Event()

                def draft(text):
                    drafts.append(text)
                    if text.endswith("[...]"):
                        gap_shown.set()

                def transcribe(block):
                    levels = set(np.unique(block)) - {0}
                    self.assertIn(levels, (set(), {4000}, {5000}))
                    return first if 4000 in levels else last if 5000 in levels else ""

                recognizer = SimpleNamespace(transcribe=transcribe)
                before_gap = [4000] * 30 + [0] * 20
                after_gap = ([5000] * 30 if last else []) + [0] * pause
                receive_frame = audio.read

                def paced_read(token):
                    sleep(0.001)
                    return receive_frame(token)

                with mic.open(), patch.object(audio, "read", side_effect=paced_read), ThreadPoolExecutor(1) as pool:
                    for index, level in enumerate(before_gap + after_gap):
                        frame = np.full(FRAME_SAMPLES, level, dtype="<i2").tobytes()
                        audio.feed((frame, index * FRAME_SECONDS, 65 if index == len(before_gap) else 0))
                    capture = pool.submit(capture_turn, mic, lambda *_: nullcontext(recognizer),
                                          CallInput(chunk=0.1, finish=0.6), stop, lambda *_: None, draft,
                                          capture_started=lambda: None, speech_started=lambda: None,
                                          reply_pending=lambda: False, hands_free=True)
                    try:
                        if pause < 60:
                            self.assertTrue(gap_shown.wait(2))
                            self.assertFalse(capture.done())
                        if not expected:
                            audio.feed(None)
                        self.assertEqual(capture.result(2), expected)
                    finally:
                        stop.set()
                if first == "Include both sides":
                    self.assertIn("Include both sides [...]", drafts)

    def test_waiting_for_audio_is_reported_once_and_clears_on_resume(self):
        audio = PhoneAudio("rtc")
        waiting = Event()
        stop = Event()

        def publish(kind, **values):
            audio.events.append({"type": kind, **values})
            if kind == "mic_stream" and values["waiting"]:
                waiting.set()

        with (audio.open(), patch.object(audio, "event", side_effect=publish),
              patch("voice_harness.phone_audio.MIC_STALL_SECONDS", 0.05), ThreadPoolExecutor(1) as pool):
            read = pool.submit(audio.read, stop)
            try:
                self.assertTrue(waiting.wait(2))
                self.assertFalse(read.done())
                audio.feed((bytes(2 * FRAME_SAMPLES), 0.0, 0))
                self.assertIsNotNone(read.result(2))
            finally:
                stop.set()
        self.assertEqual([event["waiting"] for event in audio.events if event["type"] == "mic_stream"],
                         [True, False])


@unittest.skipUnless(PHONE_MODULES, "requires scripts/setup-phone.ps1")
class PhoneTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.calls = []
        self.sent = []
        self.recognized = "Fixture words"
        self.errors = []
        self.receiver = None
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.state = State(Path(self.temp.name))
        self.gateway = PhoneGateway(ORIGIN, None, self.run_fixture, lambda audio: audio.disconnect(),
                                    verify_proxy=lambda *_: True)
        self.server = TestServer(self.gateway.app())
        await self.server.start_server()
        self.addAsyncCleanup(self.server.close)
        self.client = ClientSession()
        self.addAsyncCleanup(self.client.close)

    def run_fixture(self, phone):
        stop = Event()
        phone.bind_call(stop)
        if self.receiver is not None:
            self.receiver.bind_call(stop)
        meter = lambda *_: None
        preferences = SimpleNamespace(speed=1.0, bass=0, mid=0, treble=0)
        synth = SimpleNamespace(render=lambda *_: PCM(OUTPUT_RATE, tone(OUTPUT_RATE, 10).tobytes()))
        speaker = SynthesizedSpeech(synth, (self.receiver or phone).playback(preferences, meter), buffered_reply=True)
        provider = SimpleNamespace(send=self.send)
        mic = phone.microphone(meter)
        def recognize(*_):
            spoken = False

            def transcribe(samples):
                nonlocal spoken
                if spoken or np.max(np.abs(samples.astype(np.int32))) <= 100:
                    return ""
                spoken = True
                return self.recognized

            return nullcontext(SimpleNamespace(transcribe=transcribe))

        def call():
            try:
                run_call(mic, recognize, speaker, provider, self.state,
                         CallInput(finish=0.25), stop, phone.say, phone.message, lambda: None,
                         continue_after_failure=True, record_reply=phone.record_reply,
                         hands_free=phone.mode == "rtc",
                         issue=lambda label, text: phone.event("issue", label=label, text=text))
            except Exception as exc:
                self.errors.append(exc)
            finally:
                phone.finish("Fixture ended.")

        thread = Thread(target=call, name="fixture-phone-call")
        self.calls.append((phone, thread))
        thread.start()
        self.addAsyncCleanup(self.join_call, phone, thread)

    async def join_call(self, phone, thread):
        phone.disconnect()
        await asyncio.to_thread(thread.join, 3)
        self.assertFalse(thread.is_alive())
        self.assertEqual(self.errors, [])

    def send(self, request, _stop):
        self.sent.append(request.text)
        yield DeliveryConfirmed()
        yield ReplyText("A local fixture reply.")
        yield ReplyCompleted()

    async def connect(self, mode, **data):
        headers = IDENTITY if self.gateway.origin == TAILNET_ORIGIN else {}
        ws = await self.client.ws_connect(self.server.make_url("/session"), origin=self.gateway.origin, headers=headers)
        self.addAsyncCleanup(ws.close)
        await ws.send_json({"type": "call", "mode": mode, **data})
        return ws

    async def until(self, ws, kind):
        async with asyncio.timeout(7):
            while (message := await ws.receive()).type == WSMsgType.TEXT:
                body = message.json()
                if body["type"] == kind:
                    return body
                if body["type"] == "ended":
                    self.fail(body["text"])
        self.fail(message)

    async def test_loopback_requires_direct_access_and_the_configured_origin(self):
        async with self.client.get(self.server.make_url("/")) as page:
            self.assertEqual(page.status, 200)
            self.assertIn("Hands-free", await page.text())
            self.assertNotIn('id="code"', await page.text())
        with self.assertRaises(WSServerHandshakeError) as exc:
            await self.client.ws_connect(self.server.make_url("/session"), origin="https://example.invalid")
        self.assertEqual(exc.exception.status, 403)
        for headers in (IDENTITY, {"X-Forwarded-For": "100.64.1.9"}, {"Forwarded": "for=100.64.1.9"}):
            with self.assertRaises(WSServerHandshakeError) as exc:
                await self.client.ws_connect(self.server.make_url("/session"), origin=ORIGIN, headers=headers)
            self.assertEqual(exc.exception.status, 403)
        self.assertEqual(self.calls, [])
        first = await self.connect("ptt")
        await self.until(first, "ready")
        second = await self.connect("ptt")
        refused = await second.receive_json(timeout=3)
        self.assertIn("already active", refused["text"])
        self.assertEqual(len(self.calls), 1)

    async def test_https_requires_one_identity_from_the_local_proxy(self):
        self.gateway.origin = TAILNET_ORIGIN
        with self.assertRaises(web.HTTPForbidden):
            authenticated_login(SimpleNamespace(remote="100.64.1.9", headers=IDENTITY), TAILNET_ORIGIN)
        for headers in ({}, {"Tailscale-User-Login": " "}, [*IDENTITY.items(), *IDENTITY.items()]):
            with self.assertRaises(WSServerHandshakeError) as exc:
                await self.client.ws_connect(self.server.make_url("/session"), origin=TAILNET_ORIGIN, headers=headers)
            self.assertEqual(exc.exception.status, 403)
        self.gateway.verify_proxy = lambda *_: False
        with self.assertRaises(WSServerHandshakeError) as exc:
            await self.client.ws_connect(self.server.make_url("/session"), origin=TAILNET_ORIGIN, headers=IDENTITY)
        self.assertEqual(exc.exception.status, 403)
        self.gateway.verify_proxy = lambda *_: True
        socket = await self.connect("ptt")
        await self.until(socket, "ready")

    async def test_saved_sessions_require_identity_and_select_the_voice_conversation(self):
        self.gateway.origin = TAILNET_ORIGIN
        ident = "4cf51edb27ff4ae9a72fc700105d947b"
        rows = [{"id": ident, "title": "<b>Synthetic session</b>"}]
        selected = []
        self.gateway.sessions = lambda: rows

        def start(phone, *, session_id=None):
            selected.append(session_id)
            phone.finish("Fixture ended.")

        self.gateway.start_call = start
        with self.assertRaises(WSServerHandshakeError) as exc:
            await self.client.ws_connect(self.server.make_url("/session"), origin=TAILNET_ORIGIN)
        self.assertEqual(exc.exception.status, 403)
        async with self.client.ws_connect(self.server.make_url("/session"), origin=TAILNET_ORIGIN,
                                          headers=IDENTITY) as socket:
            await socket.send_json({"type": "sessions"})
            self.assertEqual(await socket.receive_json(timeout=3), {"type": "sessions", "items": rows})
        call = await self.connect("ptt", session=ident)
        async with asyncio.timeout(3):
            while (await call.receive_json())["type"] != "ended":
                pass
        self.assertEqual(selected, [ident])

    async def test_mobile_chat_scopes_paging_send_and_stop_to_the_private_gateway(self):
        ident, other = uuid4().hex, uuid4().hex
        job = uuid4().hex
        sent = []
        stopped = []
        pages = []
        row = {"id": ident, "title": "Synthetic conversation"}

        def view(session, before):
            pages.append((session, before))
            return {"page": {"id": session, "messages": [], "before": None},
                    "busy": bool(sent and not stopped), "job": job, "stage": "Waiting for fixture"}

        def send(session, text, *, phone_submission=None):
            if phone_submission is not None:
                authenticated, _ = phone_submission
                self.assertEqual(authenticated, IDENTITY["Tailscale-User-Login"])
                self.assertEqual(text, "Protected fixture")
                return {"turn": "fixture-turn", "job": job, "status": "pending", "confirmed": False}
            if sent and not stopped:
                raise VoiceError("Laptop is busy.")
            sent.append((session, text))
            return job

        def stop(*, expected_job):
            stopped.append(expected_job)
            return True

        def submission(login, session, request_id):
            self.assertEqual(session, ident)
            self.assertEqual(request_id, "a" * 32)
            if login == IDENTITY["Tailscale-User-Login"]:
                return {"turn": "fixture-turn", "status": "complete", "confirmed": True, "job": None}
            return None

        application = SimpleNamespace(phone_sessions=lambda: [row], phone_session_view=view,
                                      send_session_text=send, stop=stop, phone_submission=submission)
        gateway = PhoneGateway(TAILNET_ORIGIN, None, self.run_fixture, stop,
                               sessions=application.phone_sessions, application=application, verify_proxy=lambda *_: True)
        server = TestServer(gateway.app())
        await server.start_server()
        self.addAsyncCleanup(server.close)
        headers = {"Origin": TAILNET_ORIGIN, **IDENTITY}
        urls = {key: server.make_url(path) for key, path in {
            "sessions": "/mobile/v1/sessions", "view": f"/mobile/v1/session/{ident}",
            "send": f"/mobile/v1/session/{ident}/send", "stop": f"/mobile/v1/session/{ident}/stop",
            "wrong_stop": f"/mobile/v1/session/{other}/stop",
        }.items()}

        async with self.client.get(urls["sessions"], headers=headers) as response:
            self.assertEqual(response.headers["Cache-Control"], "no-store")
            self.assertEqual(await response.json(), {"items": [row]})
        for denied in (IDENTITY, {"Origin": TAILNET_ORIGIN}, {**headers, "Origin": "https://other.invalid"}):
            async with self.client.post(urls["send"], headers=denied, json={"text": "No authority"}) as response:
                self.assertEqual(response.status, 403)
        for cursor in ("0", "abc", str(2**63), str(-(2**63))):
            async with self.client.get(urls["view"], headers=headers, params={"before": cursor}) as response:
                self.assertEqual(response.status, 400)
        async with self.client.get(urls["view"], headers=headers, params={"before": "5"}) as response:
            self.assertEqual(response.status, 200)
            self.assertIsNone((await response.json())["stop_job"])
        async with self.client.get(urls["view"], headers=headers, params={"before": "-1"}) as response:
            self.assertEqual(response.status, 200)
        self.assertEqual(pages, [(ident, 5), (ident, -1)])
        async with self.client.post(urls["send"], headers=headers, json={"text": "\udc00"}) as response:
            self.assertEqual(response.status, 400)
        async with self.client.post(urls["send"], headers=headers, json={"text": "Fixture <b>text</b>"}) as response:
            self.assertEqual(response.status, 202)
            self.assertEqual(await response.json(), {"job": job})
        async with self.client.post(urls["send"], headers=headers, json={"text": "Duplicate"}) as response:
            self.assertEqual(response.status, 409)
        self.assertEqual(sent, [(ident, "Fixture <b>text</b>")])

        other_login = {**headers, "Tailscale-User-Login": "other@example.invalid"}
        async with self.client.get(urls["view"], headers=other_login) as response:
            self.assertIsNone((await response.json())["stop_job"])
        async with self.client.get(urls["view"], headers=headers) as response:
            self.assertEqual((await response.json())["stop_job"], job)
        for url, scope, token in ((urls["wrong_stop"], headers, job), (urls["stop"], other_login, job),
                                  (urls["stop"], headers, uuid4().hex)):
            async with self.client.post(url, headers=scope, json={"job": token}) as response:
                self.assertEqual(response.status, 404)
        self.assertEqual(stopped, [])
        async with self.client.post(urls["stop"], headers=headers, json={"job": job}) as response:
            self.assertEqual(response.status, 202)
        self.assertEqual(stopped, [job])
        receipt_url = server.make_url(f"/mobile/v1/session/{ident}/submissions/" + "a" * 32)
        async with self.client.post(receipt_url, headers=headers, json={"text": "Protected fixture"}) as response:
            self.assertEqual(response.status, 202)
            self.assertEqual((await response.json())["receipt"]["turn"], "fixture-turn")
        async with self.client.get(receipt_url, headers=headers) as response:
            self.assertEqual(response.status, 200)
            self.assertTrue((await response.json())["receipt"]["confirmed"])
        async with self.client.get(receipt_url, headers=other_login) as response:
            self.assertIsNone((await response.json())["receipt"])

    async def test_native_call_and_replay_use_the_same_peak_limited_level(self):
        samples = np.resize(np.array([3000, -3000], dtype="<i2"), 480)
        frame = samples.tobytes()
        audio = PhoneAudio("rtc")
        audio.output.put_nowait(frame)
        call = ReplyTrack(audio, volume=100)
        replay = ReplyTrack(PhoneAudio("rtc"), clip=frame, volume=100)
        live_samples = (await call.recv()).to_ndarray().ravel()
        replay_samples = (await replay.recv()).to_ndarray().ravel()
        np.testing.assert_array_equal(live_samples, replay_samples)
        np.testing.assert_array_equal(replay_samples, samples * 2)
        peaks = np.resize(np.array([28000, -28000], dtype="<i2"), 480)
        replay.volume = 200
        out = np.frombuffer(replay._scale(peaks.tobytes()), dtype="<i2")
        self.assertEqual((int(out.max()), int(out.min())), (29000, -29000))
        replay.volume = 0
        self.assertFalse(any(replay._scale(frame)))

    async def test_mobile_replays_scoped_original_audio_over_receive_only_webrtc(self):
        self.gateway.origin = TAILNET_ORIGIN
        ident = uuid4().hex
        reply_ids = {ident: uuid4().hex, None: uuid4().hex}
        reply_id = reply_ids[None]
        self.gateway.sessions = lambda: [{"id": ident, "title": "Fixture"}]
        clip = (tone(OUTPUT_RATE, 35) * 32767).astype("<i2").tobytes()
        application = SimpleNamespace(sessions=SimpleNamespace(
            latest_reply_id=lambda selected: reply_id if selected == ident else None))
        self.gateway.chat = PhoneChat(application, self.gateway.authorize, self.gateway.saved_replies)

        def capture_fixture(phone, *, session_id=None):
            phone.bind_call(Event(), session_id=ident)
            phone.save_replay(reply_ids[session_id], clip)
            phone.finish("Fixture call ended.")

        self.gateway.start_call = capture_fixture
        for selected, saved_reply in reply_ids.items():
            with self.subTest(session=selected):
                call = await self.connect("ptt", session=selected)
                async with asyncio.timeout(4):
                    while (await call.receive_json())["type"] != "ended":
                        pass
                await call.close()
                key = (IDENTITY["Tailscale-User-Login"], ident, saved_reply)
                self.assertEqual(self.gateway.saved_replies.get(key), clip)

        client = RTCPeerConnection(RTCConfiguration(iceServers=[]))
        self.addAsyncCleanup(client.close)
        incoming = asyncio.Queue()
        client.on("track", incoming.put_nowait)
        client.addTransceiver("audio", direction="recvonly")
        await client.setLocalDescription(await client.createOffer())
        offered, = SessionDescription.parse(client.localDescription.sdp).media
        self.gateway.ice_address = next(item.ip for item in offered.ice_candidates if local_ipv4(item.ip))
        denied = {**IDENTITY, "Tailscale-User-Login": "another@example.invalid"}
        request = {"type": "play_reply", "session": ident, "offer": client.localDescription.sdp, "reply_volume": 100}
        url = self.server.make_url("/session")
        async with self.client.ws_connect(url, origin=TAILNET_ORIGIN, headers=denied) as socket:
            await socket.send_json(request)
            result = await socket.receive_json(timeout=3)
            self.assertEqual(result["type"], "ended")
            self.assertIn("no longer available", result["text"])
        async with self.client.ws_connect(url, origin=TAILNET_ORIGIN, headers=IDENTITY) as socket:
            await socket.send_json(request)
            answer = await self.until(socket, "answer")
            media, = SessionDescription.parse(answer["sdp"]).media
            self.assertEqual(media.direction, "sendonly")
            await client.setRemoteDescription(RTCSessionDescription(answer["sdp"], "answer"))
            self.assertEqual((await self.until(socket, "status"))["text"], "Playing original reply")
            reply = await asyncio.wait_for(incoming.get(), timeout=3)
            async with asyncio.timeout(5):
                while np.max(np.abs((await reply.recv()).to_ndarray().astype(np.int32))) < 3000:
                    pass
            self.assertEqual((await socket.receive_json(timeout=4))["text"], "Reply playback finished.")
        self.assertEqual(self.sent, [])

    async def test_push_to_talk_sends_on_release_and_streams_reply(self):
        self.gateway.origin = TAILNET_ORIGIN
        ws = await self.connect("ptt")
        ready = await self.until(ws, "ready")
        await ws.send_json({"type": "press"})
        frame = (tone(16_000, 1) * 32767).astype("<i2").tobytes()
        for _ in range(20):
            await ws.send_bytes(frame)
        await asyncio.sleep(0.1)
        self.assertEqual(self.sent, [])
        await ws.send_json({"type": "release"})
        async with asyncio.timeout(7):
            while (packet := await ws.receive()).type == WSMsgType.TEXT:
                self.assertNotEqual(packet.json()["type"], "ended", packet.data)
        self.assertEqual(packet.type, WSMsgType.BINARY)
        self.assertEqual(len(packet.data), 960)
        self.assertTrue(any(packet.data))
        self.assertEqual(self.sent, ["Fixture words"])
        async with asyncio.timeout(5):
            while True:
                event = await ws.receive()
                if event.type == WSMsgType.TEXT and event.json()["type"] == "replay_available":
                    replay_url = self.server.make_url("/replay/" + event.json()["id"])
                    break
        token = {"Authorization": "Bearer " + ready["replay_key"]}
        for denied in (IDENTITY, token, {**token, "Tailscale-User-Login": "other@example.invalid"}):
            async with self.client.get(replay_url, headers=denied) as response:
                self.assertEqual(response.status, 403)
        headers = {**token, **IDENTITY}
        async with self.client.get(replay_url, headers=headers) as response:
            self.assertEqual(response.status, 200)
            self.assertEqual(response.content_type, "audio/wav")
            self.assertEqual(response.headers["Cache-Control"], "no-store")
            replay = await response.read()
            self.assertEqual(replay[:4], b"RIFF")
            self.assertEqual(replay[44:1004], packet.data)
        self.assertEqual(self.sent, ["Fixture words"])
        await ws.close()
        await self.join_call(*self.calls[0])
        self.assertIsNone(self.state.pending_delivery())
        async with self.client.get(replay_url, headers=headers) as response:
            self.assertEqual(response.status, 403)

    async def test_failed_turns_leave_phone_connected_and_do_not_resend(self):
        successful = self.send

        def reply(request, stop):
            if len(self.sent) < 2:
                delivery = "not_sent" if not self.sent else "uncertain"
                self.sent.append(request.text)
                yield ReplyFailed("Fixture delivery failure.", delivery)
            else:
                yield from successful(request, stop)

        self.send = reply
        ws = await self.connect("ptt")
        await self.until(ws, "ready")

        async def speak():
            await ws.send_json({"type": "press"})
            frame = (tone(16_000, 1) * 32767).astype("<i2").tobytes()
            for _ in range(20):
                await ws.send_bytes(frame)
            await ws.send_json({"type": "release"})

        await speak()
        self.assertEqual((await self.until(ws, "issue"))["label"], "Not sent")
        self.assertIsNone(self.state.pending_delivery())
        await speak()
        self.assertEqual((await self.until(ws, "issue"))["label"], "Delivery unconfirmed")
        pending = self.state.pending_delivery()
        self.assertIsNotNone(pending)
        await speak()
        async with asyncio.timeout(5):
            while (packet := await ws.receive()).type == WSMsgType.TEXT:
                self.assertNotEqual(packet.json()["type"], "ended")
        self.assertEqual(packet.type, WSMsgType.BINARY)
        self.assertEqual(len(self.sent), 3)
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.state.pending_delivery(), pending)

    async def test_laptop_can_end_the_phone_session(self):
        socket = await self.connect("ptt")
        await self.until(socket, "ready")
        phone, thread = self.calls[0]
        phone.call_stop.set()
        ended = await self.until(socket, "ended")
        self.assertEqual(ended["text"], "Fixture ended.")
        self.assertIn((await socket.receive(timeout=3)).type, (WSMsgType.CLOSE, WSMsgType.CLOSED))
        await self.join_call(phone, thread)

    async def test_authenticated_receiver_gets_reply_pcm_and_stops_call_on_disconnect(self):
        self.gateway.origin = TAILNET_ORIGIN
        ident = str(uuid4())
        url = self.server.make_url("/session")
        request = {"type": "receiver", "id": ident, "name": "Laptop"}
        with self.assertRaises(WSServerHandshakeError) as exc:
            await self.client.ws_connect(url, origin=TAILNET_ORIGIN)
        self.assertEqual(exc.exception.status, 403)
        self.assertEqual(self.gateway.receivers(), ())

        async with self.client.ws_connect(url, origin=TAILNET_ORIGIN,
                                          headers={**IDENTITY, "X-Forwarded-For": "192.0.2.8, 100.64.1.9"}) as receiver:
            await receiver.send_json(request)
            await self.until(receiver, "ready")
            self.receiver = self.gateway.receiver(ident)
            self.assertEqual(self.receiver.address, "100.64.1.9")
            phone = await self.connect("ptt")
            await self.until(phone, "ready")
            await phone.send_json({"type": "press"})
            frame = (tone(16_000, 1) * 32767).astype("<i2").tobytes()
            for _ in range(20):
                await phone.send_bytes(frame)
            await phone.send_json({"type": "release"})
            pcm = await receiver.receive(timeout=7)
            self.assertEqual(pcm.type, WSMsgType.BINARY)
            self.assertEqual(len(pcm.data), 960)
            self.assertTrue(any(pcm.data))
            self.assertEqual(self.sent, ["Fixture words"])
            self.assertTrue(self.calls[0][0].output.empty())
            await receiver.close()
        await self.until(phone, "ended")
        self.assertTrue(self.receiver.closed.is_set())
        self.assertEqual(self.gateway.receivers(), ())

    async def test_webrtc_sends_microphone_and_receives_synthesized_audio(self):
        client = RTCPeerConnection(RTCConfiguration(iceServers=[]))
        self.addAsyncCleanup(client.close)
        microphone = PhoneAudio("rtc")
        incoming = asyncio.Queue()
        client.on("track", incoming.put_nowait)
        client.addTrack(ReplyTrack(microphone))
        await client.setLocalDescription(await client.createOffer())
        local, = SessionDescription.parse(client.localDescription.sdp).media
        self.gateway.ice_address = next(candidate.ip for candidate in local.ice_candidates if local_ipv4(candidate.ip))
        ws = await self.connect("rtc", offer=client.localDescription.sdp)
        answer = await self.until(ws, "answer")
        remote, = SessionDescription.parse(answer["sdp"]).media
        self.assertEqual({candidate.ip for candidate in remote.ice_candidates}, {self.gateway.ice_address})
        await client.setRemoteDescription(RTCSessionDescription(answer["sdp"], "answer"))
        await self.until(ws, "ready")
        reply = await asyncio.wait_for(incoming.get(), timeout=4)
        samples = (tone(OUTPUT_RATE, 1) * 32767).astype("<i2").tobytes()

        async def speak():
            for _ in range(24):
                microphone.output.put_nowait(samples)
                await asyncio.sleep(0.018)

        await speak()
        async with asyncio.timeout(7):
            while not (await self.until(ws, "status"))["text"].startswith("Listening · checking"):
                pass
            while (await self.until(ws, "status"))["text"] != "Listening · waiting for speech":
                pass
        self.assertEqual(self.sent, [])
        self.recognized = "Three fixture words"
        await speak()
        async with asyncio.timeout(7):
            while frame := await reply.recv():
                if np.max(np.abs(frame.to_ndarray().astype(np.int32))) > 100:
                    break
        self.assertEqual(self.sent, ["Three fixture words"])
        await ws.close()
        await self.join_call(*self.calls[0])


def tone(rate, packets):
    return (0.35 * np.sin(2 * np.pi * 450 * np.arange(rate * packets // 50) / rate)).astype("<f4")
