---
kind: decision
scope: harness
status: accepted
reviewed: 2026-12-05
---

# ADR-055 Route task planning over approved completion workers

## Context

On 2026-12-05 Marc asked to select planning models available on Office PC and
other approved workers from a dedicated Task Settings panel. The original task
planner accepted a typed model name and ran it on the headless host.

## Decision

We saved the exact completion offer selected by the operator and used the
existing automatic placement policy to choose an eligible node for each
planning attempt. The task orchestrator submits a scoped job for the selected
model. The harness owns the claim, admission, and cancellation. The destination
receives the original inbox note and the planning prompt through the existing
completion worker protocol. The host validates the returned plan and applies
it to the task. The selection applies to task planning independently of the
interactive completion destination.

We considered assigning each choice to a fixed node and using the interactive
completion workflow directly. A fixed node would make an exact model offer
unusable when that node is busy and another approved node can run it. The
interactive workflow takes the foreground slot, which planning needs to yield
to voice and other interactive work.

## Consequences

Saving a discovered offer authorizes planning on approved nodes that advertise
it. Existing typed settings retain their local scope until the operator changes
the selection. Local runs use the host's resource estimates for admission.
Remote runs use the worker's admission and cancellation protocol. An unavailable
model remains selected in Task Settings and an attempt without an eligible node
appears under **Needs you**.

Related [ADR-004](004-scoped-work.md), [ADR-021](021-routed-text-completion.md),
[ADR-049](049-authenticated-local-services.md), and
[ADR-053](053-markdown-inbox-and-task-orchestration.md).
