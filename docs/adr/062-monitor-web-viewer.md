---
kind: decision
scope: operator-interface
status: accepted
reviewed: 2026-12-07
---

# ADR-062 Open local websites in Trellis panels

## Context

On 2026-12-07, Marc asked for a dockable browser panel for local services
such as Fava. He chose the Trellis panel after discussing the difference
between framing a page and embedding a second native browser view.

## Decision

We used sandboxed frames inside Trellis. Each view belongs to the Monitor
desktop, so the existing docking, grouping, and layout save behavior applies.
An authenticated Monitor request approves the exact loopback origin before
Qt allows the frame to navigate. Monitor's own origin stays outside the frame
allowlist. Embedded pages can run scripts and use forms. The frame sandbox
blocks new windows and navigation of the workspace itself. Native Monitor
pickers use explicit workspace actions so a file input in a site opens the
standard browser chooser.

Bookmarks have stable IDs and live in the Monitor checkout's local state.
The Web Viewer address bar lists saved sites and opens the selected address
in the current panel. The module catalog describes the Web Viewer panel.
Existing Sidebar and Dock links resolve their bookmark IDs from the saved
sites, and layouts keep either a bookmark ID or a starting URL. The site's
server retains responsibility for its own lifetime and data.

## Alternatives considered

A separate Qt browser view would support top-level browsing and sites that
block framing. It would require synchronizing a native widget with Trellis
placement, clipping, focus, and zoom. Opening every site in the system
browser would keep that compatibility and leave arrangement to Windows.

## Consequences

- Local sites can share a workspace with other Monitor views.
- A site can refuse embedding or rely on pop-ups. Such sites can be visited
  by entering their address in the system browser.
- Loading a page adds browser work on the Monitor desktop. Its server can
  run independently while the panel is closed.

[Trellis workspace](030-trellis-workspace.md) ·
[Embedded Monitor window](031-embedded-monitor-window.md) ·
[Shared navigation](041-shared-monitor-navigation.md)
