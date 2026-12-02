---
kind: decision
scope: voice-harness
status: accepted
reviewed: 2026-11-30
---

# ADR-026 Local Hermes chat runs

## Context

Marc requested a replaceable Hermes interface with live run activity and
explicit submission of chat turns.

## Decision

We put a loopback Hermes Runs API adapter in the voice host. The host owns the chat
transcript and admits one run at a time on explicit Send. It records a local
claim before submitting and saves the Hermes run ID when admitted. It reads
progress from the event stream, uses run status for the terminal outcome,
and forwards explicit cancellation. Monitor displays run state and sends
commands through the host's operator contract. Closing Monitor leaves the
run with its owner and the receipt available for recovery.

The API origin is operator-configured. The Windows launcher uses a dedicated
local profile and a generated gateway key scoped to the default origin.
Separately configured gateways use `HERMES_API_KEY` in the host's local
environment file. The Hermes profile owns model and tool configuration. The
adapter sends the Hermes chat's bounded context. Monitor renders replies and
activity as plain text.

## Consequences

The Runs API exposes tool activity and cancellation for work that may last
longer than a model completion. The Windows launcher reuses the local LFM3
server through its OpenAI-compatible endpoint. It requires a context window
large enough for Hermes. The operator enabled web, browser, file, and memory
tools for this profile. Memory writes require explicit approval. See
[Hermes chat](../operations.md#hermes-chat) for setup and acceptance.
