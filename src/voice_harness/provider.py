"""Bounded Kindroid API operations owned by the job thread."""

import codecs
from dataclasses import dataclass
from datetime import timezone
from email.utils import parsedate_to_datetime
from hashlib import sha256
import json
import time

from .contracts import DeliveryConfirmed, ReplyCompleted, ReplyFailed, ReplyText, VoiceError


BASE = "https://api.kindroid.ai/v1/"
ERROR_MARKERS = ("<<ERROR>>", "<<HTTP_ERROR>>")
HISTORY_SPACING = 15
HISTORY_LOOKBACK_HOURS = 24


def stream_reply(manager, key, kin_id, message, stop, *, on_submit=None):
    payload = {"ai_id": kin_id, "message": message, "stream": True}
    packets = post_packets(manager, BASE + "send-message", key, payload, stop, on_submit=on_submit,
                           rejection=lambda status: PostRejected(
                               status, f"Kindroid returned HTTP {status}."))
    try:
        yield from decode_reply(packets, stop)
    finally:
        packets.close()


class PostRejected(VoiceError):
    def __init__(self, status, message=None):
        self.status = status
        self.retry_after = ""
        super().__init__(message or f"The reply endpoint returned HTTP {status}.")

    @property
    def not_sent(self):
        return self.status in (400, 401, 402, 403, 404, 413, 422, 429)


def post_packets(manager, endpoint, key, payload, stop, *, on_submit=None, service="Kindroid", rejection=PostRejected):
    """A cancellable POST with a non-rewindable request body."""
    from PyQt6.QtCore import QEventLoop, QIODevice, QTimer, QUrl
    from PyQt6.QtNetwork import QNetworkReply, QNetworkRequest

    if stop.is_set():
        return

    class OneShotUpload(QIODevice):
        # Qt can try to replay an upload after a disconnect. Give it no way
        # to rewind the body once the server may have received the message.
        def __init__(self, data):
            super().__init__()
            self.remaining = data
            self.open(QIODevice.OpenModeFlag.ReadOnly)

        def isSequential(self):
            return True

        def bytesAvailable(self):
            return len(self.remaining) + super().bytesAvailable()

        def readData(self, size):
            block, self.remaining = self.remaining[:size], self.remaining[size:]
            return block

        def reset(self):
            return False

        def seek(self, position):
            return False

    data = json.dumps(payload).encode()
    upload = OneShotUpload(data)
    request = QNetworkRequest(QUrl(endpoint))
    if key:
        request.setRawHeader(b"Authorization", b"Bearer " + key.encode("ascii"))
    request.setRawHeader(b"Content-Type", b"application/json")
    request.setHeader(QNetworkRequest.KnownHeaders.ContentLengthHeader, len(data))
    request.setAttribute(QNetworkRequest.Attribute.DoNotBufferUploadDataAttribute, True)
    request.setAttribute(QNetworkRequest.Attribute.RedirectPolicyAttribute,
                         QNetworkRequest.RedirectPolicy.ManualRedirectPolicy)
    request.setTransferTimeout(180_000)
    if on_submit is not None:
        on_submit(time.monotonic())
    response = manager.post(request, upload)
    upload.setParent(response)
    response.setReadBufferSize(65536)
    loop = QEventLoop()
    response.readyRead.connect(loop.quit)
    response.finished.connect(loop.quit)
    tick = QTimer()
    tick.timeout.connect(loop.quit)
    tick.start(75)

    deadline = time.monotonic() + 180

    def packets():
        while not stop.is_set():
            if time.monotonic() >= deadline:
                raise VoiceError(f"The {service} reply timed out. Check the conversation.")
            status = response.attribute(QNetworkRequest.Attribute.HttpStatusCodeAttribute)
            if status is not None and status != 200:
                error = rejection(status)
                if status == 429 and isinstance(error, PostRejected):
                    error.retry_after = bytes(response.rawHeader(b"Retry-After")).decode("ascii", errors="ignore")
                raise error
            if response.bytesAvailable() and status == 200:
                yield bytes(response.readAll())
            elif response.isFinished():
                if response.error() != QNetworkReply.NetworkError.NoError:
                    raise VoiceError(f"Delivery is uncertain. Check the {service} conversation before calling again.")
                return
            else:
                loop.exec()
    try:
        yield from packets()
    finally:
        tick.stop()
        if not response.isFinished():
            response.abort()
        response.deleteLater()


def decode_reply(packets, stop):
    decoder = codecs.getincrementaldecoder("utf-8")()
    held = ""
    started = False
    size = 0
    try:
        for packet in packets:
            size += len(packet)
            if size > 512 * 1024:
                raise VoiceError("Kindroid reply exceeded the display limit. Check the conversation.")
            text = held + decoder.decode(packet)
            if not started:
                text = text.lstrip()
            errors = [pos for marker in ERROR_MARKERS if (pos := text.find(marker)) >= 0]
            if errors:
                if prefix := text[:min(errors)]:
                    yield prefix
                raise VoiceError("Kindroid interrupted the reply. Check delivery before calling again.")
            keep = max((n for marker in ERROR_MARKERS for n in range(1, len(marker))
                        if text.endswith(marker[:n])), default=0)
            held = text[-keep:] if keep else ""
            safe = text[:-keep] if keep else text
            if safe:
                started = True
                yield safe
        if stop.is_set():
            return
        held += decoder.decode(b"", final=True)
        if held:
            yield held
        elif not started:
            raise VoiceError("Kindroid returned no reply. Check delivery before calling again.")
    except UnicodeError:
        raise VoiceError("Kindroid interrupted the reply. Check delivery before calling again.") from None


@dataclass(frozen=True)
class HistoryMessage:
    id: str
    timestamp: int
    speaker: str
    source: str
    body: str


@dataclass(frozen=True)
class HistoryPage:
    messages: tuple[HistoryMessage, ...]
    through: int
    more: bool = False


def history_rows(payload, start_after):
    messages = payload["messages"]
    if not isinstance(messages, list) or len(messages) > 100:
        raise ValueError
    rows = {}
    through = start_after
    for item in messages:
        timestamp = item.get("timestamp")
        if type(timestamp) is not int or not start_after < timestamp < 2**63:
            continue
        through = max(through, timestamp)
        ident = item.get("id")
        body = item.get("message")
        if not isinstance(body, str) or not body.strip():
            continue
        body.encode("utf-8")
        role = item.get("sender_type") or item.get("sender")
        speaker = {"user": "Marc", "ai": "Hannah"}.get(role, "Unknown speaker")
        if speaker == "Marc" and body.lstrip().startswith("[CODEX]:"):
            speaker = "Codex"
        source = {"api": "API", "kindroid_text": "TK", "voice_call": "VK"}.get(item.get("source"), "?")
        if item.get("type") == "call_message" or item.get("voice_call_message_id"):
            source = "VK"
        if not isinstance(ident, str) or not ident:
            fingerprint = json.dumps([timestamp, speaker, source, body]).encode("ascii")
            ident = "fallback:" + sha256(fingerprint).hexdigest()
        ident.encode("utf-8")
        rows.setdefault(ident, HistoryMessage(ident, timestamp, speaker, source, body))
    pagination = payload.get("pagination", {})
    more = bool(pagination.get("hasMore"))
    cursor = pagination.get("lastTimestamp")
    if type(cursor) is int and through <= cursor < 2**63:
        through = cursor
    if more and through == start_after:
        raise ValueError
    return HistoryPage(tuple(sorted(rows.values(), key=lambda row: row.timestamp)), through, more)


def retry_delay(value):
    value = value.strip()
    try:
        if value.isdigit():
            return max(1, float(int(value)))
        date = parsedate_to_datetime(value)
        if date.tzinfo is None:
            date = date.replace(tzinfo=timezone.utc)
        return max(1, date.timestamp() - time.time())
    except (ValueError, TypeError, OverflowError):
        return 3600


def read_history(get, key, kin_id, guard, stop, *, after=None):
    """Read one page after the saved timestamp, initially looking back 24 hours."""
    import requests

    def defer(seconds):
        tmp = guard.with_suffix(".tmp")
        tmp.write_text(str(time.time() + seconds), encoding="ascii")
        tmp.replace(guard)

    try:
        if stop.is_set():
            return None
        if guard.exists() and float(guard.read_text(encoding="ascii")) > time.time():
            raise VoiceError("History read deferred by the request spacing or provider cooldown.")
        start_after = after if after is not None else int((time.time() - HISTORY_LOOKBACK_HOURS * 3600) * 1000)
        defer(HISTORY_SPACING)
        with get(BASE + "get-chat-messages",
                 params={"ai_id": kin_id, "limit": 100, "start_after_timestamp": start_after},
                 headers={"Authorization": "Bearer " + key}, allow_redirects=False,
                 timeout=(8, 15), stream=True) as response:
            if response.status_code == 429:
                # Retry-After can specify a shorter wait than local spacing.
                defer(max(HISTORY_SPACING, retry_delay(response.headers.get("Retry-After", ""))))
            if response.status_code != 200:
                raise VoiceError(f"History unavailable · Kindroid HTTP {response.status_code}.")
            body = bytearray()
            for chunk in response.iter_content(16384):
                if stop.is_set():
                    return None
                body.extend(chunk)
                if len(body) > 4 * 1024 * 1024:
                    raise VoiceError("History page exceeded the display limit.")
            return history_rows(json.loads(body), start_after)
    except (OSError, ValueError, TypeError, KeyError, AttributeError, requests.RequestException):
        raise VoiceError("Could not load the Kindroid history page.") from None


def reply_events(chunks, stop, *, on_first_text=None, on_rejected=lambda _: None):
    """Translate Kindroid's first valid text into its delivery acknowledgment."""
    confirmed = False
    try:
        for text in chunks:
            if not confirmed:
                if on_first_text is not None:
                    on_first_text()
                confirmed = True
                yield DeliveryConfirmed()
            yield ReplyText(text)
        if not stop.is_set():
            yield ReplyCompleted()
    except PostRejected as exc:
        on_rejected(exc)
        yield ReplyFailed(str(exc), "confirmed" if confirmed else "not_sent" if exc.not_sent else "uncertain")
    except VoiceError as exc:
        yield ReplyFailed(str(exc), "confirmed" if confirmed else "uncertain")
    finally:
        chunks.close()


class KindroidClient:
    def __init__(self, key, kin, *, cooldown=None):
        from PyQt6.QtNetwork import QNetworkAccessManager

        self.key = key
        self.kin = kin
        self.manager = QNetworkAccessManager()
        self.cooldown = cooldown if cooldown is not None else {}

    def send(self, request, stop):
        if self.cooldown.get(self.kin, 0) > time.monotonic():
            def deferred():
                yield ReplyFailed("Kindroid is rate limited. Wait before speaking again.", "not_sent")
            return deferred()

        def remember(rejection):
            if rejection.status == 429:
                delay = max(HISTORY_SPACING, retry_delay(rejection.retry_after))
                self.cooldown[self.kin] = time.monotonic() + delay

        chunks = stream_reply(self.manager, self.key, self.kin, request.text, stop,
                              on_submit=request.on_submit)
        return reply_events(chunks, stop, on_first_text=request.on_first_text, on_rejected=remember)

    def history(self, guard, stop, *, after=None):
        import requests

        with requests.Session() as http:
            http.trust_env = False
            return read_history(http.get, self.key, self.kin, guard, stop, after=after)
