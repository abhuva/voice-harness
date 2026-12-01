import { createDocument, createWorkspace, layout as L } from "./vendor/trellis.js";
import { element } from "./view.js";

const tileId = name => "workspace-" + encodeURIComponent(name);
const ZOOM_PAUSE_MS = 320;

function grid(names) {
  const rows = [];
  const columns = Math.ceil(Math.sqrt(names.length));
  for (let i = 0; i < names.length; i += columns) {
    rows.push(L.row(names.slice(i, i + columns).map(name => {
      const id = tileId(name);
      return L.panel(L.view(id, { id }));
    })));
  }
  return createDocument(L.column(rows), { version: 1 });
}

function tile(name, preview, enter) {
  return {
    title: name,
    singleton: true,
    closable: false,
    minSize: { width: 124, height: 100 },
    mount(root) {
      const card = element("div", "workspace-tile");
      const diagram = element("div", "workspace-tile-diagram");
      diagram.inert = true;
      diagram.setAttribute("aria-hidden", "true");
      for (const [x, y, w, h] of (preview ?? [])) {
        const panel = element("span");
        Object.assign(panel.style, {
          left: x * 100 + "%", top: y * 100 + "%", width: w * 100 + "%", height: h * 100 + "%",
        });
        diagram.append(panel);
      }
      const button = element("button", "quiet", name);
      button.type = "button";
      button.setAttribute("aria-label", `Enter ${name} workspace`);
      button.addEventListener("click", () => enter(name));
      card.addEventListener("dblclick", event => {
        if (!event.target.closest("button")) enter(name);
      });
      card.append(diagram, button);
      root.append(card);
    },
  };
}

export function workspaceMap({ initial, open, scheme, direct, onVisible }) {
  const host = document.getElementById("workspace-map");
  const shell = host.parentElement;
  const toggle = document.getElementById("workspace-sidebar-toggle");
  const mapButton = document.getElementById("workspace-map-button");
  let documentLayout = initial;
  let board, opening = false;
  let lastZoom = -Infinity;
  let crossing = false;

  function setVisible(active) {
    shell.toggleAttribute("data-map-open", active);
    host.hidden = !active;
    toggle.disabled = active;
    mapButton.setAttribute("aria-expanded", String(active));
    mapButton.textContent = active ? "Return to workspace" : "Workspace Map";
    onVisible(active);
  }

  function framedTile() {
    const frame = board.getLayoutRects().get(board.navigation.framed)?.node;
    return frame?.kind === "panel" ? frame.selected : null;
  }

  async function enter(name) {
    if (!board || opening || board.getSnapshot().dragging) return;
    opening = true;
    try {
      if (direct() && framedTile()) board.navigation.stepOut();
      if (!await open(name) && board) host.focus();
    } finally {
      opening = false;
    }
  }

  function freshZoom(event, trellis, direction) {
    if (!event.ctrlKey || event.shiftKey || event.metaKey ||
        event.target.closest?.(".trellis") !== trellis.element ||
        event.target.closest("input, select, textarea, [contenteditable], .trellis-menu")) return false;
    const now = performance.now();
    const fresh = now - lastZoom >= ZOOM_PAUSE_MS;
    lastZoom = now;
    if (fresh) crossing = false;
    // Keep the rest of the same gesture from moving the newly visible canvas.
    if (crossing) {
      consumeZoom(event);
      return false;
    }
    return fresh && Math.sign(event.deltaY) === direction && !trellis.getSnapshot().dragging;
  }

  function consumeZoom(event) {
    event.preventDefault();
    event.stopImmediatePropagation();
  }

  return {
    show(names, previews) {
      setVisible(true);
      const defaultLayout = grid(names);
      const types = Object.fromEntries(names.map(name => [tileId(name), tile(name, previews[name], enter)]));
      const options = { types, defaultLayout, navigation: "free", theme: scheme(),
        onMissingType: () => "drop",
        panelMenu: entries => entries.filter(item => item.id !== "hide"),
      };
      if (documentLayout) {
        try {
          board = createWorkspace(host, { ...options, document: documentLayout });
        } catch {
          host.replaceChildren();
        }
      }
      board ??= createWorkspace(host, options);
      for (const name of names) {
        const id = tileId(name);
        if (board.view(id)) continue;
        const largest = [...board.getLayoutRects().values()].filter(entry => entry.node.kind === "panel")
          .reduce((a, b) => !a || a.rect.w * a.rect.h < b.rect.w * b.rect.h ? b : a, null);
        const placement = largest ? { beside: largest.node.id,
          edge: largest.rect.w * host.clientWidth >= largest.rect.h * host.clientHeight ? "right" : "bottom" } : "side";
        board.open(id, { id, focus: false, placement });
      }
      if (direct() && framedTile()) board.navigation.stepOut();
      const current = board;
      const workspacesByTile = new Map(names.map(name => [tileId(name), name]));
      board.on("navigate", frame => {
        const name = workspacesByTile.get(framedTile());
        if (!direct() || !name || opening) return;
        // Let Trellis finish its navigation event before moving back to the wider frame.
        queueMicrotask(() => {
          if (board !== current || current.navigation.framed !== frame) return;
          crossing = performance.now() - lastZoom < ZOOM_PAUSE_MS;
          void enter(name);
        });
      });
      board.element.addEventListener("wheel", event => {
        if (!freshZoom(event, board, -1)) return;
        // A sole docked panel already fills the map in either mode.
        const root = board.getDocument().root;
        const selected = board.navigation.framed ? framedTile() : root?.selected;
        const viewId = event.target.closest("[data-view]")?.dataset.view;
        const name = workspacesByTile.get(viewId);
        if (name && selected === viewId) {
          crossing = true;
          consumeZoom(event);
          void enter(name);
        }
      }, { capture: true, passive: false });
      host.focus();
    },
    hide() {
      documentLayout = board.getDocument();
      board.destroy();
      board = null;
      setVisible(false);
    },
    capture() { return board.getDocument(); },
    bindZoom(workspace, openMap) {
      workspace.element.addEventListener("wheel", event => {
        if (freshZoom(event, workspace, 1) && !workspace.navigation.framed && openMap()) {
          crossing = true;
          consumeZoom(event);
        }
      }, { capture: true, passive: false });
    },
  };
}
