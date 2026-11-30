---
kind: decision
scope: harness
status: accepted
reviewed: 2026-11-29
---

# ADR-018 Routed model choices and worker defaults

## Context

On 2026-11-28, Marc agreed that the TTS form should follow the routed worker
and allow authorized clients to edit its defaults. A worker can install voices
and backends that are absent from the call host's local bundle.
On 2026-11-29, Marc extended the same behavior to SST and Jevos.

## Decision

We kept the user's call selection on the call host, keyed by route. The worker
advertised its TTS catalogue with voice versions and display names over the
existing authenticated status endpoint. The call host used exact offers for
previews and calls. The automatic route could select across approved nodes
advertising the same offer. Selecting a local route exposed the local settings.

We kept shared defaults in the worker. The operator could opt into those
defaults for a named route. An individually approved settings client could save
them through a typed request tied to the worker ID and the revision it read.
The worker validated the selected offer and wrote the settings atomically.
The orchestrator read the current defaults when starting a preview or call.

We reused the worker's installed offers for SST and Jevos. The host stored
the route's model and device and, for SST, its recognition thread count.
Clients could follow the defaults of a named worker. The host read SST
defaults when establishing a call and Jevos defaults before dispatching each
scoring job. Worker edit grants were scoped to each capability. Voice capture
timing and recognition residency remained part of the caller's SST policy.
Jevos enablement and questions belonged to the caller's scoring workflow.

## Alternatives considered

Copying recipes and voice assets to the laptop would duplicate private files and
give the laptop a separate version to manage. Using one shared configuration for
every call would turn a caller's preference into a change for other clients.

## Consequences

A call can use a worker-only voice while the assets stay on the worker. A
client with an explicit voice continues to use its saved choice. Workers publish
new or replaced voices on restart. Concurrent edits use revision checks and
require a reload when the saved defaults change.
Changing the worker's default Jevos device affects subsequent work for clients
following its defaults. The caller can disable scoring even when the worker
is unreachable.

Related [ADR-010 Scoped saves for speech settings](010-scoped-speech-settings.md)
and [ADR-017 Model placement on approved Tailnet workers](017-tailnet-model-placement.md).
