---
kind: decision
scope: harness
status: accepted
reviewed: 2026-12-10
---

# ADR-074 Share Bases queries across views and embeds

## Context

The [Obsidian Bases comparison](../bases-parity.md) identified differences in
view configuration, summaries, group ordering, attachments, and embedding.
Marc requested the same query behavior in the CLI and Monitor, backed by one
headless indexing worker.

## Decision

The existing headless worker indexes approved folders. The Python reader
binds a saved Base or inline YAML, an optional host document, and a view to
one SQLite read transaction. It selects and orders rows, supplies groups,
calculates summaries, resolves markers, and returns structured values. Both
the CLI and Monitor call this reader.

Monitor issues explicit source edits with the existing lock and revision
checks. A batch of cell edits validates its inputs before writing and reports
the edits already saved if a later concurrent change stops it. Undo uses the
revisions returned by the edits. The worker discovers the resulting disk
changes through the existing notification and reconciliation contracts.

MapLibre renders markers and remote tile backgrounds in a sandboxed Monitor
frame. The frame receives structured marker data without an API token.
The map uses HTTPS tile resources and can also display markers without a
tile background. The vendored MapLibre GL JS 5.24.1 bundle includes the
[upstream null-geometry bounds fix](https://github.com/maplibre/maplibre-gl-js/commit/a313e5e7fce9c1e28fa3ae4468bfb60ac3a82a22).
The Python reader and the index worker have no map dependency.

## Consequences

Base definitions, frontmatter, and file moves travel with the approved
folder. Maps and exports bound the number and size of rows returned at once.
The native Monitor test uses fixture locations. The operator guide lists
separate checks for installed Obsidian and remote tile providers.
