import { emptyDocument, layoutRects, sanitize } from "./vendor/trellis.js";

export const GROUP_TYPE = "window-group";

function mapTree(node, transform, transformStage = stage => stage) {
  if (!node) return node;
  if (node.kind === "panel") return transform(node);
  if (node.kind === "stage") return transformStage({ ...node, child: mapTree(node.child, transform, transformStage) });
  return { ...node, children: node.children.map(child => mapTree(child, transform, transformStage)) };
}

function mapPanels(layout, transform) {
  return {
    ...layout,
    root: mapTree(layout.root, transform),
    floating: layout.floating.map(entry => ({ ...entry, panel: transform(entry.panel) })),
    hidden: layout.hidden.map(entry => ({ ...entry, panel: transform(entry.panel) })),
  };
}

function panelId() {
  return `monitor-${crypto.randomUUID()}`;
}

function split(before, after, axis) {
  return { kind: "split", id: panelId(), axis, weights: [1, 1], children: [before, after] };
}

export function desktopLayout(layout, visible) {
  const { root, views = {}, floating = [], hidden = [] } = layout;
  const nodes = [...layoutRects(root).values()].map(({ node }) => node);
  const stage = nodes.find(node => node.kind === "stage");
  const legacyTile = !stage && nodes.find(node => node.kind === "panel" && node.views.length === 1 &&
    views[node.selected]?.type === "desktopTile");
  const desktop = { kind: "stage", id: stage?.id ?? "monitor-desktop" };
  // Older layouts could dock views inside the stage or hide a view with a tab return target there.
  let nextRoot = mapTree(root, panel => panel === legacyTile ? (visible ? desktop : null) : panel,
    ({ child }) => !visible ? child ?? null : child ? split(desktop, child, "x") : desktop);
  if (visible && !stage && !legacyTile)
    nextRoot = root ? { ...split(desktop, root, "x"), weights: [1, 2] } : desktop;
  const overlay = entry => entry.layer === "stage" ? { ...entry, layer: "overlay" } : entry;
  return {
    ...layout,
    root: nextRoot,
    floating: visible ? floating : floating.map(overlay),
    hidden: hidden.map(entry => {
      const { restore } = entry;
      if (restore?.kind === "tab" && restore.panel && (restore.panel === stage?.id || restore.panel === legacyTile?.id))
        return { ...entry, restore: { kind: "docked", beside: desktop.id, edge: "right", share: 0.5 } };
      return !visible && restore?.layer === "stage" ? { ...entry, restore: overlay(restore) } : entry;
    }),
  };
}

export function migrateGroups(layout) {
  if (!layout?.views || !Array.isArray(layout.floating) || !Array.isArray(layout.hidden)) return layout;
  const views = { ...layout.views };
  const monitorGroups = { ...layout.monitorGroups };
  const outer = mapPanels(layout, panel => {
    if (typeof panel.monitorGroup !== "string" || !panel.monitorGroup.trim()) return panel;
    const { monitorGroup, ...original } = panel;
    const id = `group-view-${panel.id}`;
    const members = Object.fromEntries(panel.views.map(member => [member, views[member]]));
    for (const member of panel.views) delete views[member];
    monitorGroups[id] = sanitize({ ...emptyDocument(), root: original, views: members });
    views[id] = { type: GROUP_TYPE, title: monitorGroup };
    return { kind: "panel", id: panel.id, views: [id], selected: id };
  });
  return { ...outer, views, monitorGroups };
}

export function transferPanel(source, destination, lifted, sourceId, target) {
  const members = lifted.views;
  if (!members.length || members.some(id => !source.views[id] || destination.views[id])) return null;
  let foundSource = false;
  const from = sanitize(mapPanels(source, panel => {
    if (panel.id !== sourceId || !members.every(id => panel.views.includes(id))) return panel;
    foundSource = true;
    return { ...panel, views: panel.views.filter(id => !members.includes(id)) };
  }));
  if (!foundSource) return null;
  const incoming = { kind: "panel", id: panelId(), views: [...members], selected: lifted.selected };
  const views = { ...destination.views };
  for (const id of members) views[id] = source.views[id];
  let into = { ...destination, views };
  if (target?.edge === "tabs") {
    let found = false;
    into = mapPanels(into, panel => {
      if (panel.id !== target.panelId) return panel;
      found = true;
      return { ...panel, views: [...panel.views, ...members], selected: incoming.selected };
    });
    if (!found) return null;
  } else {
    let found = false;
    const dock = panel => {
      found = true;
      const edge = target?.edge ?? "right";
      const axis = edge === "top" || edge === "bottom" ? "y" : "x";
      return edge === "top" || edge === "left" ? split(incoming, panel, axis) : split(panel, incoming, axis);
    };
    const dockTarget = node => node.id === target?.panelId ? dock(node) : node;
    into.root = mapTree(into.root, dockTarget, dockTarget);
    if (!found) {
      if (target?.panelId) return null;
      into.root = into.root ? dock(into.root) : incoming;
    }
  }
  into = sanitize(into);
  if (!members.every(id => into.views[id])) return null;
  return { from, into, selected: incoming.selected };
}

export function dissolveGroup(layout, id, inner) {
  const group = layout.views[id];
  if (group?.type !== GROUP_TYPE || Object.keys(inner.views).some(member => layout.views[member])) return null;
  const isHolder = panel => panel.views.includes(id);
  const retained = new Set();
  mapPanels(layout, panel => {
    if (!isHolder(panel) || panel.views.length > 1) retained.add(panel.id);
    return panel;
  });
  const renamed = new Map();
  const contents = mapPanels(inner, panel => {
    if (!retained.has(panel.id)) return panel;
    const next = panelId();
    renamed.set(panel.id, next);
    return { ...panel, id: next };
  });
  const removeGroup = panel => {
    if (!isHolder(panel)) return panel;
    const views = panel.views.filter(view => view !== id);
    if (!views.length) return null;
    return { ...panel, views, selected: panel.selected === id ? views[0] : panel.selected };
  };
  const keepTabs = entries => entries.map(entry => ({ ...entry, panel: removeGroup(entry.panel) }))
    .filter(entry => entry.panel);
  let usedRoot = false;
  let root = mapTree(layout.root, panel => {
    if (!isHolder(panel)) return panel;
    usedRoot = true;
    const sibling = removeGroup(panel);
    return sibling && contents.root ? split(sibling, contents.root, "x") : sibling ?? contents.root;
  });
  const holders = [...layout.floating, ...layout.hidden].filter(entry => isHolder(entry.panel));
  if (!usedRoot && !holders.length) return null;
  if (!usedRoot && contents.root) root = root ? split(root, contents.root, "x") : contents.root;
  const views = { ...layout.views, ...inner.views };
  delete views[id];
  const floating = keepTabs(layout.floating);
  const top = Math.max(0, ...floating.map(entry => entry.z));
  const hidden = contents.hidden.map(entry => {
    const target = entry.restore.kind === "tab" ? "panel" : "beside";
    const next = renamed.get(entry.restore[target]);
    return next ? { ...entry, restore: { ...entry.restore, [target]: next } } : entry;
  });
  return sanitize({
    ...layout, root, views,
    floating: [...floating, ...contents.floating.map((entry, index) => ({ ...entry, z: top + index + 1 }))],
    hidden: [...keepTabs(layout.hidden), ...hidden],
  });
}
