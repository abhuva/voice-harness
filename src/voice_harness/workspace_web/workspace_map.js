import { createDocument, createWorkspace, layout as L } from "./vendor/trellis.js";
import { element } from "./view.js";

const tileId = name => "workspace-" + encodeURIComponent(name);

function mapOverview(document) {
  const { frame, area, ...navigation } = document.navigation ?? {};
  return { ...document, navigation };
}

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

export function workspaceMap({ initial, open, scheme, onVisible }) {
  const host = document.getElementById("workspace-map");
  const shell = host.parentElement;
  const toggle = document.getElementById("workspace-sidebar-toggle");
  const mapButton = document.getElementById("workspace-map-button");
  let documentLayout = initial;
  let board, opening = false;

  function setVisible(active) {
    shell.toggleAttribute("data-map-open", active);
    host.hidden = !active;
    toggle.disabled = active;
    mapButton.setAttribute("aria-expanded", String(active));
    mapButton.textContent = active ? "Return to workspace" : "Workspace Map";
    onVisible(active);
  }

  async function enter(name) {
    if (!board || opening || board.getSnapshot().dragging) return;
    opening = true;
    try {
      if (!await open(name) && board) host.focus();
    } finally {
      opening = false;
    }
  }

  function capture() {
    return mapOverview(board.getDocument({ includeLiftedTab: true }));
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
          board = createWorkspace(host, { ...options, document: mapOverview(documentLayout) });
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
      host.focus();
    },
    hide() {
      documentLayout = capture();
      board.destroy();
      board = null;
      setVisible(false);
    },
    capture,
  };
}
