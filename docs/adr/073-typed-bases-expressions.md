---
kind: decision
scope: harness
status: accepted
reviewed: 2026-12-09
---

# ADR-073 Evaluate typed Bases expressions over the index

## Context

On 2026-12-09 Marc requested Obsidian compatibility for Bases formulas and
linked-note properties. Existing queries compiled a small expression subset
into SQLite. Linked-note lookups, typed values, and list expressions need
evaluation in the context of each row and its linked files.

## Decision

We kept Monitor and the CLI on one Python query engine. It parses and validates
Bases expressions and evaluates their typed values through SQLite's read-only
query connection. SQLite still selects, groups, sorts, and pages result rows.
Linked properties and outgoing references use the same committed index snapshot.
The crawler stores link fragments and embeds alongside the existing reverse
link index. Queries resolve relative links against the approved folder.

We considered expanding the SQL expression compiler or evaluating formulas in
WebEngine. The evaluator gives linked files, dates, and list variables one set
of semantics that can run with Monitor closed. The rendering layer receives
structured values and constructs the supported display elements.

## Consequences

The worker backfills outgoing references when it checks an existing folder.
Edits to linked notes become visible through the next committed index revision.
Formula evaluation has bounded work, including a timeout for regex matching.
Installed Obsidian round-trip checks and offline fixtures are listed in the
[Bases operator guide](../operations.md#bases).

Related [ADR-063](063-headless-markdown-bases.md) and
[ADR-072](072-edit-bases-source-files.md).
