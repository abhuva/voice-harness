---
kind: decision
scope: codex
status: accepted
reviewed: 2026-12-02
---

# ADR-042 Give isolated Codex tasks their own Git worktree

## Context

Two Codex sessions ran in different Monitor panels against the same checkout.
Their edits and staging accumulated together and went into one commit. Marc
wanted independent parallel edits and a way to review each task separately.

## Decision

On 2026-12-02 Marc and Codex agreed to add an explicit isolated-task action.
The Codex service on the selected machine owns the worktree and persists the
task's source repository, base commit, branch, and execution directory. It
records the plan before asking Git to check out the committed files. Remote
requests name a registered source repository, and the service assigns the
managed path.

Each task has a dedicated branch and worktree for all its turns. Monitor
shows the branch, base commit, and actual directory. The service verifies the
saved checkout and branch before resuming the session. A pending setup can
retry from its recorded base. If Git left a checkout that requires review, the
service preserves the operator's files. Worktrees survive panel closure and
service restart so the operator can review and commit the results.

We considered asking operators to create and select their own worktrees for
each session. This works with the existing directory picker and depends on
the operator managing the checkout and recording the base. Separate clones
would give every task its own Git metadata and duplicate repository history.
Linked worktrees share Git metadata and give each task independent files and
staging. A sandbox such as Eclipse Enclave can be evaluated separately at the
App Server execution boundary.

## Consequences

The source checkout needs an existing commit and Git must be available to
the Codex service. The new checkout comes from the recorded commit, so local
runtime data and uncommitted changes stay with the source checkout. Each
task still runs under its configured Codex access mode.

Offline fixtures create two worktrees in parallel, send adjacent tasks that
edit the same file differently, and verify independent staging and commits.
They also check interrupted setup and reconnection after restart. Visible
Windows acceptance uses two panels with a disposable repository.

Related [ADR-037](037-headless-codex-sessions.md) and
[Codex runtime](../codex-runtime.md).
