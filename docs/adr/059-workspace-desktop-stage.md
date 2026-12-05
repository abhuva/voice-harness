---
kind: decision
scope: operator-interface
status: accepted
reviewed: 2026-12-05
---

# ADR-059 Use the Trellis stage for the Monitor desktop

## Context

On 2026-12-05, Marc asked Codex to revisit the [Trellis desktop example](https://trellisui.com/examples/desktop/).
The catalog panel in [ADR-058](058-workspace-presentation.md) exposed its tab
and close control on hover. Marc wanted an open desktop area by default and
a single control beside Minimap to show or hide it.

## Decision

We used Trellis's stage for the desktop and kept the visibility choice in
the working layout and named snapshots. We considered keeping a fixed
catalog panel and suppressing its tab. The stage gives the desktop its own
geometry and backdrop without adding a view to Navigation, tab stacks, or
the Dock. The minimap uses that geometry and the imported wallpaper for
its desktop preview.

Monitor uses the stage as a desktop surface for floating windows. Trellis
splits the stage at its four edges and floats windows dropped in its open
center. Monitor considered keeping the launcher's dock-and-frame behavior,
which took the operator away from the surrounding workspace on every launch.
The workspace paints the wallpaper at a fixed position while the camera
and docking dividers move.

## Consequences

An existing standalone, docked Desktop Tile becomes a stage in the same
position. Layouts without one gain a stage beside their panels unless
desktop visibility was saved as off. Panels previously docked inside the
stage migrate to a neighboring split. When the operator hides the desktop,
its floating windows stay open over the workspace. Wallpaper stays available
for the next time the stage is shown.
