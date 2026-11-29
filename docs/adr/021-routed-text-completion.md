---
kind: decision
scope: harness
status: accepted
reviewed: 2026-11-29
---

# ADR-021 Routed text completion

## Context

The LFM3 Playground held an endpoint, prompt history, and the generation
thread inside its Qt window. Marc requested the same node selection and model
discovery as for speech and a tab in Voice Harness.

## Decision

We moved request validation, budgeting, HTTP generation, and results into a
headless capability. The desktop tab submits application commands and renders
the result stream. The standalone launcher uses the same generation engine.
The existing worker protocol carries a completion request and bounded progress
under a reserved job. The node discovers its model IDs from its loopback server
or bundled LFM3 assets. Worker status advertises the new offers to clients that
declare support for completion.

Generation settings belong to the caller and are keyed by destination and
model. The operator saves settings explicitly. Prompt history is session
memory. Completion uses the shared interactive operation slot.

## Alternatives considered

Keeping inference in the Qt thread adapter would require a separate headless
implementation. Publishing raw llama.cpp URLs would bypass the worker grants,
admission, and receipts. Editing worker defaults for each experiment would
make one caller's tuning affect other callers.

## Consequences

Each worker can advertise different models. Automatic routing uses exact offers
and the existing admission policy. The packaged LFM3 router starts on demand
and owns model eviction. A loopback fixture exercises discovery, authorization,
streaming and terminal results separately from acceptance on installed models.

Related [ADR-016](016-headless-application.md) and [ADR-017](017-tailnet-model-placement.md).
The inventory and model lifecycle later evolved in [ADR-022](022-node-model-discovery.md).
