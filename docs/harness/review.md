---
title: Implementation review
description: Architecture fitness and prioritized follow-up for the desktop, phone, routed model, and Office review changes.
kind: assessment
scope: harness
status: current
reviewed: 2026-11-30
---

# Implementation review

This review covers the changes after `6807bb0`, including the headless
controller, routed model settings and discovery, phone recovery and replay,
Office Pi review, managed completion runtimes, and the grouped desktop tabs.
The desktop and phone share call commands, a foreground slot, and a host-owned
SQLite session store. Typed and dictated turns use the same exchange and
delivery recovery code. The Qt tabs
only change the visible desktop page. The standalone playground and the
routed worker share a generation engine that runs without Qt. Office review
uses a separate background contract and saves a scoped report.
The [voice runtime](../architecture.md) describes the current wiring. The
[harness design](README.md) describes the intended responsibility boundaries.

## Fitness scorecard

| Concern | Fit | Evidence and risk | Recommendation |
|---|---|---|---|
| Functional fit | Good for the current workflows | Desktop and phone share the call contract with distinct recovery behavior. SST, TTS, Jevos, and text completion route independently. Office review has a bounded snapshot and report. | Keep the capability contracts separate. |
| Headless operation | Verified with fixtures | `Application`, completion, and review can import without Qt. The headless host uses `QCoreApplication` for the network adapters and Monitor socket. Monitor can reconnect during work. | Keep Qt widgets in the clients and verify physical phone and worker operation separately. |
| Separation of concerns | Partial | Model launching and protocol handling are separated from the UI. Routed forms still read controller internals, and `Harness` implements voice-specific resource policy. | Add small read methods for routed views and extract voice policy when changing admission. |
| Reliability | Failure paths covered by fixtures | Route retries reuse scoped receipts. Failed cleanup ends the claim and quarantines the affected capability. Discovery retries after a failed scan. | Watch for cleanup failures in Routing and restart the affected worker to restore its capability. |
| Resource admission | Verified within one worker | Admission applies the remaining estimate against free memory. Pi and completion share an account-scoped lock. Separate speech and Pi services still admit independently. | Verify concurrent speech and inference on each installed execution node before promising its capacity. |
| Operability | Adequate for the current setup | Operators can inspect routes, recent failures, and live model readiness. Installed profiles and native acceptance still depend on the node. | Report the selected runner's startup outcome and keep portable fixtures separate from installed-model checks. |
| Data scope and provenance | Good for one trusted deployment | Session turns retain effective profile snapshots and provider claims link by turn ID. Model workers receive bounded requests. Pi receives a bounded Git snapshot and saves report provenance. Phone replay is scoped to one active call. | Keep session backups private and review the access model before accepting independent tenants. |

## Fixed worker findings

### 1. Finish worker claims when cleanup fails

The worker settles the receipt as failed when cleanup cannot be confirmed.
It marks the affected capability as failed until restart and retains a
conservative memory allowance for it. Idle eviction handles failures per
capability so other cleanup can continue. The fixture asserts the terminal
receipt, retained allowance, and continued synthesis after STT cleanup fails.

### 2. Separate reserved memory from observed use

Managed runtimes report their owned process IDs after startup. The worker
samples their working set and dedicated VRAM on both sides of the free-capacity
reading, then credits the smaller observation against the corresponding cold
reservation. Pending loads, warm-job incremental estimates, and unknown
measurements retain their allowances. Non-speech work preserves the active
voice reserve. In a fixture based on the SenseNova measurements, Vulkan SST
was admitted once owned memory was observed at 4,722 MiB free VRAM. The same
fixture kept the full reservation before observation and protected the voice
reserve from Jevos. Pi startup and speech still admit separately across services.

An isolated Office PC worker also admitted a Vulkan SST reservation while
SenseNova was running. It measured 6,860 MiB of dedicated VRAM for the model
and 4,540 MiB free on the RTX 5070 Ti. This check exercised admission with a
real model process and synthetic text.

### 3. Recover after catalogue refresh errors

The caller discards a finished future before reading it and schedules a
retry after a failed refresh. A completion scan can fail independently of
speech or peer discovery. Both the caller and worker keep the last completion
catalogue visible with a stale marker. Automatic placement skips stale
completion offers, and the worker holds new completion claims until its scan
recovers. Fixtures verify retry after a failed future and after an inventory
error at each boundary.

## Remaining improvements

### Carry stable identities across delivery and execution

**Suggestion.** Per-turn claims now store the original provider display label
in `call.py:106` and `state.py:146`. That label helps reconcile a turn after
restart. It lacks a stable non-secret reference to the destination, which
matters when a profile or wrapper is replaced. `harness.py:390` also keeps
the `reply.generate` claim open through playback, so a sink failure can mark
the reply job failed after delivery was confirmed. Store a durable provider
reference and report connector and playback outcomes separately. Keep the
existing one-shot send, phone recovery, and desktop reconciliation behavior.

**Suggestion.** `node_worker.py:319` sizes a completion claim from one
catalogue while `completion_runtime.py:42` resolves the offer again at launch.
A refreshed catalogue can bind the same alias and backend to another configured
source with a different estimate. Pin the target to the claim or revalidate
the profile and reservation when an offer changes. Record a sanitized startup
failure against the selected offer so discovery shows executable readiness.

### Keep controller and harness dependencies small

**Suggestion.** `lfm3_playground.py:285` reads `application.placement` and
`application.completion_preferences` directly. Expose the saved route, model,
and generation settings through one application read method. Keep form edits
and display state in the view. The new grouped navigation already stays in
the desktop layer.

**Suggestion.** `CallWork.activity()` uses private scheduler state to enforce
voice-specific priority. Keep claims in the harness and pass voice policy in
through the call boundary when touching admission. The current single foreground
slot and latest pending score fit this deployment. A separate scheduler or
process solely for presentation would add coordination without addressing the
observed failures.

**Nit.** Supply the model label, backend, and measurement scope with model
observations. The monitor's `model_text()` currently decodes positional
fields and repeats labels from the model adapters.

## Verification and cleanup order

The worker fixtures cover a model close that throws, a second reservation after
a measured load, and an inventory scan that fails once and recovers. The
managed loopback fixture checks process ownership and release independently of
installed models. Preserve the transport and scope fixtures while tightening
the remaining boundaries.

- The Windows and Linux contract workflow runs `test_harness_contract.py`,
  `test_call.py`, `test_application.py`, `test_node_placement.py`,
  `test_completion.py`, and `test_review.py`. These cover durable claims,
  scoped reports, delayed results, routing, cancellation, and headless generation.
- The application fixture uses the same controller for headless desktop and
  phone calls. It checks shared-slot admission, receiver disconnect, explicit
  session transcript and completed-message handoff, and the delivery guard.
- `test_state.py`, `test_provider.py`, `test_llm.py`, `test_office.py`,
  `test_decisions.py`, and `test_window.py` cover adjacent boundaries in the
  Windows fixture suite. Add focused connector and office regressions to CI
  when changing those contracts.
- `test_phone.py`, `test_lfm3_playground.py`, and `test_window.py` cover the
  phone transport, replay, standalone playground, and desktop tab behavior.
  The installed model and Pi timings in the operator guide are separate live
  smoke results. Physical phone and provider checks have their own acceptance.

The desktop currently uses decision scores for observation. The delayed-result
fixture verifies later-turn adoption with an opted-in local connector. Using
findings in real replies needs an explicit workflow and operator activation.
See the [architecture diagrams](diagrams.md) and
[operator acceptance](../operations.md#verification).
