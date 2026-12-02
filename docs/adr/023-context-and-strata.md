---
kind: decision
scope: harness
status: accepted
reviewed: 2026-11-29
---

# ADR-023 Long-context completion with a managed Strata backend

## Context

Marc wanted to compare llama.cpp and Strata above the 4K Inkling smoke
profile and configure generation limits for document and agent work.
Office PC already held an IQ4_NL GGUF, and both backends could use the same
weights.

## Decision

We kept context capacity in named execution profiles and put the prompt
character limit and generation timeout in per-request settings. The UI
saves those settings by model and destination. The caller and worker use
the same deadline calculation for routed work, and the engine enforces
its token window.

We modeled Strata as a second managed loopback runtime. It starts for the
life of the existing completion job and uses the shared GPU reservation.
A separate offer lets the operator compare an engine at the same context
and weights using the same Tailnet contract.

## Alternatives considered

A single machine-wide timeout would make short voice-adjacent completion
and document work share one setting. A permanent Strata service would
keep a separate model lifetime and capacity policy. Replacing the first
Inkling profile would remove the reference behavior for short requests.

## Consequences

The first call to each backend includes startup. Long prefill can need
a larger timeout than a short prompt. In the original Office PC comparison,
an identical synthetic document of about 27,100 input tokens took about
385 seconds with llama.cpp and 81 seconds with Strata, including startup.
The difference illustrates the benefit of configurable deadlines and separate
offers. Model offers compete for the
shared GPU and preserve its voice reserve. Clients sending the default
settings retain the original request fields for older workers.

See [routed text completion](021-routed-text-completion.md) and
[shared GPU admission](022-node-model-discovery.md).
