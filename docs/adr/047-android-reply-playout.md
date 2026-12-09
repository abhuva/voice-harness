---
kind: decision
scope: voice-harness
status: accepted
reviewed: 2026-12-10
---

# ADR-047 Share Android reply playback between calls and replay

## Context

On 2026-12-04 Marc reported quiet Android calls and loud, crackling replay.
Android calls already used the Windows speech synthesis and output processing
route with WebRTC. Last-reply playback ran a second synthesis job and sent
20 ms PCM frames to an Android media player through a separately paced
WebSocket. On Office PC, that sender delivered 3.18 seconds of prefilled
synthetic audio in 4.95 seconds.

## Decision

We kept the Windows synthesis and output processing used in calls. The host
retains recent rendered PCM by private Tailscale login, saved session, and
reply ID. Android **Play last reply** resolves the last saved reply and
opens a receive-only WebRTC connection to play its cached audio. Calls and
replay use the same WebRTC sender, Android communication output, speaker
selection, and Android call volume. Replay carries no microphone track or text
send command.

The first version applied a handset volume setting with 6 dB of baseline gain
and a per-frame peak limiter. On 2026-12-09 Marc confirmed that the gain
distorted playback and asked to remove it. The sender now supplies the
processed PCM directly to WebRTC, and the handset uses Android call volume.
Older clients can still connect and play replies with the updated host.

## Alternatives considered

We considered correcting WebSocket pacing and buffering a full WAV on the
phone. Both could improve replay continuity. Each would still require
matching Android media playback and WebRTC call routing, and regenerating
audio from saved text could change the result. Shared WebRTC playback also
allows call and replay volume changes to use the same control.

## Consequences

Replay is available while the original audio remains in the host's bounded
cache. A different login, an older or typed reply with no clip, cache eviction,
and a host restart can make original audio unavailable. Android 1.2 or newer
supports receive-only replay. Existing browser in-call replay remains scoped
to its active call. S22 loudness is checked separately from synthetic fixture
timing and PCM preservation tests.

Related [ADR-020 Phone turn recovery and replay](020-phone-delivery-and-replay.md)
and [ADR-046 Android call service](046-android-call-service.md).
