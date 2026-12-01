---
kind: decision
scope: operator-interface
status: accepted
reviewed: 2026-12-01
---

# ADR-035 Spatial navigation between workspaces

## Context

Marc wanted to arrange many named workspaces visually and reach them by
zooming beyond the current workspace. The status bar already switched
between saved snapshots. Only the active workspace kept a working layout.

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

We kept the named snapshots from [ADR-034](034-named-workspaces.md) and
originally gave every workspace an independent working layout.
[ADR-036](036-explicit-workspace-saves.md) moved workspace and map persistence
to explicit save commands.

## Consequences

Saved workspaces and the saved map survive Monitor restarts. One workspace mounts
live views at a time. Entering from the map fits the entire workspace.
The Monitor shell owns this navigation and the headless harness continues
active calls and jobs.
