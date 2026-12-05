---
kind: decision
scope: operator-interface
status: accepted
reviewed: 2026-12-05
---

# ADR-058 Save desktop presentation at the workspace and Monitor boundaries

## Context

Marc and Codex agreed on 2026-12-05 to add open space, a live minimap, and
customizable Dock shortcuts to Monitor, inspired by the Trellis desktop
example. Marc also requested a mouse-draggable divider in Navigation.

## Decision

We added Desktop Tile as a transparent Trellis panel. Its arrangement and
wallpaper follow the working layout across restarts. An explicit workspace
save includes both in the named snapshot. The wallpaper is painted once
behind the workspace and each Desktop Tile exposes the same image. We
considered Trellis's special desktop stage. A catalog panel uses Monitor's
existing arrangement and group tools, which let the operator place it in
an existing layout.

We added a status-bar minimap of the current workspace using Trellis layout
rectangles and camera state. We considered extending the existing Workspace
Map. The Map arranges names and saved geometry across workspaces. The minimap
reflects live panels and gives the operator a way to jump within the current
workspace. The Monitor preferences store minimap visibility and the
Navigation divider position.

A minimap drag frames the rectangle enclosing its two endpoint panels.
Monitor considered framing the nearest shared split. A rectangle keeps the
preview meaningful for endpoints in different splits and can show a portion
of a panel that crosses its edge. The working layout and named snapshots
store the rectangle with the workspace navigation.

We considered per-workspace Dock pins. Using the shared Navigation editor
and its explicit save gives operators a consistent launcher and commits
both the sidebar and the Dock under one revision. Monitor can load the
Dock at startup while the sidebar still loads its groups on open.

## Consequences

The local adapter stores imported, resized raster copies under
`var/monitor-images` and saves content identifiers in workspace and
navigation state. The copies survive changes to the original files.
Workspace and navigation JSON stay small and existing saved arrangements
can be opened. Imported raster files can be reused by multiple saves.
Image reads and imports use the authenticated Monitor connection.

The Desktop Tile catalog panel was replaced by the Trellis stage in
[ADR-059](059-workspace-desktop-stage.md).

Related [ADR-030](030-trellis-workspace.md), [ADR-035](035-workspace-map.md),
[ADR-036](036-explicit-workspace-saves.md),
[ADR-041](041-shared-monitor-navigation.md), and
[ADR-057](057-resume-monitor-layout.md).
