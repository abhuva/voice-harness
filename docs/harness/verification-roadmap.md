---
title: Safety and verification roadmap
description: Recommended implementation order and acceptance criteria for Voice Harness.
kind: plan
scope: harness
status: proposal
reviewed: 2026-12-05
---

# Safety and verification roadmap

Start with two small pilots that can proceed independently. Prioritize the
safety pilot before expanding unattended patch work. The verification pilot
makes a core voice workflow repeatable and gives later changes a common
evidence format. [Agent safety review](agent-safety-practices.md) ·
[Verification practices review](verification-practices.md)

## Safety for unattended patch tasks

| Order | Work | Evidence to advance |
|---|---|---|
| 1. Measure the installed boundary | Exercise the normal Windows **Tasks → background Codex patch** path with a disposable repository, two worktrees, a synthetic host-only marker, and a controlled endpoint. Reuse the service fixtures for authorization, Stop, and restart. Use the actual runtime for process containment. | The task edits its assigned worktree and runs a normal fixture test. The test process and its child are blocked from reading the marker, writing into the sibling checkout or protected Git metadata, and connecting to the disallowed endpoint. A control outside the boundary confirms that the endpoint is reachable. Record the observed results for the tested execution mode. |
| 2. Choose the supported boundary | If the installed path misses a criterion, assess the existing Enclave candidate against the same tests through the background-task entry point. Keep network and workspace scope explicit. Document the selected boundary and its acceptance evidence in the decision record. | The selected mode passes the same checks. If its required policy is unavailable or cannot be verified, the task surfaces an actionable failure before dispatch. Ordinary tasks can still be stopped, reopened, and reviewed through Monitor. |
| 3. Tie evidence to review | Show the worker's terminal status, the verification result, and operator acceptance in the task record. Bind verification to the exact revision or diff reviewed. Keep authority to push, deploy, or send an external message at the boundary that owns that action. | Failure, timeout, skipped checks, and stale evidence are distinguishable from a pass. Review can identify the checked patch and the applied execution policy. |

[Codex runtime and Enclave pilot procedure](../codex-runtime.md#enclave-pilot) ·
[Enclave decision record](../adr/043-pilot-enclave-codex.md) ·
[Authenticated services and job owners](../adr/049-authenticated-local-services.md)

## Verification of harness workflows

| Order | Work | Evidence to advance |
|---|---|---|
| 1. Map and verify the Monitor call journey | Add a short feature-map entry describing how the operator starts, reconnects to, and stops a call, and how to prove each stage. Reuse the Monitor reconnect fixture and the bounded Windows test runner with synthetic adapters and disposable state. | The same call ID remains active across reopening Monitor. The UI shows the host's current stage, Stop produces a durable terminal record, and another call can acquire the foreground slot. Capture a sanitized stage trace. Once stable, put the smallest repeatable scenario in Windows PR checks. |
| 2. Cover delivery recovery | Use the real persistence code and a fake provider. Start with cases around restart between confirmation and claim cleanup, duplicate submission, and late completion or cancellation. | Confirmation remains visible after restart, a repeated submission resolves to its saved receipt, and an uncertain effect stays available for operator review without a second send. Consider a small TLA+ model if the event-order table becomes hard to reason about. Turn useful counterexamples into implementation fixtures. |
| 3. Enforce stable contracts | Add a narrow dependency check for the call and job core. Run the same behavior checks against current and replacement capability adapters, then prove a representative operator journey through the replacement. | The dependency check protects the relevant Qt, UI, and device boundaries. Both adapters meet the contract for success, failure, cancellation, terminal status, and late results. |
| 4. Establish a performance baseline | Measure cold and warm runs on a named Windows host and model, with the call alone and with competing approved work. Reuse existing admission and profiler telemetry. | The baseline identifies the hardware, route, model, fixture, and measured call timings. Use the observed variation to set any later regression threshold. |

[Current verification commands and installed acceptance](../operations.md#verification) ·
[Durable delivery and phone receipts](../adr/050-durable-session-receipts.md)

## Evidence for both pilots

Record the revision, scenario, execution mode, and observed result. Label a
fixture run and an installed-system run explicitly. Prefer assertions against
command responses and durable records, with a short stage trace for review.
Add a screenshot when the visual outcome is part of the check. Keep artifacts
synthetic and sanitized. Use the existing explicit approval process for any
separate live Kindroid acceptance run.
