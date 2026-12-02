---
title: Codex runtime
description: Process ownership, transport, and restart behavior for Codex sessions in Monitor.
kind: reference
scope: codex
status: current
reviewed: 2026-12-02
---

# Codex runtime

The Codex service owns coding sessions on the selected machine. It uses the
Codex CLI profile of the Windows account running the service. Monitor presents
the session, relays operator commands, and starts the local service on demand.
The voice host owns its own calls, model jobs, and sessions. [Operator setup](operations.md#codex-sessions)

```mermaid
flowchart LR
    P["Codex panel in Trellis"] <-->|"Authenticated loopback"| M["Monitor adapter"]
    M <-->|"Local loopback"| L["Local Codex service"]
    M <-->|"Private Tailscale Serve HTTPS"| R["Office PC Codex service"]
    L <-->|"App Server JSONL over stdio"| LC["Local Codex CLI"]
    R <-->|"App Server JSONL over stdio"| RC["Office PC Codex CLI"]
```

| Component | Responsibility |
|---|---|
| `workspace_web/codex_panel.js` | Select a machine and session, display live activity, and submit prompts, approval decisions, and Stop. |
| `codex_bridge.py`, `codex_startup.py` | Relay authenticated workspace requests to the configured endpoint and share one bounded local startup attempt among panels. |
| `codex_service.py`, `codex_sessions.py` | Authorize the selected scope and directory, admit one active turn per session, persist receipts, and address Stop or approval to the active request. |
| `codex_rpc.py`, `codex_activity.py` | Discover the native CLI, supervise its stdio transport, and turn protocol events into a bounded view of the conversation. |

## Connection and access

- Monitor checks the local listener when a local panel opens. If no service is
  listening, it runs `scripts/start-codex.ps1`. A successful startup detaches
  the service from Monitor. An occupied port is probed before any launch.
- The service binds the local API to `127.0.0.1:18773`. Starting with
  `-Remote` adds a separate listener at `127.0.0.1:18774` for private
  Tailscale Serve. Remote requests are relayed to an explicitly configured
  HTTPS Tailnet endpoint. Each listener uses a distinct bearer key and
  accesses its own sessions.
- The local client can select an existing absolute directory. Remote clients
  select a name from the execution host's configured project roots. Remote
  **Full access** also requires `allow_full` on that host. **Restricted** uses
  the Codex workspace-write sandbox and requests operator approval when needed.
  Directory, Git branch, filesystem changes, and CLI identity belong to the
  selected machine.

The versioned API exposes `GET /v1/catalog`, `GET /v1/sessions`, and
`PUT /v1/sessions`. A session exposes `GET /v1/sessions/{id}/events` and
`PUT` operations `send`, `stop`, and `approve` under that same session path.
The event stream is newline-delimited JSON. The first frame supplies current
state and recent turns, and later frames update the transcript and approvals.
Reconnecting opens a fresh stream with current state.

## Persistence and lifecycle

A panel holds a reference to its service and session. Saving a Monitor
workspace saves those references. Closing a panel or window detaches its
connection, so the turn and any pending approval remain with the service.
The service gives each started or resumed session its own App Server
subprocess. Several sessions can run in parallel, and sessions using the
same directory share its working tree.

The service writes thread references, settings, and submission receipts in
`var/codex-sessions/` on the execution host. Codex stores the full transcript
in its CLI profile. Monitor displays up to eight recent turns with bounded
activity details. It shows reasoning summaries supplied by the CLI.

After service restart, the session loads available history and reports a
turn interrupted by shutdown. The operator checks the outcome before sending
again. The service records prompt request IDs before dispatch and uses them
to recognize duplicate submissions.

| Local file or directory | Contents |
|---|---|
| `var/codex-sessions/` | Session settings, Codex thread references, and request receipts on the execution host |
| `var/codex-service.key` | Local listener key |
| `var/codex-service.json`, `var/codex-remote.key` | Project allowlist, remote access mode, and key on the execution host |
| `var/codex-peers.json` | Configured remote endpoints and keys on the Monitor machine |
| `var/codex-startup.log` | Output of the local service launcher when started by Monitor |

On POSIX, the service refuses keys with permissions broader than `0600`.
Restrict an exposed key to its owner and rotate it before restarting. Update
any clients configured with the previous key.

## Verification

Run `.\scripts\test.ps1 -Pattern test_codex.py` for the synthetic App
Server checks. They cover CLI discovery with a desktop PATH, startup and
retry coordination, concurrent sessions, routing scope, approvals, Stop,
and recovery across service restarts. Run the native panel fixture in the
Monitor WebEngine environment to check interaction with the embedded view.
For live Tailnet acceptance, use the Office PC setup and read-only prompt
procedure. [Office PC setup and acceptance](operations.md#run-codex-on-office-pc)

See [ADR-037](adr/037-headless-codex-sessions.md) for the service boundary
and its alternatives.
