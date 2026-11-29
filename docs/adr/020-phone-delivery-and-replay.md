---
kind: decision
scope: voice-harness
status: accepted
reviewed: 2026-11-29
---

# ADR-020 Phone turn recovery and replay

## Context

An uncertain provider send ended the shared call and its saved claim blocked
future starts. Marc asked to keep the existing phone client usable during
provider failures and to replay replies from the live transcript.

## Decision

We made delivery claims per turn. At most one claim can be sending at a time.
A confirmed delivery or definite rejection clears its own claim, and an
unconfirmed claim stays available for desktop reconciliation. The phone can
continue after an exchange failure and start a fresh turn after it settles.
Phone-only startup serves the current call without loading provider history.

The handset playback sink keeps a bounded in-memory copy of each completed
reply's PCM. The handset requests it by message ID using a key scoped to its
active paired call. Replay pauses the phone's hands-free microphone.

## Alternatives considered

Clearing uncertain claims on error would lose the operator's reconciliation
record. Keeping the single global claim would leave the phone blocked. Synthesizing
again would use model capacity and could produce audio different from the reply
the operator heard. The bounded cache replays the original handset stream.

## Consequences

Phone and desktop still share the foreground slot. Desktop calls retain their
delivery review gate. Replay is available for recent complete handset clips
while the paired call is active. The phone fixture covers failed turns followed
by a successful turn on one socket and checks replay against the original PCM.
Handset acceptance remains a separate check.

Related [ADR-012](012-phone-audio.md).
