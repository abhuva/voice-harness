---
name: verify-codex-session
description: Verify Voice Harness Codex session reconnects, interrupted turns, and isolated Git worktree behavior in Monitor. Use when changing or diagnosing the Codex panel, session service, or worktree lifecycle.
---

# Verify Codex sessions

Read the [Codex runtime verification guide](../../../docs/codex-runtime.md#verification)
and choose the fixture that exercises the changed behavior. Run the targeted
Codex tests with `scripts/test.ps1 -Pattern test_codex.py`.

- For reconnects, follow the same session through a panel close or a service
  restart, whichever the change affects. Verify the retained thread,
  transcript, turn status, and pending approvals against the runtime guide.
- For isolated tasks, use a disposable Git project. Run two tasks that edit
  the same committed file, then reopen each from Session Manager and check
  its path, branch, base commit, and independent staging.
- Record fixture results separately from visible Monitor or Office PC
  acceptance. The [operator guide](../../../docs/operations.md#codex-sessions)
  has the steps for each execution host.
