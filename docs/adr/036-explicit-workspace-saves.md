---
kind: decision
scope: operator-interface
status: accepted
reviewed: 2026-12-01
---

# ADR-036 Save workspace layouts explicitly

## Context

Marc uses named workspaces as predefined arrangements. Automatically
restoring the latest working layout carried temporary changes across
restarts and made the saved arrangement hard to recover.

## Decision

We chose explicit saves for workspace layouts and the Workspace Map.
**Save workspace** updates the current arrangement. **Save workspace
as…** captures a new named arrangement. **Save map** stores the tiles
and their framing. Monitor remembers which workspace was selected.
Switching to another workspace loads its saved arrangement. The open
window can keep temporary changes while moving between a workspace and
the map.

Automatic drafts had made it easy to return to in-progress changes.
Explicit saves give operators control over when an experiment becomes
the predefined arrangement and remove the background layout save queue.

## Consequences

Existing named snapshots and the previous map become the starting
arrangements. Monitor opens the selected snapshot after restart.
An older single layout becomes **Default**. Changes made to layouts in
the current window need an explicit save to survive closing the window.

Related [ADR-034](034-named-workspaces.md) and
[ADR-035](035-workspace-map.md).
