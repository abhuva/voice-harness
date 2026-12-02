---
kind: decision
scope: operator-interface
status: accepted
reviewed: 2026-12-01
---

# ADR-034 Save and switch named workspaces

[ADR-036](036-explicit-workspace-saves.md) superseded the original autosave policy.

## Context

Marc wanted to save a Monitor arrangement under a name, build another
arrangement, and switch between them from the status bar. The workspace
already saved one working arrangement across launches.

## Decision

We added named snapshots in the local Monitor adapter. Each snapshot captures
panels, nested groups, and navigation. The operator switches between them
from the status bar. Saving in the adapter lets the layouts survive the
off-the-record browser session.

We considered updating each snapshot automatically as its panels were moved.
Named snapshots let operators preserve an arrangement while experimenting.
The first implementation also restored a separate automatic working draft.
That behavior led to the explicit-save decision in ADR-036.

## Consequences

Layout operations are local to Monitor. The host continues calls and model
work through workspace changes. [Current workspace controls](../operations.md#named-workspaces)

Related [ADR-030](030-trellis-workspace.md) and
[ADR-033](033-trellis-operator-workspace.md).
