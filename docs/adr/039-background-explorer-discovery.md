---
kind: decision
scope: operator-interface
status: accepted
reviewed: 2026-12-02
---

# ADR-039 Discover local folders in the background

## Context

Marc wants File Explorer to open quickly on folder trees with 100,000 or more
files. The original explorer waited for each requested directory and gave every
unvisited folder an expansion affordance. A warm start should show saved rows
with their verification state and give a folder click priority over background
work.

## Decision

Marc and Codex agreed to put discovery in a headless Python module owned by the
Monitor process. The module owns scan queues, filesystem checks, scheduling,
navigation, freshness, and the paged projection. The embedded browser sends
navigation actions and subscribes to revisions of the projection. It renders
100 entries at a time for each expanded branch and for the selected file list.

The headless module keeps a device-local SQLite snapshot of completed directory
listings and folder probes. It publishes a directory listing in one transaction
so interrupted checks leave the last complete rows readable. It restores the
last approved local root and each pane's navigation with a new selection token.
The live path check from [ADR-038](038-local-workspace-file-explorer.md) still
gates files passed to Windows.

A dedicated worker handles explicit checks. A second worker restores the
selected directory and expanded branches, then probes visible subfolders. A
probe checks one directory for subfolders and counts its direct files in the
same pass. It stores the count and subfolder flag. Requests for the same
in-flight listing share the result. Root changes cancel queued work and
discard old results.

We considered a complete startup walk, pure on-demand reads, and a separate
indexing service. A startup walk ties first use to total tree size. Pure
on-demand reads throw away work across restarts. A separate service would keep
scanning after Monitor exits and adds a process lifecycle. Current requirements
are met by workers inside Monitor and a cache readable across launches.

## Consequences

The explorer can show saved branches before touching the selected tree. It
keeps known counts and cached rows through scan failures. Verification reflects
a completed check at a point in time. Selecting or refreshing a folder
revalidates it. Discovery follows the portion of the tree the operator browses.
The cache and saved navigation contain local paths and filenames and belong in
the ignored runtime directory.

## Verification

Offline fixtures cover a blocked cold scan, a warm restart, click priority,
failed refresh, and paging a synthetic listing of 100,001 files. The embedded
window fixture covers folder states, navigation, and the native open gesture.
For live operator acceptance, open a large local tree, restart Monitor, and
check that saved rows are usable during verification and that a folder click
gets a fresh result while background work continues.
