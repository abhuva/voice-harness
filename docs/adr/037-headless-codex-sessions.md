---
kind: decision
scope: operator-interface
status: accepted
reviewed: 2026-12-02
---

# ADR-037 Run Codex sessions on the selected machine

## Context

Marc wants multiple Codex chats in Trellis with live tool activity and Codex
approval prompts. A session can run on the laptop or Office PC. Closing a panel
or Monitor must leave that session running.

## Decision

A standalone headless Codex service owns sessions on each enabled machine. It
starts a Codex App Server subprocess with stdio for each active or resumed
session. The service persists thread references and submission receipts, admits
one turn per session, and translates Codex events into bounded, reconnectable
streams. Codex owns the transcript and CLI authentication.

Monitor hosts replaceable chat panels that attach to the same versioned session
API. Opening a local panel checks for the service and starts it through the
standalone Windows launcher when absent. Monitor detaches it once it is ready.
It relays remote requests to an explicitly configured private HTTPS
endpoint over Tailscale Serve. Local and remote listeners bind to separate
loopback ports. Remote keys authorize only the remote session list, configured
project roots, and enabled access modes. Codex clients use a separate contract
from speech workers.

## Alternatives

Starting the CLI in each panel would make its lifetime depend on the layout.
Extending voice worker claims would add a second lifecycle to the speech
protocol for conversations that may wait for approval and outlast a Monitor
connection. Sharing one App Server across all sessions would use fewer
processes, with shared failure and lifecycle management across threads.

## Consequences

Each enabled machine runs its own service under an authenticated Codex CLI
profile. Office PC starts its remote listener on the execution host. Sessions
use the selected machine's checkout and permissions. Closing
the browser disconnects observation. If a service restarts during a turn, it
restores the saved Codex thread where available and reports the interruption.
Submitting a new turn requires an operator action.
Image attachments travel inline with the submitted turn to the selected host
so both local and Office PC sessions can receive files chosen in Monitor.

See the [Codex operator guide](../operations.md#codex-sessions),
[runtime contract](../codex-runtime.md), and [ADR-030 Trellis workspace](030-trellis-workspace.md).
