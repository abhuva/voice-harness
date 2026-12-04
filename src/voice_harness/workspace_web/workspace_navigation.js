import { element, reconcile, setText } from "./view.js";

export const canAddShortcut = panel => Boolean(panel && !panel.fixed && !panel.openFrom);
export const shortcutLabel = (entry, panel) => entry.label ?? panel?.launcherTitle ?? panel?.title ?? entry.panel;

export function launcherIcon(icon) {
  const node = element("span", "launcher-icon", icon ?? "");
  node.setAttribute("aria-hidden", "true");
  return node;
}

export function navigationClient(request) {
  const events = new EventTarget();
  let catalog;
  return {
    catalog() {
      catalog ??= request("/api/module-catalog").then(modules =>
        new Map(modules.map(module => [module.id, module])),
      ).catch(error => {
        catalog = undefined;
        throw error;
      });
      return catalog;
    },
    read: () => request("/api/navigation"),
    async save(draft) {
      const saved = await request("/api/navigation", draft);
      events.dispatchEvent(new CustomEvent("saved", { detail: saved }));
      return saved;
    },
    onSaved(listener) {
      events.addEventListener("saved", event => listener(event.detail));
    },
  };
}

export function bindSidebar(navigation, types, openPanel) {
  const sidebar = document.getElementById("workspace-sidebar");
  const toggle = document.getElementById("workspace-sidebar-toggle");
  const list = document.getElementById("navigation-groups");
  const status = document.getElementById("sidebar-navigation-status");
  const groups = new Map(), shortcuts = new WeakMap();
  let generation = 0;

  function feedback(text, error = false) {
    setText(status, text);
    status.hidden = !text;
    if (error) status.dataset.kind = "error";
    else delete status.dataset.kind;
  }

  function render(saved, catalog) {
    reconcile(list, saved.groups, groups, group => group.id, () => {
      const section = element("details");
      section.open = true;
      section.append(element("summary"), element("div", "action-list"));
      shortcuts.set(section, new Map());
      return section;
    }, (section, group) => {
      section.dataset.navigationGroup = group.id;
      setText(section.firstChild, group.name);
      const entries = group.shortcuts.filter(entry =>
        canAddShortcut(catalog.get(entry.panel)) && Object.hasOwn(types, entry.panel));
      reconcile(section.lastChild, entries, shortcuts.get(section), entry => entry.id, () => {
        const launch = element("button", "launcher");
        launch.type = "button";
        launch.append(launcherIcon(), element("span"));
        launch.addEventListener("click", () => openPanel(launch.dataset.panel));
        return launch;
      }, (launch, entry) => {
        launch.dataset.panel = entry.panel;
        setText(launch.firstChild, types[entry.panel].icon);
        setText(launch.lastChild, shortcutLabel(entry, catalog.get(entry.panel)));
      });
    });
    feedback("");
  }

  async function show(ticket, saved = navigation.read()) {
    try {
      const [layout, catalog] = await Promise.all([saved, navigation.catalog()]);
      if (ticket === generation && !sidebar.hidden) render(layout, catalog);
    } catch (error) {
      if (ticket === generation && !sidebar.hidden)
        feedback(error.message || "Could not load sidebar navigation.", true);
    }
  }

  for (const id of ["modules", "navigation"]) {
    document.getElementById(`open-${id}`).addEventListener("click", () => openPanel(id));
  }
  toggle.addEventListener("click", () => {
    const opening = sidebar.hidden;
    sidebar.hidden = !opening;
    toggle.setAttribute("aria-expanded", String(opening));
    toggle.title = opening ? "Hide workspace sidebar" : "Show workspace sidebar";
    const ticket = ++generation;
    if (opening) {
      feedback("Loading navigation…");
      void show(ticket);
    }
  });
  navigation.onSaved(saved => {
    if (!sidebar.hidden) void show(++generation, saved);
  });
  toggle.disabled = false;
}
