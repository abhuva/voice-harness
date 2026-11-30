---
kind: decision
scope: voice-harness
status: accepted
reviewed: 2026-11-30
---

# ADR-024 Host-owned SQLite chat sessions

Accepted 2026-11-30 after Marc requested persistent sessions that continue
through text and voice with either local or cloud model profiles.

## Context

Reply profiles formerly pinned a provider to the next call. Compatible API
context expired at the end of each call. The host already used SQLite for
runtime claims and recovery, and approved workers accepted scoped inference jobs.
The desktop and paired phone needed to resume the same transcript and settings.

## Decision

We stored transcripts and both types of profile in a dedicated SQLite database
in WAL mode on the harness host. A prompt profile references a model profile.
Creating a session or applying a profile snapshots the effective settings.
Each submitted turn records that snapshot for provenance. Cloud profiles
reference credentials in the host’s local environment file.

We kept admission and external delivery claims in the runtime database.
Typed and dictated exchanges share the delivery and reply contract. Session
turn IDs link to delivery claims for restart recovery. The host sends only
bounded request context through the selected model adapter. Kindroid uses its
configured persona and carries provider-side conversation state for that AI ID.

## Alternatives considered

Adding transcript tables to the runtime SQLite database would allow more
shared transactions and tie private transcript backups to runtime state.
One dedicated session database gives the two kinds of data independent
retention and backup. PostgreSQL would add a database service and account
administration for one writer. Per-node databases with replication would
require conflict rules for history, profiles, and delivery recovery.

## Consequences

Different execution nodes can serve a session through the same routing rules.
Both desktop and paired phone depend on the session host being available.
Moving sessions to a different host also requires configuring that host’s
credentials and model routes. Session history is private local data and can
be backed up independently of the speech bundle.

This supersedes the call-lifetime profile and context decision in
[ADR-014](014-llm-profiles.md). It extends the shared application commands
from [ADR-016](016-headless-application.md) and the per-turn delivery and
replay behavior from [ADR-020](020-phone-delivery-and-replay.md).
