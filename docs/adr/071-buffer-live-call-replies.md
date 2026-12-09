---
kind: decision
scope: voice-harness
status: accepted
reviewed: 2026-12-09
---

# ADR-071 Buffer playable audio for live call replies

## Context

On 2026-12-09 Marc reported stuttering in live Android replies. The host
started playback with the first rendered segment and started synthesizing
the next segment at the same time. A delayed segment could leave the
output queue empty. A synthetic WebRTC check reproduced the resulting
silence between otherwise continuous clips. The saved reply cache contained
the two rendered clips back-to-back. Marc also heard artifacts in saved
reply playback.

## Decision

We let the speech worker render independently into a bounded host PCM
queue. Live calls target 0.8 seconds of playable audio before the first
segment and 0.5 seconds after the queue runs dry. Both targets use the
current playback speed. A complete reply can drain its remaining audio
at any duration. The producer waits at eight queued segments or three
seconds of source audio. A complete segment can cross the duration
threshold so playback keeps the existing segment boundaries.

The queue follows the same cancellation as synthesis and playback.
The host can drop queued PCM when the operator interrupts. Output adapters
retain their own device queues, and saved replay uses the cached PCM
described in [ADR-047](047-android-reply-playout.md).

## Alternatives considered

Rendering an entire reply before playback would avoid synthesis gaps at
the cost of waiting through all provider text and synthesis. Increasing
device queues would move more audio past the host's interruption boundary.
Counting segments would let a short opening phrase trigger playback with
little time for the next segment to arrive.

## Consequences

Short opening phrases can wait for more audio. A long provider or synthesis
delay can still cause a pause. The refill target limits repeated stops
and starts when audio arrives in small bursts. Artifacts in a cached
replay can arise downstream of synthesis and need separate diagnosis.
The [verification guide](../operations.md#verification) records fixture
and Android device acceptance separately.
