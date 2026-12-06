---
title: Verification practices for Voice Harness
description: Lauren Tan's verification techniques and how they apply to the harness.
kind: assessment
scope: harness
status: proposal
reviewed: 2026-12-05
---

# Verification practices for Voice Harness

Lauren Tan's *All Code Is Slop (Except Mine)* describes how the Grok Bot team
makes coding-agent work easier to trust. Repeated mistakes become API
constraints or executable checks. Agents exercise the running app and produce
evidence a reviewer can inspect. Runtime tests, model checking, and proofs
answer different questions about the result. Tan reports roughly 11,000
production PRs in one month and a revert rate around 0.5%. Reverts measure
rollbacks, and defects fixed in later PRs can fall outside that count.
[Talk and transcript](https://ai.engineer/talks/O_zcc6Xl12g-all-code-is-slop-except-mine)

## The techniques on the slide

At 12:30, Tan argues that coding agents reduce the work required to write and
maintain established verification techniques. The slide redraws Cindy
Sridharan's chart. These are all 42 entries in screen order. Monitoring
appears in both Release and Post Release.
[Video at 12:30](https://www.youtube.com/watch?v=O_zcc6Xl12g&t=750s) ·
[Timestamped frames](https://shared.btbytes.com/2026/all-code-is-slop-except-mine.html#s34) ·
[Sridharan's post](https://x.com/copyconstruct/status/2118539184654938154)

![Slide showing pre-production, deploy, release, and post-release verification techniques](lauren-tan-slide-12m30s.jpg)

| Phase | On-screen techniques |
|---|---|
| Pre-production | Unit tests, Functional tests, Component tests, Fuzz tests, Property based tests, Formal verification, Static analysis, Mutation tests, Coverage tests, Benchmark tests, Contract tests, Lint tests, Acceptance tests, Regression tests, Smoke tests, Usability tests, UI/UX tests, Penetration tests, Threat modeling, Performance tests |
| Deploy | Integration tests, Tap compare, Load tests, Shadowing, Config tests, Soak tests |
| Release | Canarying, Monitoring, Traffic shaping, Feature flagging, Exception tracking |
| Post Release | Teeing, Profiling, Logs/events, Chaos testing, Monitoring, A/B tests, Tracing, Dynamic exploration, Real user monitoring, Auditing, Oncall experience |

Tap compare compares responses from old and new implementations given the
same requests. Shadowing mirrors traffic to a candidate while the active
version still serves users. Teeing can duplicate traffic to an instrumented
instance for diagnosis. Soak tests look for degradation over sustained load.
For Voice Harness, a local comparison can feed the same synthetic PCM or
fixture request to two adapters and compare contract outcomes. Provider
delivery uses a single authorized path.
[Testing in Production, the Safe Way](https://copyconstruct.medium.com/testing-in-production-the-safe-way-18ca102d0ef1)

## Tools from the talk

| Tool | How it was used | Source |
|---|---|---|
| pstack | Tan's Cursor plugin includes skills to create and maintain repo-local runtime and formal verification. Its statechart skill makes modeled user transitions and counterexamples readable for review. | [Plugin](https://github.com/cursor/plugins/tree/main/pstack) · [Runtime skill](https://github.com/cursor/plugins/blob/main/pstack/skills/create-verification-skill/SKILL.md) · [Formal skill](https://github.com/cursor/plugins/blob/main/pstack/skills/create-formal-verification-skill/SKILL.md) · [Statechart](https://github.com/cursor/plugins/blob/main/pstack/skills/statechart/SKILL.md) |
| Feature map and app-driving CLI | The map records how a user reaches features and what demonstrates success. The CLI drives the running Electron app and captures evidence. The public fictional example documents the interface and map. Its driver implementation is omitted. | [10:37 demo](https://www.youtube.com/watch?v=O_zcc6Xl12g&t=637s) · [Tan's example](https://github.com/poteto/verification-skill-example) · [Chrome DevTools Protocol](https://github.com/ChromeDevTools/devtools-protocol) |
| Dune | Grok Bot's internal Electron client framework encodes constraints such as feature organization, separated main and renderer imports, and restricted use of React effects. The talk describes its design. | [4:58 demo](https://www.youtube.com/watch?v=O_zcc6Xl12g&t=298s) |
| TLA+ and Lean | The team modeled cross-device notification flows with TLA+ and used Lean to check properties of its custom list virtualization algorithm. | [10:49 demo](https://www.youtube.com/watch?v=O_zcc6Xl12g&t=649s) · [TLA+ tools](https://github.com/tlaplus/tlaplus) · [Lean 4](https://github.com/leanprover/lean4) |
| Bombadil | Antithesis's property-based UI test tool explores action sequences and checks invariants. The team used it to find UI bugs. | [11:34 demo](https://www.youtube.com/watch?v=O_zcc6Xl12g&t=694s) · [Bombadil](https://github.com/antithesishq/bombadil) |
| Grok Bot and Cursor Projects | The release routine triggers app exploration and coordinates fixes through PRs. Tan illustrates the workflow with its release report. | [16:18 demo](https://www.youtube.com/watch?v=O_zcc6Xl12g&t=978s) |

## How Voice Harness compares

This assessment uses the source, fixture definitions, CI configuration, and
operator guide at revision `d50f002`. Installed Windows behavior, physical
devices, enrolled workers, and provider behavior have separate acceptance
steps. [Harness design](README.md) · [Implementation review](review.md) ·
[Operator verification](../operations.md#verification)

| Area | Existing evidence | Weakness or open question |
|---|---|---|
| Enforceable boundaries | The harness owns job claims and admission. Call order lives in the workflow. Desktop and phone issue shared commands, while workers and providers expose smaller contracts. The headless CI job exercises several of those contracts on Windows and Linux. [Shared commands](../adr/016-headless-application.md) · [Scoped work](../adr/004-scoped-work.md) | The reviewed CI workflow exercises behavior. It has no explicit import-direction gate for the core modules. A narrow check could keep the call and job layers clear of Qt, workspace presentation, and native device implementations as the controller grows. |
| Recovery and authorization | Fixtures cover a provider confirmation surviving a restart before claim cleanup, phone receipt deduplication, stale results scoped to their originating call, and a lost worker response reusing a job. [Durable receipts](../adr/050-durable-session-receipts.md) · [Worker job ownership](../adr/049-authenticated-local-services.md) | Those scenarios give good starting points for checking more event orders. Compose stop, restart, duplicate submission, and late completion around one durable transition and verify the resulting ownership and visible status. |
| Capability replacement | The delayed-result fixture runs a local connector during a call and checks that a later turn uses a scoped result once. Routing fixtures exercise local and remote capability adapters and response recovery. [Scoped work](../adr/004-scoped-work.md) · [Model placement](../adr/017-tailnet-model-placement.md) | For a new adapter, run the same capability checks against both implementations and prove an operator journey through the new route. A useful contract includes cancellation, terminal status, and late-result behavior alongside the successful result. |
| Runtime evidence | Existing Qt tests drive Monitor controls, and a fixture reconnects Monitor during synthetic work. The operator guide describes visible Windows acceptance. Timeline and Diagnostics already expose stages and outcomes. [Operator verification](../operations.md#verification) | Finding the full journey still takes knowledge of the guide and which tests to run. The PR contract matrix does not run the Monitor, session, or phone suites. A small Windows scenario with a stable entry point and reviewable evidence would cover a gap without making the whole UI suite a required gate. |
| Resources and performance | Admission and profiling distinguish reservations from observations, and fixtures exercise foreground priority and cold versus warm memory. [Resource design](README.md#resource-policy) · [Shared GPU admission](../adr/022-node-model-discovery.md) | The fixture evidence does not establish installed call latency under competing work. Establish a baseline on a named Windows host and model before setting a performance gate. |

## Proposed first step

Create one repo-local operator journey for **starting a fixture-backed call,
closing and reopening Monitor, and stopping through Monitor**. Express it as a
small feature-map entry that links to existing acceptance and fixture code.
Reuse `test_monitor_reconnects_during_a_call_and_shows_stages_missed_while_closed`
in `tests/test_monitor.py` and the existing Windows test runner. Use normal
commands and synthetic inputs with a disposable state root. Expand the
journey only where existing tests leave a meaningful observable gap.

The pass conditions are one call identity across the reconnect, an active
stage matching the host, a visible stop outcome, a durable terminal record,
and release of the foreground slot so a new call can start. Assertions on
command responses and host records establish the outcome. A short sanitized
stage trace gives the reviewer the sequence, and a screenshot can show a
presentation result when it matters. Record the revision and fixture mode
with the evidence. Report an installed Windows run separately.

That journey exercises the central architectural promise that the host owns
work across interface lifetimes. Once it is repeatable, use the same structure
for one delivery-recovery journey. Specify that a durable confirmation remains
visible after restart and that an uncertain effect stays available for operator
review without an automatic send. Start with a bounded table of event orders
run against the real persistence code with a fake provider. A small TLA+ model
becomes useful if the interactions across stores, cancellation, and reconnect
outgrow that table. Any useful model counterexample should also become a
replayable implementation fixture.

The model and UI layers serve different purposes. For the embedded Windows
Monitor, the existing Qt and WebEngine fixtures already test the real app
surface. Bombadil is a possible later trial for isolated browser surfaces
with clear invariants, such as the active phone call retaining one owner
through sequences of interface actions. The useful part of pstack here is
the feature-map and evidence convention. It fits the current commands and
fixtures without adopting another agent runtime. Tan's release automerge
depends on her team's verification and shipping policy. This proposal starts
with evidence for human review and leaves release policy to an explicit
decision.

See the [safety and verification roadmap](verification-roadmap.md#verification-of-harness-workflows)
for the recommended order and acceptance criteria.
