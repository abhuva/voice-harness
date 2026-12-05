---
kind: decision
scope: windows-voice
status: accepted
reviewed: 2026-12-05
---

# ADR-054 Finish desktop turns using recognized speech

[ADR-060](060-shared-hands-free-turns.md) extends this finish rule to hands-free phone calls.

Accepted on 2026-12-05 for Marc's Windows desktop calls.

## Context

The microphone used a four-second acoustic pause to finish a turn. Steady
background sound could keep it recording even after the operator stopped
speaking. Recognition already supplied word counts for confirming turn starts.

## Decision

We moved desktop turn completion to dictation. It finishes when completed
recognition covers the configured window and fewer than three words fall in
that window. The existing SST finish setting defaults to four seconds. Words
can accumulate across decoded chunks and all recognized tail text remains in
the draft. Capture retains acoustic onset, interruption, and dropout recovery.
The call orchestrator still governs sending. Hands-free phone and push-to-talk
retain their respective audio pause and button-release behavior.

## Alternatives considered

Raising the audio threshold could suppress some steady noise and could also
miss softer speech. An acoustic voice activity score would keep the decision
with the microphone but could still keep a turn open on sounds that produce no
words. Requiring word timestamps would make the window more precise and would
require a wider contract across the installed and routed recognizers.

## Consequences

Desktop dictation decodes bounded audio during sustained input and quiet. Word
positions are estimated from the chunk because recognizers return plain text.
Cold startup or a slow decode can delay finishing. Dictation lets queued
recognition catch up and checks its last buffered chunk before closing capture.
The microphone stays open during that check. The offline fixtures use synthetic
audio and recognizer output. The operator guide records live acceptance
separately.

Related [ADR-003](003-barge-in.md), [ADR-007](007-on-demand-recognition.md),
[ADR-044](044-desktop-turn-confirmation.md), and
[ADR-045](045-phone-audio-gap-recovery.md).
