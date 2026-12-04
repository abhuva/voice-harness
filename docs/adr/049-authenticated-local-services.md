---
kind: decision
scope: voice-harness
status: accepted
reviewed: 2026-12-04
---

# ADR-049 Verify local services and worker job owners

## Context

Marc requested fixes for the authorization gaps found in the review of
`60fd023`. The Codex bridge and phone gateway used loopback IP addresses
as evidence of service identity. Model workers authenticated the connection
while allowing any approved caller with a job ID to act on that job.

## Decision

The local Codex listener proves knowledge of its service key with a fresh
challenge. Monitor sends the key only on the TCP connection that proved
its identity. The remote listener keeps its existing HTTPS and separate key.

The Windows HTTPS phone gateway checks the owner of the actual proxy
connection against the registered Tailscale service and its daemon child
before accepting its login header. The checks use Windows TCP ownership
and Service Control Manager data. The local HTTP phone fixture remains a
direct-loopback mode.
[Windows TCP ownership](https://learn.microsoft.com/en-us/windows/win32/api/tcpmib/ns-tcpmib-mib_tcptable_owner_pid) ·
[Windows service status](https://learn.microsoft.com/en-us/windows/win32/api/winsvc/nf-winsvc-queryservicestatusex) ·
[Tailscale Windows service](https://github.com/tailscale/tailscale/blob/main/cmd/tailscaled/tailscaled_windows.go)

The node worker binds each claim to the approved address that reserved it.
Submission, progress, results, and cancellation use the same owner.

## Alternatives

A same-user socket for Codex would provide OS-level authentication and
require replacing the local HTTP client and streaming interface. The
challenge keeps that interface and uses the existing per-installation key.
A separate phone pairing secret or reverse proxy would add setup and
credential management. Checking the registered service keeps the standard
Tailscale Serve command and makes Windows installation part of the trust
contract.

## Consequences

Restart a local Codex service started by an earlier release before using an
updated Monitor. Windows phone deployments use the installed Tailscale
service. Worker callers use the same Tailnet address for the duration of a
job. Fixtures check rejected identities and owner-scoped claims. Live
service acceptance uses an enrolled worker and a Windows Serve link.

Related [ADR-017](017-tailnet-model-placement.md),
[ADR-025](025-phone-serve-identity.md), and
[ADR-037](037-headless-codex-sessions.md).
