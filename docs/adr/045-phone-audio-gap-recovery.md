---
kind: decision
scope: windows-voice
status: accepted
reviewed: 2026-12-03
---

# ADR-045 Continue hands-free phone dictation after audio loss

[ADR-060](060-shared-hands-free-turns.md) extends this recovery policy to Windows.

## Context

Bursts of WebRTC packet loss discarded the current draft and made the handset
wait for a full pause before accepting speech again. Marc asked to preserve
recognized speech and resume capture as soon as the connection delivers audio.

## Decision

Hands-free capture fills brief gaps within its existing loss limit. A larger
gap ends the current decode phrase and resets the finish pause timer. The
recognizer keeps a confirmed draft and marks the gap with `[...]`. The next
available frames are part of the same turn. Before confirmation, words from
opposite sides of a gap cannot combine to meet the three-word minimum.
The handset displays a waiting status during a stalled microphone stream.

We considered ending the draft at the gap and submitting what had already
been recognized. That would send while the operator may still be speaking.
Discarding the draft preserves a stricter audio completeness rule but loses
recognized speech and makes the operator repeat it. Marking the gap preserves
the available words and makes the missing audio visible.

## Consequences

A turn can contain a visible gap. Missing audio never satisfies the finish
pause. Hangup and connection closure still cancel an unfinished turn. The
offline fixture checks the finish pause, the three-word minimum across a gap,
and the audio-wait indicator. Handset acceptance uses the private phone link
and a disposable conversation.

Related [ADR-012](012-phone-audio.md) and [ADR-044](044-desktop-turn-confirmation.md).
