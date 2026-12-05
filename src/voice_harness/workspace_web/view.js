/** Shared presentation helpers and the lifecycle of a dockable view. */

export function element(tag, className = "", text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

export function setText(node, value) {
  const text = String(value ?? "");
  if (node.textContent !== text) node.textContent = text;
}

export function setHidden(node, hidden) {
  if (node.hidden !== hidden) node.hidden = hidden;
}

export function reconcile(parent, items, nodes, keyOf, create, update) {
  const keys = items.map(keyOf);
  const wanted = new Set(keys);
  for (const [key, node] of nodes) {
    if (!wanted.has(key)) {
      node.remove();
      nodes.delete(key);
    }
  }
  for (const [index, item] of items.entries()) {
    const key = keys[index];
    let node = nodes.get(key);
    if (!node) {
      node = create(item);
      nodes.set(key, node);
    }
    update(node, item);
    if (parent.children[index] !== node) parent.insertBefore(node, parent.children[index] ?? null);
  }
}

export const percent = value => value == null ? "—" : `${Number(value).toFixed(1)}%`;
export const memory = bytes => bytes == null ? "—" : `${Math.round(bytes / 2 ** 20).toLocaleString()} MiB`;
export const seconds = (value, places = 2) => value == null ? "—" : `${value.toFixed(places)} s`;

export function localTime(value, withDate = false) {
  if (value == null || value === "") return "—";
  const date = new Date(typeof value === "number" ? value * 1000 : value);
  if (!Number.isFinite(date.getTime()) || date.getFullYear() < 1970) return "—";
  const time = date.toLocaleTimeString([], { hour12: false });
  return withDate ? `${date.toLocaleDateString()} ${time}` : time;
}

export function choiceList(select, options, value) {
  const key = JSON.stringify(options);
  if (select.dataset.options !== key) {
    select.replaceChildren(...options.map(([id, name]) => new Option(name, id)));
    select.dataset.options = key;
  }
  if (select.value !== value) select.value = value;
}

export function table(headings, rows) {
  const result = element("table");
  const header = result.createTHead().insertRow();
  for (const heading of headings) {
    const cell = element("th", "", heading);
    cell.scope = "col";
    header.append(cell);
  }
  const body = result.createTBody();
  for (const values of rows) {
    const row = body.insertRow();
    for (const value of values) {
      const cell = row.insertCell();
      if (value instanceof Node) cell.append(value);
      else cell.textContent = value ?? "—";
    }
  }
  return result;
}

const summaries = new WeakMap();

export function summary(root, title, rows) {
  let state = summaries.get(root);
  if (!state) {
    const heading = element("strong", "summary-title");
    const list = element("div");
    root.append(heading, list);
    state = { heading, list, rows: new Map() };
    summaries.set(root, state);
  }
  setText(state.heading, title);
  reconcile(state.list, rows, state.rows, ([label]) => label, () => {
    const row = element("div", "summary-row");
    row.append(element("span"), element("strong"));
    return row;
  }, (row, [label, value]) => {
    setText(row.firstChild, label);
    setText(row.lastChild, value);
  });
}

export function localPanel(title, icon, mount, { minSize = { width: 300, height: 180 }, className } = {}) {
  return {
    title, icon, singleton: true, minSize,
    mount(root) {
      const panel = element("section", "view-body ui-panel");
      if (className) panel.classList.add(className);
      root.classList.add("monitor-view");
      root.append(panel);
      const lifetime = new AbortController();
      mount(panel, lifetime.signal);
      return () => lifetime.abort();
    },
  };
}

function focusPanel({ workspace, panelId }) {
  if (workspace.navigation.toggle(panelId)) return;
  const layout = workspace.getDocument();
  const floating = layout.floating.find(entry => entry.panel.id === panelId);
  if (!floating) return;
  if (floating.layer === "stage") {
    const stage = [...workspace.getLayoutRects().values()].find(({ node }) => node.kind === "stage")?.node;
    if (stage && (layout.navigation?.area || stage.id !== (workspace.navigation.framed ?? layout.root?.id))) {
      workspace.navigation.frame("stage");
      return;
    }
  }
  const rect = { x: 0.02, y: 0.02, w: 0.96, h: 0.96 };
  workspace.setDocument({ ...layout, floating: layout.floating.map(entry =>
    entry === floating ? { ...entry, rect } : entry) });
}

export function viewType(spec, store, selectInputs) {
  return {
    title: spec.title,
    singleton: true,
    minSize: { width: Math.min(spec.fullWidth ?? 430, 400), height: spec.minHeight ?? 230 },
    icon: spec.icon,
    mount(root, view) {
      const full = element("section", "view-body");
      const compact = element("section", "view-compact");
      const contents = element("div");
      const focus = element("button", "quiet focus-view", "Focus view");
      const icon = element("span", "panel-icon", spec.icon);
      focus.addEventListener("click", () => focusPanel(view));
      compact.append(contents, focus, icon);
      root.classList.add("monitor-view");
      root.append(full, compact);
      const updateFull = spec.mount(full, store);
      let level, hidden, latest;
      function presentation(state) {
        const width = view.size.width * view.scale;
        const height = view.size.height * view.scale;
        const next = width < 160 || height < 65 ? "icon" :
          width < (spec.fullWidth ?? 430) || height < (spec.fullHeight ?? 225) ? "compact" : "full";
        const visible = view.visible && !document.hidden;
        const inputs = selectInputs(state);
        if (latest && inputs.every((value, index) => value === latest[index]) && level === next && hidden === !visible)
          return;
        level = next;
        hidden = !visible;
        latest = inputs;
        const snapshot = state.snapshot;
        const indication = snapshot || spec.offline ? spec.indicator(snapshot, state) : "";
        const badge = indication || null;
        if (view.badge !== badge) view.setBadge(badge);
        if (!visible) return;
        setHidden(full, level !== "full");
        setHidden(compact, level === "full");
        setHidden(contents, level !== "compact");
        setHidden(focus, level !== "compact");
        setHidden(icon, level !== "icon");
        if (root.dataset.detail !== level) root.dataset.detail = level;
        if (level === "full" && (snapshot || spec.offline)) updateFull(snapshot, state);
        else if (level === "compact") {
          if (snapshot || spec.offline) spec.compact(contents, snapshot, state);
          else summary(contents, spec.title, [["Host", "Waiting for data"]]);
        }
        else if (level === "icon") {
          const title = indication ? `${spec.title} · ${indication}` : spec.title;
          if (icon.title !== title) icon.title = title;
        }
      }
      const update = () => presentation(store.state);
      const cleanup = [store.subscribe(update), view.on("resize", update),
        view.on("scale", update), view.on("visibility", update)];
      document.addEventListener("visibilitychange", update);
      queueMicrotask(update);
      return () => {
        document.removeEventListener("visibilitychange", update);
        cleanup.forEach(fn => fn());
      };
    },
  };
}
