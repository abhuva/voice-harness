---
kind: decision
scope: operator-interface
status: accepted
reviewed: 2026-12-01
---

# ADR-032 Manage the headless host and voice settings from Monitor

The Trellis Monitor window owns the host launch control and the SST, TTS,
and voice cloning views. Its top-bar status starts the Windows headless
launcher when stopped. When connected to a headless host, the same control
confirms a stop request before asking it to shut down over the same-user Monitor
socket. The host keeps its existing state and bundle locks, and closing
Monitor leaves it running.

Voice settings and jobs use commands on the host's application controller.
The controller retains admission, routed worker defaults, progress,
cancellation, and the settings and recording library. The native file picker
grants one selected recording list to the host without exposing paths
through workspace JavaScript. The browser presents saved settings and holds
unsaved edits locally.

The old desktop retains its embedded host for Chat while those controls are
being migrated. Close the old desktop window to stop its host.
The desktop and the headless entry point remain exclusive owners of
the same installation. Monitor voice controls work with either current host.

Related [ADR-016](016-headless-application.md),
[ADR-029](029-standalone-monitor.md), and
[ADR-031](031-embedded-monitor-window.md).
