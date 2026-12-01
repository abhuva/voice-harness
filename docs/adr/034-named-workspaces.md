---
kind: decision
scope: operator-interface
status: accepted
reviewed: 2026-12-01
---

# ADR-034 Save and switch named workspaces

[ADR-036](036-explicit-workspace-saves.md) updated the save policy.

## Context

Marc wanted to save a Monitor arrangement under a name, build another
arrangement, and switch between them from the status bar. The workspace
already saved one working arrangement across launches.

## Decision

We kept automatic saving for the working layout and added named snapshots.
**Save workspace as** captures the current panels, nested groups, and
navigation, then selects the new name. Selecting a different workspace loads
its saved snapshot.

The local Monitor adapter stores the selected name, working layout, and
snapshots together. A single atomic write changes the selection and working
layout. Autosaves carry the selection revision so delayed writes from an older
window cannot replace a newly selected layout. An existing single layout
becomes **Default**.

We considered updating each saved workspace in place as the operator edited
it. Explicit snapshots preserve the previous setup when the operator
rearranges panels before choosing **Save workspace as**. We use the local
adapter's existing storage boundary so saved workspaces survive the embedded
browser's off-the-record session.

## Consequences

An application restart reopened the selected workspace's working layout.
Switching originally loaded the destination's saved snapshot.
[ADR-035](035-workspace-map.md) updated switching to remember a working layout
for every workspace. [ADR-036](036-explicit-workspace-saves.md) replaced that
behavior with explicit saves. Layout operations are local to Monitor. The host
continues its calls and model work through layout changes.

Related [ADR-030](030-trellis-workspace.md) and
[ADR-033](033-trellis-operator-workspace.md).
