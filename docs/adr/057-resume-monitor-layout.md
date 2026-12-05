---
kind: decision
scope: operator-interface
status: accepted
reviewed: 2026-12-05
---

# ADR-057 Resume the working Monitor layout

## Context

After using named workspaces, Marc wanted Monitor to reopen exactly where
he left his panels and zoom focus. He also wanted to keep explicit control
over the arrangements saved under workspace names and open the Workspace
Map through the status bar.

## Decision

Marc and Codex agreed to keep one automatic working layout. Monitor saves
the current panel arrangement, nested groups, and framing after changes
settle and flushes the latest layout on normal close. An explicit load,
including a reload of the current name, starts from that workspace's
snapshot. The operator can update the snapshot or save a new one.

We kept the separate Trellis document for the Workspace Map. The status-bar
button opens the full map each time. Tiles load snapshots, and the return
button restores the working layout at its previous framing. **Save map**
keeps the tile arrangement. Zoom gestures stay within the visible document.

Reopening the selected snapshot every time simplified persistence and left
in-progress rearrangements behind. Updating named snapshots automatically
would lose the ability to reload a predefined arrangement. One resume
layout preserves both workflows without keeping drafts for every name.

## Consequences

Monitor has an additional local document to save. The same lock protects it
and the named snapshots. After a revision conflict, Monitor refreshes and
retries the working-layout save if the same workspace remains active. A
different active workspace pauses autosave until the operator chooses a
workspace. If the close flush fails, the operator can keep Monitor open or
discard the unsaved changes.

Older files resume from the selected snapshot until the working arrangement
changes. File editor handles remain session-scoped, as described in
[ADR-040](040-workspace-text-editors.md). This decision supersedes the
cross-workspace zoom behavior in [ADR-035](035-workspace-map.md) and the
restart policy in [ADR-036](036-explicit-workspace-saves.md).
