---
kind: decision
scope: voice-harness
status: accepted
reviewed: 2026-12-11
---

# ADR-075 Keep Hannah Tasks in a local store

## Context

Marc wants Hannah to capture and manage his personal tasks during chat and
show them in Monitor. Deadlines are for display. The harness must retain the
task list when it replaces Kindroid.

## Decision

A headless SQLite module owns personal task records, mutations, and deadline
grouping. Monitor renders that view through its local operator endpoint. The
always-on Office PC deployment runs one database behind two loopback listeners
with separate keys. Tailscale Funnel exposes only the App's add, find, and update
operations. Private Tailscale Serve connects Monitor to the operator listener.
The bridge returns success after the write commits and recognizes an identical
create request with the same request ID.

We considered using the engineering task store with a separate project.
Personal tasks need their own deadline and status semantics, and the
engineering task store also feeds the planning and worker-dispatch loop.
Keeping the records independent makes the assistant's scope explicit. We
also considered running the Kindroid App on the paired desktop. Cloud
execution lets Marc use Kindroid Web without pairing another desktop app.

## Consequences

An unconfigured Monitor can manage its local list offline. Once it points to
Office PC, it reports connection failures and keeps Office PC authoritative.
The Kindroid App can reach the list when Funnel is available. The same headless module
can serve a future local assistant. A due date changes the task's display
group and does not dispatch work. The [operator guide](../operations.md#hannah-tasks)
describes local fixture checks and separate live acceptance.
