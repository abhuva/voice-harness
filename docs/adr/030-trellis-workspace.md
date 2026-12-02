---
kind: decision
scope: operator-interface
status: accepted
reviewed: 2026-12-01
---

# ADR-030 Trellis workspace

Accepted 2026-12-01 after Marc chose one workspace for the operator views,
with individually designed levels of detail.

## Context

Monitor already had an independent process and a headless data contract.
The operator needed to arrange and focus the views used together without
interrupting the underlying work.

## Decision

We chose Trellis for the workspace. A **module** provides a headless
capability. A **workflow** coordinates modules. A **view** presents state
and sends explicit commands. A Trellis **panel** contains one or more
tabbed views. The **workspace** owns the arrangement, focus, and saved
layout.

Named window groups are outer panels with their own Trellis workspace inside.
The inner workspace owns its docked splits, tabs, and focus. Moving the outer
panel moves its layout together. A drag across group boundaries transfers
the panel or tab in the current layout. An explicit workspace save carries
inner layouts across Monitor launches. Saved tabbed groups are
restored as containers with their original tabs inside.
See [ADR-034](034-named-workspaces.md) for named snapshots and
[ADR-036](036-explicit-workspace-saves.md) for explicit saves.

The panel launcher is a collapsible sidebar in the Monitor shell. It
resizes the Trellis viewport and keeps its open state and section state
across workspace switches. Trellis documents store the panel arrangement.

The Monitor shell shares the selected palette, zoom behavior, palette edits,
and the top-bar theme cycle across workspaces. These preferences belong to
the local Monitor adapter.

Views can define **full**, **compact**, and **icon** presentations and use
their on-screen size and zoom to switch between them. The full
presentation can offer filters and controls. The compact presentation shows
the important state and actions. The icon can provide a status indicator.
Views can pause expensive rendering when reduced or hidden. Layout changes
do not issue workflow commands.

When Trellis zooms out to an icon-only frame, it scales the current pane
layout until the icon replaces it. The icon frame then moves independently
of the hidden pane. Trellis retains the mounted view so zooming back in
preserves its UI state.

We started with monitoring views and reused the same-user Monitor socket
through a local browser adapter. The application controller validates and
applies host commands. The layout and preferences belong to the client.
[Embedded window](031-embedded-monitor-window.md) · [Operator command migration](033-trellis-operator-workspace.md)

## Alternatives considered

Separate launchers could present each UI independently, but arranging views
together would depend on the operating system. Qt docking could reuse the
existing widgets and offer native floating windows. Trellis provides nested
focus and a workspace layout with an existing interaction model. We chose a
local web frontend so that model can be used directly.

## Consequences

The host can accept commands from different clients. Monitor can close and
reopen during a call. Trellis carries its license and attribution.

Related [ADR-016](016-headless-application.md),
[ADR-029](029-standalone-monitor.md), and
[Trellis concepts](https://github.com/DanFessler/trellis/blob/main/docs/concepts.md).
