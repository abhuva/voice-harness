---
kind: decision
scope: operator-interface
status: accepted
reviewed: 2026-12-01
---

# ADR-033 Move the remaining desktop workflows to Trellis

The standard launcher opens Monitor. Monitor can start the headless host
independently. Sessions, Local Model, Cloud Model, JevOS, Hermes Chat, and
Hermes Settings use the same-user Monitor socket for commands and results.
Closing a panel or window leaves host-owned work running.

The host retains session profiles, transcript paging, decision settings,
delivery recovery, completion streaming, and playback. Its Hermes controller
uses the existing loopback adapter and saved run receipts. The native file
picker grants access to the selected system prompt file for explicit reload.
Panel layout storage contains the arrangement and theme. It does not carry
session or Hermes content.

The standalone LFM3 diagnostic launcher remains available for explicitly
testing a custom loopback endpoint. The original workspace launcher and
the Monitor launcher share the Trellis entry point.

Related [ADR-024](024-sqlite-chat-sessions.md),
[ADR-026](026-hermes-chat-runs.md), and
[ADR-032](032-monitor-voice-and-lifecycle.md).
