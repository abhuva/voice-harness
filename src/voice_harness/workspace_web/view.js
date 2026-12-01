/** Shared presentation helpers and the lifecycle of a dockable view. */

export function element(tag, className = "", text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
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

export function summary(root, title, rows) {
  const heading = element("strong", "summary-title", title);
  const lines = rows.map(([label, value]) => {
    const row = element("div", "summary-row");
    row.append(element("span", "", label), element("strong", "", value));
    return row;
  });
  root.replaceChildren(heading, ...lines);
}

export function viewType(spec, store) {
  return {
    title: spec.title,
    singleton: true,
    minSize: { width: Math.min(spec.fullWidth ?? 430, 400), height: 230 },
    icon: spec.icon,
    mount(root, view) {
      const full = element("section", "view-body");
      const compact = element("section", "view-compact");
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
        if (state === latest && level === next && hidden === !visible) return;
        level = next;
        hidden = !visible;
        latest = state;
        const snapshot = state.snapshot;
        const indication = snapshot ? spec.indicator(snapshot) : "";
        const badge = indication || null;
        if (view.badge !== badge) view.setBadge(badge);
        if (!visible) return;
        full.hidden = level !== "full";
        compact.hidden = level === "full";
        root.dataset.detail = level;
        if (!snapshot) {
          if (level !== "full") summary(compact, spec.title, [["Host", "Waiting for data"]]);
          return;
        }
        if (level === "full") updateFull(snapshot, state);
        else if (level === "compact") {
          spec.compact(compact, snapshot);
          const focus = element("button", "quiet focus-view", "Focus view");
          focus.addEventListener("click", () => view.workspace.navigation.toggle(view.panelId));
          compact.append(focus);
        }
        else {
          const icon = element("span", "panel-icon", spec.icon);
          icon.title = indication ? `${spec.title} · ${indication}` : spec.title;
          compact.replaceChildren(icon);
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
