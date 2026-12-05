import { createWorkspace, emptyDocument, sanitize } from "./vendor/trellis.js";
import { element } from "./view.js";
import { openFloatingPanel } from "./workspace_desktop.js";
import { dissolveGroup, GROUP_TYPE, transferPanel } from "./workspace_layout.js";

function dropPosition(panel, tabbar, event, desktop = false) {
  const box = panel.getBoundingClientRect();
  if (tabbar) return { edge: "tabs", box: tabbar.getBoundingClientRect() };
  const x = event.clientX - box.left;
  const y = event.clientY - box.top;
  const widthUnit = desktop ? 1 : box.width;
  const heightUnit = desktop ? 1 : box.height;
  const [distance, edge] = [
    [x / widthUnit, "left"], [(box.width - x) / widthUnit, "right"],
    [y / heightUnit, "top"], [(box.height - y) / heightUnit, "bottom"],
  ].reduce((nearest, side) => side[0] < nearest[0] ? side : nearest);
  const horizontal = edge === "left" || edge === "right";
  if (desktop && distance > Math.min(64, (horizontal ? box.width : box.height) * 0.28)) return null;
  const width = horizontal ? box.width / 2 : box.width;
  const height = horizontal ? box.height : box.height / 2;
  return { edge, box: { left: box.left + (edge === "right" ? width : 0),
    top: box.top + (edge === "bottom" ? height : 0), width, height } };
}

export function workspaceGroups(types, initial, theme, layoutChanged) {
  const saved = new Map(Object.entries(initial ?? {}));
  const mounted = new Map();
  const roots = new Map();
  const returnZone = document.getElementById("return-panel");
  const indicator = element("div", "group-drop-preview");
  indicator.hidden = true;
  indicator.setAttribute("aria-hidden", "true");
  document.body.append(indicator);
  let outer;

  function clearDrop() {
    indicator.hidden = true;
    returnZone.hidden = true;
    delete returnZone.dataset.selected;
  }

  function externalDrop(source, lifted, sourceId, event) {
    indicator.hidden = true;
    delete returnZone.dataset.selected;
    if (lifted.views.some(id => source.workspace.getDocument().views[id]?.type === GROUP_TYPE)) return;
    returnZone.hidden = !source.id;
    const hit = document.elementsFromPoint(event.clientX, event.clientY).find(node => {
      if (node.closest(".trellis") !== source.workspace.element) return true;
      const surface = node.closest('[data-trellis-part="surface"]');
      return !node.closest("[data-lifted]") && !lifted.views.includes(surface?.dataset.view);
    });
    if (!hit) return;
    const returning = source.id && returnZone.contains(hit);
    const destination = returning ? outer : roots.get(hit.closest(".trellis"));
    if (!destination || destination === source) return;
    const surface = returning ? null : hit.closest('[data-trellis-part="surface"]');
    let panel = returning ? null : hit.closest('[data-trellis-part="panel"]');
    const tabbar = returning ? null : hit.closest('[data-trellis-part="tabbar"]');
    const views = destination.workspace.views();
    const surfaceView = views.find(view => view.id === surface?.dataset.view);
    const hitPanel = surfaceView?.panelId ?? tabbar?.dataset.panel;
    if (hitPanel) panel = destination.workspace.element.querySelector(
      `[data-trellis-part="panel"][data-panel="${CSS.escape(hitPanel)}"]`);
    const backdrop = destination.workspace.slots.backdrop;
    const stage = hit === backdrop && [...destination.workspace.getLayoutRects().values()]
      .find(({ node }) => node.kind === "stage")?.node;
    const panelId = stage?.id ??
      (panel?.closest(".trellis") === destination.workspace.element ? panel.dataset.panel : null);
    const targetView = views.find(view => view.panelId === panelId);
    if (targetView?.type === GROUP_TYPE) return;
    const target = stage ? dropPosition(backdrop, null, event, true) : panelId ? dropPosition(panel, tabbar, event) : {
      edge: "right", box: (returning ? returnZone : destination.workspace.element).getBoundingClientRect(),
    };
    if (!target || targetView?.placement === "floating" && target.edge !== "tabs") return;
    const { left, top, width, height } = target.box;
    Object.assign(indicator.style, { left: `${left}px`, top: `${top}px`,
      width: `${width}px`, height: `${height}px` });
    indicator.hidden = false;
    if (returning) returnZone.dataset.selected = "";
    return () => {
      const layouts = transferPanel(source.workspace.getDocument(), destination.workspace.getDocument(),
        lifted, sourceId, { panelId, edge: target.edge });
      if (!layouts) return;
      source.workspace.setDocument(layouts.from);
      destination.workspace.setDocument(layouts.into);
      if (returning) outer.workspace.navigation.overview();
      destination.workspace.focus(layouts.selected);
    };
  }

  function dragOptions(entry) {
    return {
      externalDrop: (panel, sourceId, event) => externalDrop(entry, panel, sourceId, event),
      clearExternalDrop: clearDrop,
    };
  }

  function groupDocument(stored) {
    return stored ? sanitize(stored, type => Object.hasOwn(types, type)) : emptyDocument();
  }

  const groupType = {
    title: "Window group",
    icon: "▦",
    gestures: "exclusive",
    minSize: { width: 260, height: 190 },
    mount(root, view) {
      root.classList.add("group-surface");
      const content = element("div", "group-content");
      const hint = element("p", "group-empty", "Drag a panel here");
      const feedback = element("p", "group-feedback");
      feedback.setAttribute("role", "status");
      root.append(content, hint, feedback);
      const entry = { id: view.id };
      entry.workspace = createWorkspace(content, {
        ...dragOptions(entry),
        types, theme, navigation: "free", label: view.title,
        document: groupDocument(saved.get(view.id)),
      });
      mounted.set(view.id, entry);
      roots.set(entry.workspace.element, entry);
      function record() {
        const layout = entry.workspace.getDocument();
        saved.set(view.id, layout);
        hint.hidden = !!layout.root || !!layout.floating.length;
        feedback.textContent = "";
      }
      entry.workspace.on("change", () => {
        record();
        layoutChanged();
      });
      entry.workspace.on("focus", layoutChanged);
      entry.workspace.element.addEventListener("keydown", event => {
        if (event.key === "Escape" && !event.defaultPrevented && !entry.workspace.navigation.framed &&
            outer?.workspace.navigation.framed === view.panelId) {
          event.preventDefault();
          outer.workspace.navigation.overview();
        }
      });
      record();
      view.guardClose(() => {
        if (!entry.workspace.views().length) return true;
        feedback.textContent = "Use Ungroup in Overview to keep this group’s windows.";
        return false;
      });
      return () => {
        roots.delete(entry.workspace.element);
        mounted.delete(view.id);
        entry.workspace.destroy();
      };
    },
  };

  function groups() {
    return outer.workspace.views({ type: GROUP_TYPE });
  }

  function layoutOf(id) {
    return mounted.get(id)?.workspace.getDocument({ includeLiftedTab: true }) ?? saved.get(id) ?? emptyDocument();
  }

  function focus(group, entireGroup = true) {
    outer.workspace.focus(group.id);
    outer.workspace.navigation.frame(group.panelId);
    if (entireGroup) mounted.get(group.id)?.workspace.navigation.overview();
  }

  return {
    type: groupType,
    attach(workspace) {
      outer = { workspace };
      roots.set(workspace.element, outer);
      workspace.update({
        ...dragOptions(outer),
        allowTabDrop: (source, target) => ![...source.views, ...target?.views ?? []]
          .some(id => workspace.getDocument().views[id]?.type === GROUP_TYPE),
      });
    },
    restore(layout, groupLayouts) {
      clearDrop();
      const previous = new Map(mounted);
      const next = new Map(Object.entries(groupLayouts ?? {}));
      saved.clear();
      for (const [id, document] of next) saved.set(id, document);
      outer.workspace.setDocument(layout, { animate: false });
      for (const [id, entry] of mounted) {
        if (previous.get(id) === entry)
          entry.workspace.setDocument(groupDocument(next.get(id)), { animate: false });
      }
    },
    groups,
    create(name) {
      return openFloatingPanel(outer.workspace, GROUP_TYPE, {
        id: `group-${crypto.randomUUID()}`, title: name,
      });
    },
    focus,
    overview() {
      outer.workspace.navigation.overview();
      for (const { workspace } of mounted.values()) workspace.navigation.overview();
    },
    dissolve(group) {
      const next = dissolveGroup(outer.workspace.getDocument(), group.id, layoutOf(group.id));
      if (next) outer.workspace.setDocument(next);
    },
    windows() {
      const windows = outer.workspace.views().filter(view => view.type !== GROUP_TYPE)
        .map(view => ({ ...view, focus() {
          outer.workspace.focus(view.id);
        } }));
      for (const group of groups()) {
        for (const [id, record] of Object.entries(layoutOf(group.id).views)) {
          windows.push({
            id, type: record.type, params: record.params ?? {}, title: record.title ?? types[record.type]?.title ?? id,
            group: group.title, focus() {
              focus(group, false);
              const inner = mounted.get(group.id)?.workspace;
              inner?.focus(id);
            },
          });
        }
      }
      return windows;
    },
    setTheme(value) {
      theme = value;
      for (const { workspace } of mounted.values()) workspace.update({ theme });
    },
    serialize() {
      const active = new Set(groups().map(group => group.id));
      for (const id of saved.keys()) if (!active.has(id)) saved.delete(id);
      return Object.fromEntries([...active].map(id => [id, layoutOf(id)]));
    },
  };
}
