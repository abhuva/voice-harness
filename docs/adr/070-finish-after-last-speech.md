---
kind: decision
scope: voice-harness
status: accepted
reviewed: 2026-12-09
---

# ADR-070 Measure the hands-free finish pause from the last credible speech

## Context

On 2026-12-09 Marc reported that hands-free calls could send mid-sentence after
a hesitation. The finish rule measured the configured interval from the
third-most-recent recognized word. An isolated word could therefore leave very
little time to continue. Earlier acoustic-only detection had waited too long
when background sound stayed above the speech threshold.

## Decision

We kept three recognized words to confirm a new idle hands-free turn. Once
a turn is active, we measure the finish pause from the last credible speech.
A recognized word can extend the pause when changes in the received audio
support it. A short voiced sound can extend it on its own. Both use a recent
audio level as the reference for raised energy. The voiced-sound check also
looks for periodic energy in the PCM, which lets Windows and WebRTC use the
same rule with or without a separate voice detector.

Timed recognizers can match words to nearby audio. Text-only recognizers use
the supporting audio within the chunk. Uncertain audio or text close to the
deadline can lengthen the current pause once, by at most half a second.
Dictation continues reading the microphone through its final check and
decodes new audio that could support a word before finishing.

## Alternatives considered

Timing from every recognized word would give noise transcribed as a word the
same effect as speech. Timing from the meter would let steady noise keep
the turn open. Increasing the configured pause would delay ordinary turns
while retaining the three-word bias.

## Consequences

An untranscribed hesitation can keep a turn open. Steady audio and unsupported
STT output can still receive a short grace period. The PCM check is a heuristic
and can mistake changing tonal background sound for speech. The finish
deadline measures received audio. Decoder latency can add to elapsed time.
The [verification guide](../operations.md#verification) records fixture and
physical acceptance separately.

This decision replaces the finish rule in [ADR-054](054-desktop-turn-finish.md)
and [ADR-060](060-shared-hands-free-turns.md) and uses the timing capability in
[ADR-067](067-use-word-times-for-hands-free-finish.md).
