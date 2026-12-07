---
kind: decision
scope: harness
status: accepted
reviewed: 2026-12-04
---

# ADR-053 Capture work in Markdown and track execution in the harness

## Context

On 2026-12-04 Marc and Codex agreed on a plain Markdown inbox for ideas,
fixes, features, and reports. Marc wanted Taskmaster-style subtasks and
dependencies and a readable progress history for later agents. Approved work
should continue without a Monitor panel open.

## Decision

We kept capture in `var/tasks/inbox.md` and stored tasks, dependencies,
operator rules, attempt references, and progress in local SQLite. The workspace
contains a fixed Inbox editor and a Tasks panel. The harness produces a Markdown
document per task and subtask from saved progress and results. Operators edit
briefs, add notes, and create or delete tasks through Tasks. One stored record
supplies the panel and the Markdown documents. Inbox processing commits tasks
and capture receipts before moving the processed file into a local archive.
The archive records which batch rotated if intake stops partway through. The
editor and intake share a file lock. Intake keeps the exact file it moved and
leaves a newly written inbox in place for the next pass.

The headless task orchestrator selects ready work under explicit operator rules.
An optional local model proposes briefs, subtasks, and dependencies. The task
record keeps the original note. The model's output cannot grant a worker access
or change the standing rules. The harness owns job admission and terminal
results. Each attempt pins the task revision and claims its exact job ID. Report
jobs send an approved Git snapshot to Office Pi. Codex fixes use a restricted
local session and managed worktree with a persisted submission receipt. The
service disables inherited integrations and checks the effective MCP server
list on thread start and resume. It publishes the result after saving it, and
the task stays available for operator review after either worker reports completion.

We considered using Taskmaster directly and using writable Markdown as the
execution store. Taskmaster's notes and generated files fit agent handoffs.
Its execution loop would introduce a second owner for work selection and
completion. Writable Markdown can serve one editor. Concurrent task edits and
worker updates need consistent claims, revision checks, and recovery across
processes. SQLite lets the existing editor and agent briefs remain Markdown.

## Consequences

Basic capture and task management work while the voice host is stopped.
Automatic intake and worker dispatch run with the headless host. Each execution
rule scopes one approved project and repository. Completed worker artifacts can
be reconciled after a restart. Interrupted attempts retain a receipt and require
operator action for another run. A requested Codex stop needs a confirmed
terminal state. If shutdown cannot finish recording an attempt within its
deadline, the next start can reconcile the durable receipt. A saved task
document can be regenerated from SQLite if a publication was interrupted.

Related [ADR-004](004-scoped-work.md), [ADR-019](019-office-pi-review.md),
[ADR-040](040-workspace-text-editors.md), [ADR-042](042-codex-task-worktrees.md),
and [ADR-049](049-authenticated-local-services.md).
See [Task planning](../operations.md#task-planning) for setup and verification.
[ADR-055](055-routed-task-planning.md) extends model placement to approved
completion workers and keeps existing local selections in scope.
