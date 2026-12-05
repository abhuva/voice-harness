---
kind: decision
scope: operator-interface
status: accepted
reviewed: 2026-12-02
---

# ADR-041 Shared Monitor sidebar with explicit saves

## Context

Marc wanted to keep frequently used panels within reach as the Monitor panel
list grew. He requested a searchable catalog and an editor for shared sidebar
groups, with reads and writes tied to operator actions.

## Decision

Marc and Codex agreed on 2026-12-02 to package one JSON description per
user-facing panel with a stable Trellis type ID, title, summary, category, and
tags. The packaged index lists each description explicitly. Monitor loads
the catalog on first use and retains it in memory. Contextual panels can
point to the view that supplies their inputs.

We gave **Modules** and **Navigation** permanent sidebar buttons. The
Navigation panel holds changes in memory until **Save navigation**. The local
Monitor adapter checks the revision and atomically replaces
`var/monitor-navigation.json` with the ordered groups and panel IDs. Each
sidebar open reads the saved arrangement once. Successful saves send the
committed arrangement to the open sidebar for one refresh. Opening the editor
initializes its draft on demand, and workspace switches preserve the shared
sidebar. The existing groups provide the initial arrangement.

The top bar now opens **Navigation** beside the sidebar toggle. Navigation's
catalog opens panels and adds shortcuts. The standalone **Modules** panel is
retired and skipped when restoring saved layouts.

We considered per-workspace sidebars, which would let each layout define its
own shortcuts and require repeating changes across layouts. We chose a shared
sidebar to give the operator a consistent place to open panels. Watched files
and filesystem discovery could reflect external edits automatically. We chose
an explicit packaged index, reads on open, and saves on demand to keep sidebar
work tied to user actions. JSON suits the structured fields and short
descriptions, while Markdown front matter would support longer help content
if the catalog grows into that role.

## Consequences

Adding a panel description requires adding its ID to the packaged index.
The panel then appears in Navigation's module catalog.
The adapter keeps shortcut persistence alongside Monitor presentation
preferences. A revision conflict preserves the draft until the operator
reloads the saved arrangement.

Offline fixtures verify authenticated reads and saves, catalog search,
ordering, and request timing. Visible Windows acceptance covers dragging,
switching workspaces, and restoring the saved sidebar on restart.

Related [ADR-030](030-trellis-workspace.md) and
[ADR-036](036-explicit-workspace-saves.md). [ADR-048](048-sidebar-shortcut-identity.md)
extends the saved arrangement with independent shortcuts.
