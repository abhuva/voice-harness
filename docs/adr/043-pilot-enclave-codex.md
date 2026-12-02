---
kind: decision
scope: codex
status: proposed
reviewed: 2026-12-02
---

# ADR-043 Pilot Eclipse Enclave at the Codex App Server boundary

## Context

Managed Git worktrees let Codex tasks edit and stage files independently.
Marc approved a second stage to test containment of the processes running in
those worktrees. The service needs the App Server's structured events,
approval requests, and turn receipts to keep the Monitor workflow.

## Proposed decision

Pilot Enclave with a disposable Linux filesystem and its Docker gateway.
Mount one linked worktree writable and its Git metadata read-only, with
fresh Enclave state and synthetic credentials and fixtures. Keep session
ownership, worktree provenance, and turn admission in the Codex service.

We considered launching App Server through the standard Enclave foreground
command. Its terminal transport would mix terminal output with the service's
JSONL stream. The pilot starts the sandbox separately and attaches the App
Server through Docker's byte streams under Enclave's non-root agent account.
The host controls sandbox startup and cleanup.

## Evidence required

The pilot must initialize a real App Server, drive a synthetic turn through
the existing service API, reconnect with its pending approval intact, and
exercise Stop and session restoration. It must observe writable task files,
read-only Git metadata, and blocked access to a synthetic sibling checkout,
host-only marker, and non-allowlisted domain. Review a separate authenticated
run before offering an Enclave execution mode for normal Monitor tasks.

## Pilot result

On 2026-12-02 the pilot passed on Ubuntu 24.04.5 under WSL2 with Docker
29.1.3 and Enclave `1.0.1-29-g23551d8`. It confirmed the mount and DNS
checks and initialized a signed-out Linux Codex App Server over JSONL. The
embedded Windows Monitor opened a session backed by the synthetic App
Server in the same sandbox, reloaded while approval was pending, and
interrupted the turn from **Stop**. The Linux service fixture also verified
approval, writing to the task worktree, and session restoration after
restarting the service.

Related [ADR-037](037-headless-codex-sessions.md),
[ADR-042](042-codex-task-worktrees.md), and
[Enclave worktree metadata](https://github.com/eclipse-enclave/enclave/blob/main/docs/mounts.md#worktree-metadata).
