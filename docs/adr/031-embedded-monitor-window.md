---
kind: decision
scope: operator-interface
status: accepted
reviewed: 2026-12-01
---

# ADR-031 Embed the Monitor workspace in a Windows window

Monitor runs as an independent Qt window with embedded Qt WebEngine. The
window displays the existing Trellis assets through the loopback adapter and
uses an off-the-record browser profile. The adapter still relays requests
through the same-user Monitor socket. The running harness retains ownership
of call and settings commands.

The window owns the adapter's lifetime. This keeps the workspace available
while the window is open and releases its loopback listener on close.
The Windows setup installs WebEngine into a dedicated Monitor environment.
Headless hosts can keep using their existing Python and speech bundle.
Operator-opened phone receiver links still go to the system browser.

On 2026-12-07, we moved runtime setup into the Windows launch path. A linked
worktree without its own Monitor environment shares the primary checkout's
dependencies. This avoids installing Qt separately for each worktree while
letting each window load its own checkout's code and state. First launch
provisions the environment if needed. Subsequent launches verify it before
opening the window.

Related [ADR-029](029-standalone-monitor.md) and
[ADR-030](030-trellis-workspace.md).
