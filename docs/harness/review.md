---
title: Implementation review
description: Current architecture boundaries, verification, and remaining gaps.
kind: assessment
scope: harness
status: current
reviewed: 2026-12-02
---

# Implementation review

Monitor presents the voice host's commands and snapshots in Trellis. Desktop
and phone work share call commands, a foreground slot, and a host-owned
session database. The local Codex service has its own lifecycle, and Office
PC can host its own Codex sessions. Office Pi review uses a separate
background contract for Git snapshots and scoped reports.
[Voice runtime](../architecture.md) · [Codex runtime](../codex-runtime.md) · [Harness design](README.md)

## Fitness scorecard

| Concern | Fit | Evidence and risk | Recommendation |
|---|---|---|---|
| Functional fit | Good for the current workflows | Desktop and phone share the call contract with distinct recovery behavior. SST, TTS, Jevos, and text completion route independently. Codex admits one active turn per session, and Office review uses a bounded snapshot and report. | Keep the capability contracts separate. |
| Headless operation | Verified with fixtures | The voice host uses Qt Core for network adapters and Monitor IPC. Monitor can reconnect during work. The separate Codex service can continue a turn after its panel closes and reconnect a client to a pending approval. | Verify native devices and live Tailnet deployments separately. |
| Separation of concerns | Good for the current workflows | Trellis renders host snapshots and pages saved sessions and profiles through explicit queries. Both playground entry points delegate generation and history to headless code. The harness owns voice scheduling and records connector and playback outcomes independently. | Keep runtime policy at the controller and scheduling boundaries. |
| Reliability | Failure paths covered by fixtures | Route retries reuse scoped receipts. Failed cleanup ends the claim and quarantines the affected capability. Discovery retries after a failed scan. | Watch for cleanup failures in Routing and restart the affected worker to restore its capability. |
| Resource admission | Verified within a worker | Admission applies the remaining estimate against free memory. Pi and completion share an account-scoped lock. Codex turn admission belongs to its session service. | Verify concurrent workloads on the installed execution node before promising capacity. |
| Operability | Adequate for the current setup | Nodes separates Tailnet presence from worker telemetry. Timeline, Log, and Diagnostics show stage history, job outcomes, and measurements. Codex reports startup failures and pending approvals. | Preserve operator-visible failure stages and separate fixtures from live acceptance. |
| Data scope and provenance | Good for one trusted deployment | Voice turns retain effective profile snapshots. Workers receive scoped requests. Pi receives a Git snapshot and records report provenance. Phone replay is scoped to a call. Codex stores thread references and bounds remote directory choices. | Keep credentials and session backups private. |

## Worker behavior

### 1. Finish worker claims when cleanup fails

The worker settles the receipt as failed when cleanup cannot be confirmed.
It marks the affected capability as failed until restart and retains a
conservative memory allowance for it. Idle eviction handles failures per
capability so other work can continue.

### 2. Separate reserved memory from observed use

Managed runtimes report their owned process IDs after startup. The worker
samples their working set and dedicated VRAM on both sides of the free-capacity
reading, then credits the smaller observation against the corresponding cold
reservation. Pending loads, warm-job incremental estimates, and unknown
measurements retain their allowances. Non-speech work preserves the active
voice reserve. [Shared GPU admission](../adr/022-node-model-discovery.md)

### 3. Recover after catalogue refresh errors

The caller discards a finished future before reading it and schedules a
retry after a failed refresh. A completion scan can fail independently of
speech or peer discovery. Both the caller and worker keep the last completion
catalogue visible with a stale marker. Automatic placement skips stale
completion offers, and the worker holds new completion claims until its scan
recovers. Fixtures verify retry after a failed future and after an inventory
error at each boundary.

## Remaining improvements

### Show executable readiness at discovery

The node worker pins the completion target to its reservation. Record a
sanitized startup failure against the selected offer so discovery can show
whether that configuration launched successfully.

## Verification

The Windows and Linux contract workflow covers durable claims, scoped
reports, delayed results, routing, cancellation, and headless generation.
Windows fixtures also exercise the Monitor socket and workspace, worker
telemetry, working layout recovery, named layout saves, and Codex session
operation. Physical devices, enrolled workers, and Office PC Codex have
separate live acceptance steps. [Operator verification](../operations.md#verification)

The JevOS panel shows decision scores for observation. The delayed-result
fixture verifies later-turn adoption with an opted-in local connector. Using
findings in real replies needs an explicit workflow and operator activation.
See the [architecture diagrams](diagrams.md) and
[operator acceptance](../operations.md#verification).
