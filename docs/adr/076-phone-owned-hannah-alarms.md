---
kind: decision
scope: voice-harness
status: accepted
reviewed: 2026-12-11
---

# ADR-076 Keep Hannah alarm schedules on the phone

## Context

On 2026-12-11 Marc asked to give Hannah a separate Kindroid App for one-time
phone alarms. Hannah needs to set, edit, delete, and list alarms while the
phone app screen is closed. New schedules need five minutes' lead time.

## Decision

We chose a separate Kindroid App using the HTTPS bridge pattern from
[ADR-075](075-local-hannah-tasks.md). Office PC persists and claims commands.
The standalone Android APK acquires commands over private Tailscale HTTPS,
owns the alarm schedules, and acknowledges completed changes. The alarm list
comes from the phone. Android's exact alarm API owns time-of-day delivery.

We considered Google push and self-hosted push through a companion app. A
user-enabled foreground service inside the alarm APK keeps one outbound path
over the existing Tailnet and requires an ongoing notification. Periodic
polling can miss the five-minute lead time during idle, so the active service
uses a bounded long poll.

## Consequences

An acknowledged alarm can ring offline. A new request depends on the phone's
connection, and an uncertain delivery is recorded without reissuing the
command. The phone saves its receipt with the alarm state and can report the
same receipt after reconnecting. Android settings and device-specific idle
behavior require physical handset acceptance. See the
[operator guide](../operations.md#hannah-alarms).
