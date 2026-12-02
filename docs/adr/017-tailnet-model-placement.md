---
kind: decision
scope: harness
status: accepted
reviewed: 2026-11-29
---

# ADR-017 Model placement on approved Tailnet workers

Accepted 2026-11-28 after Marc requested explicit or automatic placement of
SST, TTS, and Jevos across the laptop and office PC.

## Context

The same application can run on machines with different installed models and
devices. Tailnet presence identifies reachable machines. It gives the
application no evidence that a particular model, voice, or worker is available.
The existing office scoring trial used port forwarding through SSH.

## Decision

We gave each installation an identity and separated presence, capability
inventory, and placement preferences. The operator approves worker identities
and scopes the capabilities each worker may receive. The orchestrator selects
a compatible worker or uses the explicit location. Speech placement is fixed
for the call. Each worker reserves capacity before it receives input, and
returns a receipt tied to its node and the originating job.

We use authenticated HTTP endpoints bound to approved Tailscale addresses.
Tailscale encrypts the private link. The worker runs independently of
administrative SSH connections. Desktop and phone capture, playback, call
state, and reply delivery stay with the call host.

After Marc reported intermittent timeouts on 2026-11-29, we separated a
transient probe failure from an unreachable worker. We retained a recent
authenticated status across brief gaps, while requiring a valid reservation
for each job. The caller assigned each reservation a stable identity. The
worker returned its existing receipt for a repeated reservation or identical
submission, and rejected attempts to reuse a receipt with altered input.
Retries were bounded and stayed with the selected worker and job. Errors
identified the capability, worker, and phase.
We let the worker answer status requests while idle speech models were being
released.

We kept Jevos resident on the worker after successful work. A cancelled
score discarded its result and let a bounded native request settle so a
healthy model could be reused. The local desktop could still reclaim Jevos
memory when foreground admission needed it.

## Alternatives considered

Reusing SSH forwarding for model traffic would make availability depend on
the lifetime of the forwarding process. A distributed queue would add shared
storage and failure recovery before two-worker operation needs it. The direct
service preserves the existing local claims and gives each node capacity
control over its own model processes.

## Consequences

Only enrolled workers receive model input. Unsupported models and incompatible
custom voice versions remain ineligible. Stop cancels the job and the host
discards late output. A native decode may take time to release its slot.
Metrics and recent probe latency inform automatic selection. Each job still
requires admission by its selected worker.
The worker keeps completed receipts briefly for recovery. Reply-provider
delivery retains its separate claim and reconciliation rules.

Synthesis has separate execution and result retrieval limits. Inference and
PCM transfer have different timing costs, and the host can retry reading a
result with the same receipt. [Current deadlines](../operations.md#model-routing)

Related [ADR-013 Tailnet presence](013-tailnet-routing.md),
[ADR-015 Office scoring trial](015-office-jevos.md), and
[ADR-016 Headless application commands](016-headless-application.md).
