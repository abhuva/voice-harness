---
kind: decision
scope: voice-harness
status: accepted
reviewed: 2026-12-04
---

# ADR-050 Preserve provider confirmation and phone submission receipts

## Context

Marc requested fixes for delivery recovery and workflow ownership after the
review of `60fd023`. The host cleared a sending claim before the session
recorded that a provider had confirmed. The Android Activity treated a
transcript refresh as recovery for a lost submission response. During a
voice turn, connector and playback outcomes shared one durable claim.

## Decision

The host persists a provider destination reference on the session turn
before sending, then commits the provider confirmation before clearing the
delivery claim. Startup clears leftover claims backed by a durable
confirmation or an operator check. The transcript distinguishes confirmed
delivery with an interrupted reply from an unconfirmed send.

The phone stores a submission ID with its local draft until the host
accounts for the request. The host writes the login-scoped receipt in the
same transaction as the typed turn. An explicit retry with the same ID and
text returns the saved receipt. The Android Activity presents receipt state
and keeps the operator in control of retries and acknowledgements.

The call orchestrator advances its turns while the harness records
independent connector and playback job outcomes.

## Alternatives

Moving all session and runtime state to a single database could eliminate
the cross-store recovery step and require migrating both persistence
contracts. Committing confirmation first and reconciling on startup keeps
the existing stores. A transcript-only retry flow was simpler on the wire
and left acceptance ambiguous after a lost response. Sharing one turn job
for generation and playback gave fewer rows while obscuring which module
completed or failed.

## Consequences

The host upgrades the existing session database on startup. Android
receipt-based sending requires a compatible host. Operator acknowledgement
still resolves uncertain external delivery. Fixtures cover a restart
between confirmation and claim cleanup, duplicate phone submissions, and
playback failure after completed provider output. Live Kindroid acceptance
uses an approved disposable conversation.

Related [ADR-016](016-headless-application.md),
[ADR-020](020-phone-delivery-and-replay.md),
[ADR-024](024-sqlite-chat-sessions.md), and
[ADR-046](046-android-call-service.md).
