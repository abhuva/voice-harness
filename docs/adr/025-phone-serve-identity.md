---
kind: decision
scope: voice-harness
status: accepted
reviewed: 2026-11-30
---

# ADR-025 Authorize browser clients with Tailscale Serve identity

## Context

The Office PC checkpoint removed the phone PIN in favor of the identity from
private Tailscale Serve. The merged application also lets the phone list and
resume host-owned sessions. Both paths need the same admission boundary.

## Decision

We kept the gateway bound to IPv4 loopback. With a configured HTTPS origin,
the gateway requires a single nonempty Tailscale login on session WebSocket
and replay requests from the local proxy. The WebSocket also checks the
configured browser origin before accepting calls, session listings, or playback
receivers. Replay remains bound to the active call through its login and
short-lived replay key. Direct loopback HTTP remains available for testing on
the host.

## Alternatives considered

Keeping the per-launch PIN from [ADR-012](012-phone-audio.md) would preserve
a separate app credential and require users to enter it on every receiver
or phone. A separate login system would add account management for the
single-operator harness. We chose to use Serve authentication and the
operator’s tailnet access policy.

## Consequences

Users allowed to reach the Serve address can operate the host’s shared session
store and call controls. The operator scopes access through Tailscale grants.
The gateway trusts the local proxy boundary. Funnel traffic and traffic from
tagged devices lack Serve user identity.

The offline fixture covers login and origin checks, access to saved sessions,
playback receivers, and call-scoped replay. A physical handset and the real
Serve proxy have a separate acceptance step.

Related [ADR-013](013-tailnet-routing.md), [ADR-020](020-phone-delivery-and-replay.md),
and [ADR-024](024-sqlite-chat-sessions.md).
