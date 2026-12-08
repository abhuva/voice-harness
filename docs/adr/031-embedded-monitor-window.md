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

## Workspace compositing on Windows

On 2026-12-07 Marc reported continuously increasing Monitor graphics memory
with updating panels open. An isolated Qt WebEngine redraw probe on the
affected AMD laptop reproduced the growth. Chromium software compositing
kept the probe's attributed GPU memory stable. The observed behavior matches
the reported Qt texture-sharing issue.
[Qt issue QTBUG-151620](https://qt-project.atlassian.net/browse/QTBUG-151620)

Standard Windows Monitor launches pass `--disable-gpu-compositing` so
Chromium supplies software-composited frames to Qt. Full software rendering
remains an operator option for graphics initialization failures.

Offline checks exercise startup option selection.

On 2026-12-08 the running Monitor's attributed VRAM climbed from 8,546 to
8,719 MiB in eight seconds. Device-wide dedicated usage held at 404 MiB.
After relaunching with software compositing, Monitor held at 69 MiB
attributed VRAM throughout a 45-second live check. The same Monitor process
remained running for the duration. [Operator instructions](../operations.md#monitor)

Related [ADR-029](029-standalone-monitor.md) and
[ADR-030](030-trellis-workspace.md).
