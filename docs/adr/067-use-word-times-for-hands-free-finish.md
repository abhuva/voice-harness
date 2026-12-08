---
kind: decision
scope: voice-harness
status: accepted
reviewed: 2026-12-08
---

# ADR-067 Use word times for hands-free finish when available

## Context

On 2026-12-08 Marc reported that noise appeared to affect turn completion.
The finish rule already counted recognized words, but it estimated their
position within a chunk from the last above-threshold frame. A noisy tail
could move that estimate. The installed local Fluid Speech Pro Vulkan
server can return word times with the transcript.
[Pinned server documentation](https://github.com/mudler/parakeet.cpp/blob/v0.6.1/examples/server/README.md#supported)

## Decision

We let recognizers optionally supply word end times and enabled them for
local Fluid Speech Pro on Vulkan. Hands-free dictation uses those times
to place words in the existing finish window. For a text-only result it
keeps the existing chunk estimate. Received audio coverage still controls
when the workflow has enough evidence to finish.

## Alternatives considered

Changing the dBFS threshold would also change onset and interruption
sensitivity. Shortening every recognition chunk would increase decode
frequency and could split words. Requiring timed output on all routes
would require changes to the other recognizers and worker protocol.

## Consequences

Local Vulkan uses recognizer timing even when background noise crosses the
speech threshold. Noise that the model decodes as words can still affect
the finish window. CPU and routed recognizers continue to use their
existing text-only contract.

Related [ADR-008](008-fluid-vulkan.md),
[ADR-054](054-desktop-turn-finish.md), and
[ADR-060](060-shared-hands-free-turns.md).
