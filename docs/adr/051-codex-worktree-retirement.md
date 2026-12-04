---
kind: decision
scope: codex
status: accepted
reviewed: 2026-12-04
---

# ADR-051 Manage local Codex worktree retirement explicitly

## Context

Isolated tasks accumulate checkouts after their turns end. Marc wanted an
entry point for saved Codex sessions and a way to identify and remove
checkouts after reviewing the work.

## Decision

On 2026-12-04 Marc and Codex agreed to put saved sessions and local worktree
inventory in Session Manager. The local Codex service checks ownership and
Git state, coordinates with turn admission, and records the operator's
removal claim before invoking Git. It keeps the branch and session reference
after removal. Monitor reads conversation history from the Codex profile
without resuming the thread in the retired folder.

We considered removing checkouts when a turn ends. An idle task can still have
work awaiting review or operator edits. We also considered removing a checkout
as part of deleting a conversation. A deleted transcript can still leave
changes on disk that the operator needs to review. Each mutation has its own
confirmation and outcome.

## Consequences

The manager can flag candidates using the source checkout's current Git HEAD.
Commits with a different ancestry, including squash-merged changes, need
operator review. The inventory estimates the size of checkout files. It
reports missing, unsafe to inspect, and unmatched paths for inspection.
A removed checkout leaves the conversation available for reference and a Git
branch available for further use. Office PC browsing and reconnection use
the existing remote session contract.

See [ADR-042](042-codex-task-worktrees.md) and the [operator guide](../operations.md#manage-codex-sessions-and-worktrees).
