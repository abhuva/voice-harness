---
kind: decision
scope: voice-harness
status: accepted
reviewed: 2026-12-04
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
selection, and volume setting. Replay carries no microphone track or text
send command.

The shared native WebRTC sender adds 6 dB of baseline signal gain and applies
the handset volume setting. A frame peak limiter leaves headroom before
encoding. The host keeps the original processed PCM in memory and applies the
current handset level when sending it.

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
timing and gain tests.

Related [ADR-020 Phone turn recovery and replay](020-phone-delivery-and-replay.md)
and [ADR-046 Android call service](046-android-call-service.md).
