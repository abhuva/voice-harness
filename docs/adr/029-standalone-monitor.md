---
kind: decision
scope: harness
status: accepted
reviewed: 2026-12-01
---

# ADR-029 Standalone Monitor client

Accepted 2026-12-01 after Marc requested independent monitoring, machine
capacity readings, a work timeline, and a top-level settings page for the
phone gateway.

## Context

The desktop owned the Monitor window and the Network pages. The harness
already exposed widget-independent commands and kept recent job outcomes.
Monitor needed observations from several machines and had to reconnect
without changing the lifetime of calls or workers.

## Decision

We gave Monitor its own process and kept telemetry collection in the host
and workers. The host exposes versioned snapshots and explicit routing and
phone settings commands on a same-user local socket. Approved workers add
optional resource samples and caller-scoped stage history to their existing
status protocol. Tailscale presence and machine telemetry are independent
observations. The host can optionally read the full device inventory with an
explicitly configured read credential.

Workers sample hardware about every ten seconds and return the latest sample
with their normal status replies. The host marks samples older than thirty
seconds stale. Stage history retains its own timestamps between polls.

The desktop launcher can open Monitor as a client. The host can also run
without any windows, with the phone gateway enabled independently. Phone
configuration lives in Monitor's top-level Settings tab.

## Alternatives considered

An in-process Monitor window could reuse existing controls, but it would
share the desktop's lifetime. Reading SQLite from a second process would
expose storage details and miss live module state. A TCP endpoint would add
network access and credential management for a local operator. The local
socket keeps a small boundary for replaceable clients.

## Consequences

Closing Monitor leaves live work running. Reopening it recovers the retained
stage history. The history is bounded and scoped to the running processes.
Durable job and delivery records continue to provide restart recovery.
Updated hosts can still route work to older worker versions. Older workers
show their existing status and offers while the additional readings are
unavailable.

The offline fixture covers client reconnection during synthetic work,
settings saves through the host, and device states. Physical acceptance uses
the installed worker and handset under the operator procedure.

Related [ADR-016](016-headless-application.md),
[ADR-017](017-tailnet-model-placement.md), and
[ADR-025](025-phone-serve-identity.md).
