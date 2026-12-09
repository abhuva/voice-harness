---
kind: decision
scope: operator-interface
status: accepted
reviewed: 2026-12-09
---

# ADR-068 Play local MP3s through a headless playlist module

## Context

Monitor needs a minimal player for a playlist built from local MP3 files.
The playback controls and queue need to work independently of the view.

## Decision

The headless music module owns track order, playback commands, completion,
and errors. It stores one playlist in the checkout's local SQLite state and
accepts playback through a replaceable output interface. Qt Multimedia
provides audio decoding and playout on the system's default output in a
detached process with a Qt Core event loop.

One service per checkout owns playback and exposes the same-user, versioned
local socket protocol. The Monitor adapter starts the service on demand.
The native picker registers selected paths with the adapter, and Trellis
receives a short-lived selection token. The adapter forwards those paths
over the socket when Trellis submits the token. Trellis reads track names
and playback state and sends commands through the authenticated workspace
API. Playback continues after Monitor exits. The service can exit when
playback is stopped and there have been no requests for a minute.

## Verification

Fixtures substitute an audio output to check playlist and panel behavior,
including reconnecting to active playback from a fresh Monitor. A detached
process fixture verifies that the service survives its launching client.
Physical Windows playback follows the [operator guide](../operations.md#music-player).

Related [ADR-016](016-headless-application.md) and
[ADR-030](030-trellis-workspace.md).
