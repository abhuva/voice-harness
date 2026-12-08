---
kind: decision
scope: sessions
status: accepted
reviewed: 2026-12-08
---

# ADR-066 Save explicitly refreshed Kindroid history

## Context

On 2026-12-08 Marc requested a control in the Kindroid Hannah panel to pull
provider history into the chat log. The host already owned the saved transcript
and had a bounded Kindroid history reader with a shared cooldown.

## Decision

We used an explicit Monitor command to start a cancellable, host-owned history
read for the saved session's Kindroid identity. The session database stores
provider message IDs, timestamps, text, provenance, and the forward cursor in
one transaction. The transcript combines these records with local turns.
When an API message matches a confirmed local message, the transcript displays
the local record with its delivery and reply details.

## Alternatives considered

A panel-only cache would lose the refreshed messages when the host restarted
and would leave the handset transcript incomplete. Converting provider messages
to local turns would require inferring which messages belong to a turn and
could mix imported text into subsequent model requests and delivery recovery.
Reading history automatically would spend provider quota without an explicit
operator action.

## Consequences

Only a refresh contacts Kindroid for history. Each action reads one page and
retains the bundle's request spacing and cooldown. The history is additive.
Local turns that predate stored timestamps keep their relative order at their
session's last saved update time. That estimate also bounds overlap matching.
The saved transcripts and backups now include any imported provider text.

Related [ADR-024](024-sqlite-chat-sessions.md),
[ADR-033](033-trellis-operator-workspace.md), and
[ADR-050](050-durable-session-receipts.md).
