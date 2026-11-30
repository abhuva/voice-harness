---
kind: decision
scope: harness
status: accepted
reviewed: 2026-11-29
---

# ADR-019 Office Pi review worker

## Context

Marc asked for local code and documentation review before delegating code changes.
Office PC can host Bonsai 2.5. Review can take several minutes and may share
Office resources with existing speech and Jevos workers.

## Decision

We delegated a bounded snapshot of explicitly selected text at a Git revision.
Voice Harness kept its work claim, artifact grants, cancellation, and result
catalog. An independently enrolled Tailnet service supervised one Pi review at
a time. It kept durable receipts tied to the original request and reported
interrupted work after restart. Pi used an ephemeral profile and one tool that
reads numbered lines from the supplied snapshot. The model used a private
loopback inference server. The worker released the model after each job.

## Alternatives considered

Adding review to the speech protocol would inherit its short deadlines and
ephemeral receipts. Exposing Pi's RPC directly would expose agent configuration
and couple clients to Pi's session commands. Sending a repository path would
give the worker access to the Office checkout and its host settings. The
snapshot contract gave the review worker an explicit, versioned view of the
authorized input and let clients consume an ordinary harness result.

## Consequences

Each review pays model load time. The worker checks free RAM and VRAM at
admission, and measures Office capacity independently of the caller. The
separate services still share physical devices. Repeated submissions of the
same job resolve to the existing receipt. The result is a report for operator
review. See [Office Pi review](../operations.md#office-pi-review) for operation
and acceptance.

Related [ADR-004](004-scoped-work.md) and [ADR-017](017-tailnet-model-placement.md).
The shared model launcher and GPU admission were added in [ADR-022](022-node-model-discovery.md).
