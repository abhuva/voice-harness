---
kind: decision
scope: voice-harness
status: accepted
reviewed: 2026-12-04
---

# ADR-046 Keep Hannah calls in an Android foreground service

## Context

On 2026-12-04 Marc asked to continue a Hannah call while the phone is locked
or another app is open. The phone browser owns microphone access and the
connection in [ADR-012](012-phone-audio.md). Its wake lock requires a visible
page.

## Decision

We chose a native Android view limited to the Kindroid Hannah panel. A
user-started foreground service owns microphone capture, two-way WebRTC, the
call connection, and handset playback. The activity binds to that service to
show the active call and submit controls. The ongoing notification offers
hangup and reopens the activity.

The Windows host owns the call and its delivery effects. Android uses the
existing WebRTC call transport and the private Tailscale Serve gateway. A small
versioned phone API exposes saved conversations, typed send, and cancellation of
the initiating login's typed job. Last-reply playback uses the host's configured
speech route and streams to the handset. The host retains transcripts,
credentials, foreground admission, and delivery claims. The existing Monitor
reconciliation action clears an unconfirmed claim after the operator checks
Kindroid.

## Alternatives considered

An installable web app would reuse the current browser controls and distribution
path. It would still depend on the browser for background microphone access.
A native service with an embedded web view would meet the Android audio
requirement, but the small phone UI would need new chat controls and a bridge to
service state. We chose the native view and kept the existing browser routes for
browser foreground calls.

## Consequences

Android needs a built and installed APK and grants microphone access when the
operator starts the call. A transport failure ends the host call and the saved
session can continue on a fresh connection. Android audio focus loss ends the
current audio session. The Android service only starts in response to an operator
action. Physical handset and live provider acceptance are separate from fixtures.
[Operator guide](../operations.md#use-kindroid-hannah-on-android)

Related [ADR-020 Phone turn recovery and replay](020-phone-delivery-and-replay.md)
and [ADR-025 Tailscale Serve identity](025-phone-serve-identity.md).
