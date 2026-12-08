---
kind: decision
scope: harness
status: accepted
reviewed: 2026-12-07
---

# ADR-063 Index Markdown frontmatter for Bases

## Context

On 2026-12-07 Marc and Codex agreed to keep the Obsidian `.base` format for
saved Markdown queries. Queries needed to work independently of Obsidian and
the Monitor window. A warm launch needed to show the last committed rows
while the harness caught up with filesystem changes.

## Decision

We gave an independent Python worker read access to explicitly approved local
roots. Its scheduler coalesces Windows directory notifications and requests
bounded work through the harness. A metadata reconciliation at startup and
after notification loss recovers missed changes. The worker stores YAML
frontmatter, file metadata, and Base definitions in device-local SQLite.
Index batches carry job identity and publish a new revision with their rows.
An incomplete scan preserves saved rows for unavailable locations.

We kept the query contract in a widget-independent Python module. It validates
the supported `.base` expressions and binds values in read-only SQLite
queries. The CLI and Monitor use the same contract. The Trellis panel renders
the result and opens notes through the existing editor. The Markdown files
and `.base` definitions on disk remain the editable sources.

The worker also derives a tag list from the YAML `tags` property and
the Markdown body for `file.hasTag()`. It stores the extracted tag names
in SQLite. Root reconciliation backfills the new field for existing notes.

The worker records outgoing note references in the same SQLite transaction
as the source note. Queries use an index on the destination to derive
`file.backlinks` from the saved snapshot. A newly indexed target or a deleted
source changes the reverse lookup without requiring a second walk of the folder.

Monitor uses the paged query contract for tables, lists, and cards. Grouping and
summaries operate on the selected SQLite snapshot. Image galleries include
raster attachment metadata from the approved folder. The Monitor reads and
scales local covers when needed by the displayed page.

We considered extending the Explorer cache, which follows visible folders and
shares Monitor's lifetime. We also considered a standalone index service,
which would add a process lifecycle for work the headless harness already
can admit. Python uses the existing harness contracts. SQLite provides local
transactions and concurrent reads during indexing.

## Consequences

Monitor can show the saved index while the harness is stopped. The harness
performs live discovery even with Monitor closed. The supported query language
works with YAML properties and filesystem metadata. Removing an approved
root removes its derived rows from the index.

Offline fixtures cover warm reads during admission waits, changed notes,
notification delivery on Windows, query semantics, unavailable folders, and
the embedded table. The operator guide records live Windows acceptance
separately.

Related [ADR-004 Scoped work](004-scoped-work.md),
[ADR-016 Headless commands](016-headless-application.md),
[ADR-039 Explorer discovery](039-background-explorer-discovery.md), and
[Bases operator guide](../operations.md#bases).
