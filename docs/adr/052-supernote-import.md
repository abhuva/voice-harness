---
kind: decision
scope: operator-interface
status: accepted
reviewed: 2026-12-04
---

# ADR-052 Import Supernote notebooks into Monitor

## Context

On 2026-12-04, Marc asked Codex to implement a simple way to pull a handwritten
Nomad notebook into Monitor when he was ready. The first version uses the local
Wi-Fi connection.

## Decision

We chose a read-only Browse & Access adapter because it can list and fetch
notebooks already on the tablet. On an explicit operator command, a headless
workflow claims one operation for the inbox, starts work in the background,
and publishes progress and results through Monitor's authenticated loopback
API. It persists interruption information. The Trellis panel presents that
state and issues commands. The workflow can run with the voice host stopped.

A bounded child process renders the first page before the workflow publishes
the import. This gives the format parser a replaceable boundary and a deadline.
SQLite stores the original notebook, source address and path, content digest,
import time, and cached pages. A successful reimport records completion,
replaces the local revision, and invalidates its old cached pages in one
transaction. The workflow uses the local CPU to render other page images and
extract embedded recognition text on demand, with one job per inbox.

We considered NetVirtualDisk over WebDAV. It adds an always-reachable share
and its documented workflow starts by opening a file on that share. The timing
of its automatic uploads during notebook editing still needs device acceptance.
The [Browse & Access approach](https://support.supernote.com/en_US/wi-fi-transfer)
works for an existing notebook and requires only the tablet and the Windows PC.
The [WebDAV workflow](https://ib.supernote.com/x2/X2_V3.25.39_EN.pdf#page=120)
remains an option for a future automatic import.

## Consequences

The operator enables Browse & Access before browsing or downloading. Its
unauthenticated HTTP connection is scoped to the entered private Wi-Fi address.
The adapter follows selections from one folder listing at a time and the store
uses its own local identifiers. The first-version parser supports intrinsic
recognition text. The handwriting remains visible as a page image.

See [Trellis workspace](030-trellis-workspace.md), [File Explorer](038-local-workspace-file-explorer.md),
and [operator steps and verification](../operations.md#import-a-supernote-notebook).
