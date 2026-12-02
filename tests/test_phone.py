from contextlib import nullcontext
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread
from types import SimpleNamespace
from uuid import uuid4
import asyncio
import unittest

import numpy as np

from voice_harness.call import run_call
from voice_harness.contracts import CallInput, DeliveryConfirmed, MicrophoneDropout, ReplyCompleted, ReplyFailed, ReplyText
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
    from voice_harness.phone_server import PhoneGateway, authenticated_login


ORIGIN = "http://127.0.0.1:8768"
TAILNET_ORIGIN = "https://host.fixture.ts.net"
IDENTITY = {"Tailscale-User-Login": "operator@example.invalid"}


class PhoneCaptureTests(unittest.TestCase):
    def test_hands_free_accepts_spaced_losses_but_discards_a_burst(self):
        voice = np.full(FRAME_SAMPLES, 4000, dtype="<i2").tobytes()
        silence = bytes(len(voice))
        for gaps, accepted in (({20: 4, 140: 4, 259: 4, 273: 4}, True),
                               ({20: 11}, False), ({20: 4, 40: 4, 70: 4}, False)):
            with self.subTest(gaps=gaps):
                audio = PhoneAudio("rtc")
                mic = audio.microphone(lambda *_: None)
                stop = Event()
                blocks = []

                def capture():
                    return mic.capture(CallInput(finish=0.25), stop, lambda *_: None,
                                       lambda block, _: blocks.append(block),
                                       speech_started=lambda _: None, reply_pending=lambda: False)

                with mic.open():
                    for index in range(275):
                        frame = voice if index < 250 else silence
                        self.assertTrue(audio.feed((frame, index * FRAME_SECONDS, gaps.get(index, 0))))
                    audio.feed(None)
                    if accepted:
                        self.assertTrue(capture())
                        self.assertEqual(np.count_nonzero(np.concatenate(blocks)), 250 * FRAME_SAMPLES)
                    else:
                        with self.assertRaises(MicrophoneDropout):
                            capture()
                        audio.discard_buffered()
                        blocks.clear()
                        for index in range(85):
                            frame = voice if 30 <= index < 60 else silence
                            missing = 2 if index in (10, 20) else 0
                            audio.feed((frame, index * FRAME_SECONDS, missing))
                        audio.feed(None)
                        self.assertTrue(capture())
                        self.assertEqual(np.count_nonzero(np.concatenate(blocks)), 30 * FRAME_SAMPLES)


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
        self.gateway = PhoneGateway(ORIGIN, None, self.run_fixture, lambda audio: audio.disconnect())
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
        speaker = SynthesizedSpeech(synth, (self.receiver or phone).playback(preferences, meter))
        provider = SimpleNamespace(send=self.send)
        mic = phone.microphone(meter)
        recognizer = SimpleNamespace(transcribe=lambda _: self.recognized)

        def call():
            try:
                run_call(mic, lambda *_: nullcontext(recognizer), speaker, provider, self.state,
                         CallInput(finish=0.25), stop, phone.say, phone.message, lambda: None,
                         continue_after_failure=True, record_reply=phone.record_reply,
                         minimum_words=3 if phone.mode == "rtc" else 0,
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
