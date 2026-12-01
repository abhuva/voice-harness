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

Monitor has an independent client and a headless data contract. The desktop
call runs in the application controller, but the existing Qt desktop still
closes its embedded host when the window closes. Operators need to arrange
the views they use together and focus on one or a group without interrupting
work.

## Decision

We chose Trellis for the workspace. A **module** provides a headless
capability. A **workflow** coordinates modules. A **view** presents state
and sends explicit commands. A Trellis **panel** contains one or more
tabbed views. The **workspace** owns the arrangement, focus, and saved
layout.

Named window groups are outer panels with their own Trellis workspace inside.
The inner workspace owns its docked splits, tabs, and focus. Moving the outer
panel moves its layout together. A drag across workspace boundaries transfers
the panel or tab in one saved layout update. The workspace document carries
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

Each view defines useful **full**, **compact**, and **icon** presentations.
The view uses its on-screen size and zoom to switch between them. The full
presentation can offer filters and controls. The compact presentation shows
the important state and actions. The icon can provide a status indicator.
Views can pause expensive rendering when reduced or hidden. Layout changes
do not issue workflow commands.

We chose Monitor as the first set of views. The workspace uses the existing
same-user Monitor socket through a local browser adapter. The browser
adapter owns only the workspace session and saved layout. The application
controller continues to validate and apply routing and phone settings.
[ADR-031](031-embedded-monitor-window.md) defines the window that now hosts
the frontend.

The desktop call target is a headless host that starts, runs, and stops a
local call independently of all windows. A client can disconnect and
reconnect to the same call. Migrating Chat requires verifying that boundary
with native capture and playback and with synthetic fixtures.

## Alternatives considered

Separate launchers could present each UI independently, but arranging views
together would depend on the operating system. Qt docking could reuse the
existing widgets and offer native floating windows. Trellis provides nested
focus and a workspace layout with an existing interaction model. We chose a
local web frontend so that model can be used directly.

## Consequences

The existing Monitor contract remains usable by different clients. Monitor
can close and reopen independently of the host. The first workspace does not
migrate Chat and its desktop process lifetime. The Trellis dependency follows
its non-commercial terms and carries its license and attribution.

Related [ADR-016](016-headless-application.md),
[ADR-029](029-standalone-monitor.md), and
[Trellis concepts](https://github.com/DanFessler/trellis/blob/main/docs/concepts.md).
