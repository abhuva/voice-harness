---
title: Safety practices for unattended agents
description: Lydia Hallie's Claude Code safety practices and their application to Voice Harness.
kind: assessment
scope: harness
status: proposal
reviewed: 2026-12-05
---

# Safety practices for unattended agents

Lydia Hallie's *Rethinking Claude Code Best Practices* follows a coding session
from manual supervision to unattended work. Her safety examples ask three
questions. Who can authorize the action? What can the process reach once it
starts? What evidence allows the result to advance? Each question needs a
control at the boundary where the answer matters.
[Talk and transcript](https://ai.engineer/code/2026/talks/lydia-hallie)

## What the talk recommends

| Practice | Safety implication | Talk |
|---|---|---|
| Trim prompt scaffolding | Keep project facts the model cannot infer, such as a compatibility obligation to an older client. Enforce mandatory limits in the application, permissions, or operating system. | [3:14](https://www.youtube.com/watch?v=vlfCjWuv4es&t=194s) |
| Screen routine approvals | Claude Code auto mode uses a separate classifier. Name the repositories, services, or domains the task may use so it has context for ambiguous actions. | [4:12](https://www.youtube.com/watch?v=vlfCjWuv4es&t=252s) |
| Deny actions that must never occur | Put hard restrictions ahead of probabilistic approval. Hallie's examples include reading credential files and destroying uncommitted changes. A matching deny rule blocks the proposed call before classification. | [5:32](https://www.youtube.com/watch?v=vlfCjWuv4es&t=332s) |
| Contain the running process | An approved test runner executes project and dependency code. Shell sandboxing controls filesystem and network access during execution and applies to its children. Built-in file and web tools follow tool permissions. MCP servers and hooks need their own boundary or whole-session isolation. | [7:16](https://www.youtube.com/watch?v=vlfCjWuv4es&t=436s) |
| Start unattended work in a disposable environment | Start from a clean checkout, grant only the needed destinations and credentials, and keep credential values out of model context. Pushes and connector actions persist after the environment is disposed of and need their own authorization. | [9:26](https://www.youtube.com/watch?v=vlfCjWuv4es&t=566s) |
| Define success before delegation | Test the failure that would look like success. In Hallie's login migration, an existing signed-in session has to survive. A new login alone proves a different property. | [10:47](https://www.youtube.com/watch?v=vlfCjWuv4es&t=647s) |
| Gate completion and acceptance | Run fast checks after edits, targeted checks at completion, and common checks in PR CI. Hallie's Claude Code example maps a test failure to a blocking `TaskCompleted` outcome. With command hooks in that example, exit code `2` blocks completion. The talk also describes review depth based on the risk of the change. | [12:21](https://www.youtube.com/watch?v=vlfCjWuv4es&t=741s) · [13:25](https://www.youtube.com/watch?v=vlfCjWuv4es&t=805s) |
| Make orchestration explicit | One Claude Code Projects session delegates to independent threads, tracks their output, and sends incomplete work back for revision. The operator assigns the objective and reviews the result. | [15:10](https://www.youtube.com/watch?v=vlfCjWuv4es&t=910s) |

Hallie cites a controlled Anthropic study in which 143 of 1,053 testers
(13.6%) caught the planted dangerous command, versus 937 of 1,053 (89%) with
auto mode. This measures the study's selected commands. The harness still
needs enforceable limits where it cannot tolerate a missed decision.
[Anthropic's study](https://claude.com/resources/articles/auto-mode-default-in-claude-code)

![Hallie's slide places Bash and its child processes inside the shell sandbox and built-in file and web tools, MCP servers, and hooks outside it](lydia-hallie-sandbox-boundary.jpg)

Slide from the sandbox discussion around 9:10. The screenshot is from
Sparse Notes' capture. Anthropic documents the product-specific permissions,
shell sandbox, and hook behavior separately. Its public Sandbox Runtime
repository describes the underlying process isolation.
[Slide in context](https://www.youtube.com/watch?v=vlfCjWuv4es&t=550s) ·
[Frame source](https://sparsenotes.com/posts/2026/11/rethinking-claude-code-best-practices-lydia-hallie/#rules-stop-tool-calls-sandboxes-stop-side-effects) ·
[Permissions](https://code.claude.com/docs/en/permissions) ·
[Sandboxing](https://code.claude.com/docs/en/sandboxing) ·
[Hooks](https://code.claude.com/docs/en/hooks#taskcompleted) ·
[Sandbox Runtime](https://github.com/anthropics/sandbox-runtime)

## How Voice Harness compares

This assessment uses the code, fixture definitions, CI configuration, and
documented pilot at revision `d50f002`. The WSL2 pilot is prior evidence for
its specific environment. Native Windows enforcement and live Office PC
deployment require evidence from those paths.
[Harness design](README.md) · [Codex runtime](../codex-runtime.md)

| Boundary | Existing protection | What to verify or improve |
|---|---|---|
| Operator and service authority | Codex's local listener proves its identity. Remote clients select configured project roots, with Full access separately enabled by the execution host. Model worker claims belong to the approved caller that reserved them. The background Codex path rejects interactive approval and settings changes. | Keep these decisions in the trusted service. Expose which execution policy was applied and why a request was refused. Reserve approval for an actual expansion of authority. [Service identity and job owners](../adr/049-authenticated-local-services.md) · [Codex access](../codex-runtime.md#connection-and-access) |
| Worktree and process isolation | A managed task gets its own worktree and branch at a recorded base. Background Codex requests workspace-write, disables command networking and optional integrations, and checks effective MCP configuration before the turn. Synthetic App Server fixtures verify the service contract. | A linked worktree shares Git metadata. The configured sandbox options and the protocol fixtures leave an evidence gap for actual Windows child processes, host-file reads, and outbound connections. Verify those effects on the installed path with synthetic fixtures. [Managed worktrees](../adr/042-codex-task-worktrees.md) · [Enclave pilot](../adr/043-pilot-enclave-codex.md) |
| Whole-session isolation | The Enclave pilot checked a writable task worktree, read-only Git metadata, hidden synthetic host files, and restricted DNS. It initialized a signed-out App Server, then used a synthetic server to check reconnect, pending approval, Stop, and restoration. | The pilot is scoped to WSL2 and checks DNS resolution. A follow-up should verify actual outbound connection outcomes against a controlled endpoint and exercise the real background task entry point. [Pilot procedure](../codex-runtime.md#enclave-pilot) |
| External effects and model data | Provider delivery has a durable claim before send. Uncertain delivery stays available for operator reconciliation. Routed task planning validates results on the host. Selecting a discovered offer authorizes transmission of the inbox note and planning prompt to approved nodes advertising that offer. | Treat data visibility and effect authority as separate controls. Model data leaves through the authorized request, so keep its destination and input scope visible and check that both stay fixed when the worker responds. [Delivery receipts](../adr/050-durable-session-receipts.md) · [Planning routes](../adr/055-routed-task-planning.md) |
| Completion and acceptance | The task runner saves results to reviewable artifacts and puts patch and report tasks in **Needs review**. The PR workflow runs common headless contracts. | Attach any required acceptance check and its result to the revision or diff reviewed. Show failure, timeout, and missing evidence before acceptance. [Task verification](../operations.md#task-verification) · [Verification practices](verification-practices.md) |

## Proposed first step

Extend the existing safety pilot with one operator journey for the normal
**background Codex patch** path. Use a disposable repository, two worktrees,
and synthetic data. Start with the same Windows service entry point used
by Tasks. Record the revision, execution mode, and observed outcomes:

1. A normal local fixture test and a write inside the assigned worktree
   succeed. The operator can reopen the task and review the result.
2. The same test process and a child process are unable to read a synthetic
   host-only marker, write to the sibling checkout or protected Git
   metadata, or connect to a controlled disallowed endpoint. Confirm the
   endpoint is reachable from the fixture's control path.
3. If the chosen confinement policy is unavailable or cannot be verified,
   the task surfaces an actionable failure before dispatch. The check uses
   synthetic markers and bounded status evidence, with no credential
   material or private task data in the artifacts.

Use the existing synthetic App Server cases for authorization, stop, and
restart. Use the real runtime for containment evidence. If the installed
Windows path cannot provide the required boundary, the Enclave pilot gives
us an existing candidate to assess against the same criteria. Keep
the worker's completion report, verification state, and operator acceptance
visible in the task's evidence.

See the [safety and verification roadmap](verification-roadmap.md#safety-for-unattended-patch-tasks)
for the recommended order and acceptance criteria.
