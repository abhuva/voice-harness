---
kind: decision
scope: operator-interface
status: accepted
reviewed: 2026-12-04
---

# ADR-048 Give sidebar shortcuts independent identities

## Context

Marc asked for a sidebar preview beside a searchable module catalog. On
2026-12-04, he confirmed that adding a shortcut should leave the module
available in the catalog and that operators can add it more than once.

## Decision

We gave each shortcut a stable ID, a panel ID, and an optional label. The
shortcut ID follows the entry when it moves between groups. Its label defaults
to the panel's launcher title, or to the catalog title when the panel has no
launcher title. We kept flat groups and the revision-checked explicit save
from [ADR-041](041-shared-monitor-navigation.md).

We considered retaining panel IDs as shortcut identities. That kept saved
layouts compact and allowed a single slot per panel. Independent IDs allow
repeated shortcuts, including within a group, and let the editor address each
copy when renaming, reordering, or removing it.

## Consequences

Monitor reads existing version 1 layouts and gives each shortcut its panel ID
as an initial identity. The next changed save writes version 2. Reads preserve
the existing file and its revision. Operators can copy catalog modules into the
sidebar and give the copies separate labels while opening the same panel.

Offline fixtures cover version 1 reads, version 2 persistence, revision
conflicts, repeated shortcuts, and draft changes in the embedded editor.
Visible Windows acceptance covers pointer dragging and restart behavior.
