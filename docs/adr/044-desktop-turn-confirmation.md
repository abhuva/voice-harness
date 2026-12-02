---
kind: decision
scope: windows-voice
status: accepted
reviewed: 2026-12-02
---

# ADR-044 Confirm desktop turn starts with a recognized phrase

Accepted on 2026-12-02 for Marc’s desktop voice calls.

## Context

While the desktop call waited for the operator, incidental sounds could cross the
microphone threshold and decode as a short acknowledgment. The call treated the
result as a turn and could send it.

## Decision

We required at least three recognized words in one phrase to confirm a new turn
that begins while the desktop call is waiting. The configured chunk pause
delimits phrases until confirmation. The microphone keeps its existing pre-roll
and continues to buffer later audio while recognition runs. Once confirmed, the
phrase and later chunks form a single draft through the finish pause.
The existing audio-based interruption rules still govern speech that begins
during a reply. We later extended the same three-word check to new hands-free
phone turns. Push-to-talk uses the button release to confirm a turn.

## Alternatives considered

Raising the microphone threshold would reject some noise and make quieter speech
harder to start. Counting words across an entire turn after the finish pause
would allow isolated sounds to add up and delay confirmation for every turn.
Reusing chunk boundaries allows confirmation while the microphone still records.

## Consequences

The call can borrow recognition for a candidate that is later discarded.
Desktop and hands-free phone calls discard short stand-alone utterances while
waiting for a new turn. Confirmation can first appear after a chunk pause or at
the existing decode size limit during continuous speech.

Related [ADR-003](003-barge-in.md) and [ADR-007](007-on-demand-recognition.md).
