---
kind: decision
scope: harness
status: accepted
reviewed: 2026-12-09
---

# ADR-072 Edit Bases source files from Monitor

## Context

Marc requested the Bases table workflow used in Obsidian, including per-view
column layout, inline Markdown property editing, and suggestions from values
already used in the folder. The headless index and saved query contract in
[ADR-063](063-headless-markdown-bases.md) already treat disk files as the source.

## Decision

Monitor saves visible column order and widths to the selected table view's
`order` and `columnSize` fields in the `.base` file. A cell edit updates a
single YAML property in an approved Markdown file. Monitor uses the shared
document lock and revision-checked replacement. Layout edits check the opened
Base revision. Cell edits check the property's revision against the latest
file so intervening edits elsewhere in that note can be carried forward.

Autocomplete reads distinct values for the same property in the approved
folder's index. The headless worker continues to discover disk changes and
publish index updates. Its index and query interfaces retain their existing
responsibilities.

## Consequences

The layout travels with the Base between apps. Suggestions and computed
results catch up when the worker indexes the saved Markdown. Fixture and
installed acceptance are documented separately in the [Bases operator
guide](../operations.md#bases).
