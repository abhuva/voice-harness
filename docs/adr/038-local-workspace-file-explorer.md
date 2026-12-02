---
kind: decision
scope: operator-interface
status: accepted
reviewed: 2026-12-02
---

# ADR-038 Browse local files through Monitor

## Context

The operator wants a folder-only tree and a separate list of the selected
folder's files in one dockable panel.

## Decision

Monitor owns the explorer independently of the voice host and the Codex
service. Its authenticated loopback API lists one directory at a time
relative to the active local root. The root defaults to the Monitor checkout.
The native Windows folder picker changes it for the current launch.
Follow-up listing and open requests carry the root selection identifier so a
request from an earlier selection cannot act on the new root.

The embedded window hands a selected file to Windows on an explicit
operator gesture. Directory listings and open requests use the same path
checks. The browser receives names for navigation and display.

## Consequences

Tree branches load on demand. The explorer can run while the voice host
and Codex service are stopped. Office PC file browsing would require its
own service contract and root authorization.

See [File Explorer](../operations.md#file-explorer) and
[ADR-031](031-embedded-monitor-window.md).
