---
kind: decision
scope: voice-harness
status: accepted
reviewed: 2026-11-30
---

# ADR-026 Local Hermes chat runs

## Context

Marc requested a separate desktop tab for interacting with and monitoring
Hermes as a replaceable module. The first workflow is a manually submitted
chat turn.

## Decision

The desktop uses a loopback Hermes Runs API adapter. The host owns the chat
transcript and admits one run at a time on explicit Send. It records a local
claim before submitting and saves the Hermes run ID when admitted. It reads
progress from the event stream, uses run status for the terminal outcome,
and forwards explicit cancellation. Closing the client detaches monitoring
and leaves a receipt available for operator recovery.

The API origin is operator-configured. The Windows launcher uses a dedicated
local profile and a generated gateway key scoped to the default origin.
Separately configured gateways use `HERMES_API_KEY` in the host's local
environment file. The Hermes profile owns model and tool configuration. The
desktop sends only the Hermes chat's bounded context. It renders replies and
activity as plain text.

## Consequences

The Runs API exposes tool activity and cancellation for work that may last
longer than a model completion. The Windows launcher reuses the local LFM3
server through its OpenAI-compatible endpoint. It requires a context window
large enough for Hermes. The operator enabled web, browser, file, and memory
tools for this profile. Memory writes require explicit approval. See
[Hermes chat](../operations.md#hermes-chat) for setup and acceptance.
