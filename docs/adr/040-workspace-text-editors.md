---
kind: decision
scope: operator-interface
status: accepted
reviewed: 2026-12-02
---

# ADR-040 Autosave edits to local text files

## Context

Marc requested dockable Markdown and plain-text editors opened from File
Explorer. Markdown needs an editable source and a rendered view. Edits should
save to the file after a short pause and show their save status.

## Decision

Marc and Codex agreed to open supported text files in their own Trellis
panels. Markdown uses Monitor's text-only DOM renderer for preview. Using
the renderer keeps source text inert and gives the preview the same basic
formatting as Monitor chat. The file editor supports UTF-8 up to 1 MiB.

The headless editor module authorizes the initial open against the active
local explorer root. It issues a session handle for that specific entry and
revalidates the path on every read and write. An open editor retains its
entry when the explorer moves to another root. The authenticated loopback
API sends text and a content revision. A save compares the current revision,
then replaces the file atomically from a staged copy in the same directory.
The save preserves the UTF-8 BOM and uses the existing first line ending for
the edited text. A detected external change pauses autosave and retains the
draft until the operator chooses how to proceed.

Monitor instances share a per-file lock through the revision check and
replacement. Other editors manage their own writes, so a change made during
the final replacement can still race the save.

The frontend owns the textarea, preview, and save status. It coalesces
keystrokes and sends saves sequentially. Closing an editor or exiting Monitor
flushes pending edits and asks before discarding a draft if a save fails.
Editor panels are session-scoped and omitted from saved workspace layouts.

Rendered links send their destinations to the headless editor for resolution.
A relative path is resolved from the source note and checked against its
original explorer root. The editor uses a shared file handle to focus an open
panel or open a new panel. The module returns separate routes for heading
jumps, other local documents, and HTTP or HTTPS addresses. The preview
dispatches local documents and web addresses to distinct viewer callbacks.
Viewers can use these targets without changes to Markdown parsing.

Codex transcripts also open supported local text files. On link activation,
Monitor obtains the working directory from the authenticated local Codex
service for that session and grants a document handle only for a file within
that directory. HTTP and HTTPS links keep the browser handoff.

We considered handing every file to Windows, using an embedded rich-text
editor, and persisting open documents in named workspace layouts. An internal
source editor supplies the requested modes while keeping Markdown source
editable. Session-scoped panels keep file access tied to a live open action
and keep drafts and file attachments outside layout settings.

## Consequences

An editor change writes to the original local file. Switching workspaces
can close a panel while its pending save finishes. A failed save keeps the
draft in the current Monitor session. Closing the application depends on
the pending saves settling or the operator confirming discard.

## Verification

Offline fixtures cover authorized opens, UTF-8 BOM and CRLF preservation,
retrying a completed save, and conflicts with external writes. The embedded
window fixture covers single-click opening, rendered Markdown, autosave, and
flushing the last edit on close. Live operator acceptance uses a disposable
Markdown and text file in a chosen local folder.
