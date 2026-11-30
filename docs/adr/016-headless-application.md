---
kind: decision
scope: harness
status: accepted
reviewed: 2026-11-28
---

# ADR-016 Headless application commands

Accepted 2026-11-28 after Marc requested a desktop shell over workflows that can
run on their own.

## Context

The call already accepted replaceable speech and network adapters. The
desktop window still assembled calls, bound phone connections to jobs, and
fed scoring from rendered messages. A phone gateway therefore needed a
desktop window to use the installed workflow.

## Decision

We put application commands and operation lifecycle in a widget-independent
controller. Desktop and phone use the same commands and foreground claim.
The call workflow retains turn order. The harness retains admission,
cancellation, and durable outcomes. Native and network adapters compose at
the call boundary.

We carried history messages and completed turn messages as explicit inputs to
decision scoring. The desktop subscribes to presentation updates and submits
operator actions. It holds unsaved form edits and renders observations. The
optional phone gateway can run with a Qt core event loop for the existing
network adapters.

## Alternatives considered

Keeping call control in Qt widgets would keep phone hosting coupled to the
desktop lifecycle. A separate controller process would allow independent
restart and introduce an IPC protocol and another deployment boundary. The
in-process controller provides a headless entry point with the existing
single-owner state model.

## Consequences

The shared controller has a headless fixture for call arbitration, disconnect,
delivery recovery, and scoring input. A console phone host uses the same saved
configuration and locks as the desktop. Local settings and unresolved delivery
are still resolved by an operator. Hosted model deployment and physical device
acceptance retain their own setup and verification.

Related [ADR-004 Scoped work](004-scoped-work.md) and
[ADR-012 Phone audio](012-phone-audio.md).
