---
kind: decision
scope: operator-interface
status: accepted
reviewed: 2026-12-01
---

# ADR-035 Spatial navigation between workspaces

[ADR-057](057-resume-monitor-layout.md) superseded the zoom transition between
the map and a workspace.

## Context

Marc wanted to arrange many named workspaces visually and reach them by
zooming beyond the current workspace. The status bar already switched
between saved snapshots.

## Decision

We chose a separate Trellis document for the Workspace Map. Its panels
represent workspaces by name and docked layout geometry. This reuses the
same docking and framing controls. The Monitor setting defaults to
**Stepped**, which retains the full-size tile as a zoom stop in both
directions. **Direct** enters on the same gesture that frames the tile
and returns to the next wider map frame. The status bar also provides
access.

We considered nesting the live workspaces inside a larger Trellis layout.
That would couple workspace navigation to the lifetime and rendering of
every child workspace. A geometry-only map keeps rendering cost tied to
the number of tiles and avoids capturing conversation content in previews.

The map uses the named snapshots from [ADR-034](034-named-workspaces.md).
Workspace and map persistence follow the explicit save policy in
[ADR-036](036-explicit-workspace-saves.md).

## Consequences

Saved workspaces and the saved map survive Monitor restarts. One workspace mounts
live views at a time. Entering from the map fits the entire workspace.
The Monitor shell owns this navigation and the headless harness continues
active calls and jobs.
