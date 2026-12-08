---
kind: decision
scope: monitor
status: accepted
reviewed: 2026-12-08
---

# ADR-065 Observe owned local processes from Monitor

## Context

On 2026-12-07 Marc requested a Task Manager-style view of CPU, RAM, and VRAM
for running modules, including headless services and idle Codex sessions.
The voice host, Codex service, and standalone workers have independent
lifetimes. Some capabilities share a process and warm workers can hold
resources while idle.

## Decision

We gave Monitor a read-only local process sampler. The Windows adapter
identifies Voice Harness launchers and their descendants, and measures each
process using its PID and creation time. The existing voice and authenticated
local Codex connections supply semantic labels for models and sessions.
The operating system supplies CPU, resident RAM, and dedicated VRAM when
available. Sampling runs off the workspace request thread and the view
shows the last sample time.

## Alternatives

A voice-host-only inventory would use the existing diagnostics loop and
lose visibility when the voice host stops. A machine-wide process list
would expose unrelated software and give several Python processes the
same label. A separate collector service would allow background history
and introduce another lifecycle to manage.

## Consequences

The pane works while Monitor is open, including when a service has no
open panel. Older service processes can be observed through their
Windows launcher identity. Session labels depend on the running service
version. Group RAM is the sum of process working sets and can count
shared pages across different processes. Windows attributes shared graphics
allocations to the processes using them. The pane also shows dedicated GPU
memory used across the adapters from device-wide counters. Missing
measurements stay visible as unknown.

Related [ADR-037](037-headless-codex-sessions.md),
[ADR-049](049-authenticated-local-services.md), and
[Processes](../operations.md#processes).
