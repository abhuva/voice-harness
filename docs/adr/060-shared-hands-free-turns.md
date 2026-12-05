---
kind: decision
scope: voice-harness
status: accepted
reviewed: 2026-12-05
---

# ADR-060 Share hands-free turn handling across Windows and phone

## Context

On 2026-12-05, Marc reported that the handset could continue calls while the
Windows call still discarded drafts after microphone gaps. Both clients
already used the headless workflow, but their adapters selected different
recovery and finish rules.

## Decision

Marc and Codex agreed to use one hands-free policy with the local Windows
microphone and WebRTC. The adapters deliver frames and report loss or
disconnection. The shared workflow confirms idle starts with a three-word
phrase, keeps confirmed text across larger gaps, and finishes when completed
recognition covers the configured speech window with fewer than three words.
A larger gap starts a fresh finish window. Silence inserted to repair a
brief loss contributes zero received audio time. Interruption continues to
use sustained audio activity. Push-to-talk uses the operator's release to
finish.

## Alternatives considered

We considered keeping the phone's acoustic finish rule and sharing only
recovery. That would retain a separate end condition and allow steady noise
to hold calls open. We also considered discarding both drafts after a large
gap. That would preserve complete audio at the cost of making the operator
repeat recognized speech. We chose the phrase marker from ADR-045 and the
recognized-speech finish from ADR-054 for both hands-free clients.

## Consequences

The same generated input can verify both capture paths. A transcript can
contain a visible gap, and a slow decode can delay completion. A device
stop or connection closure still ends the capture. The existing provider
delivery policies continue to govern uncertain sends. Physical Windows
and handset acceptance remain separate from the fixtures.

This decision extends [ADR-045](045-phone-audio-gap-recovery.md) and
[ADR-054](054-desktop-turn-finish.md) to both hands-free clients. It uses
the shared idle start rule from [ADR-044](044-desktop-turn-confirmation.md).
