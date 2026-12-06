---
kind: decision
scope: harness
status: accepted
reviewed: 2026-12-05
---

# ADR-061 Index committed source for Code Graph

## Context

Marc requested a headless code index and a Monitor view for examining imports,
function relationships, and architecture findings. A commit supplies a stable
input for review and avoids revisiting files while the operator is editing.

## Decision

Resolve a local Git ref once and read the selected commit's tree and blobs.
Index Python in `src/voice_harness` and `tests` for the first implementation.
Parse each file independently and reuse facts for unchanged Git blobs.
Resolve relationships against the complete tree of each indexed commit.
Publish the graph, covering the whole selected scope, in one SQLite
transaction. Monitor owns one background build per checkout through a local
lease. It retains the last build status separately from snapshots and stops
accepting cancellation when publication starts. The same indexer runs without
Monitor through its CLI.

The panel draws a deterministic module layout and precomputed routes on one
canvas. Focused graphs show a bounded neighborhood. Ordinary panel controls
provide search, source navigation, and paged relationship details. File
Explorer passes a path as a focus hint. The viewer reads source excerpts from
the indexed blob so the displayed lines match the selected graph.

## Consequences

The index is local to the checkout. The first implementation reports static
relationships, inferred receiver calls, and unresolved sites. The operator
can inspect direct import violations and cycles, compare commits, and review
private functions with no indexed callers. Source excerpts depend on the
local Git objects still being available.

## Verification

`test_code_graph.py` exercises committed-source isolation, blob reuse,
relinking unchanged callers, lexical resolution, findings, and cancellation.
`test_workspace.py` exercises the embedded panel from indexing through
navigation to a committed import site. For installed Windows acceptance,
open Code Graph on a known commit, pan and zoom, inspect an import site, and
compare it with a second indexed commit.

[Code Graph operator guide](../operations.md#code-graph) ·
[ADR-039 File Explorer discovery](039-background-explorer-discovery.md)
