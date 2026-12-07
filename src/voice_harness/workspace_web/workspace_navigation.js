import { element, reconcile, setText } from "./view.js";

export const canAddShortcut = panel => Boolean(panel && !panel.fixed && !panel.openFrom);
export const shortcutLabel = (entry, panel) => entry.label ?? panel?.launcherTitle ?? panel?.title ?? entry.panel;

export function launcherIcon(icon) {
  const node = element("span", "launcher-icon", icon ?? "");
  node.setAttribute("aria-hidden", "true");
  return node;
}

export function updateDockIcon(node, pin, fallback, images) {
  setText(node.firstChild, fallback ?? "");
  const picture = node.lastChild;
  const reference = pin.icon ?? "";
  if ((picture.dataset.reference ?? "") === reference) return;
  picture.hidden = true;
  node.firstChild.hidden = false;
  picture.removeAttribute("src");
  picture.dataset.reference = reference;
  if (reference) void images.read(reference).then(url => {
    if (picture.dataset.reference === reference) picture.src = url;
  }).catch(() => {
    if (picture.dataset.reference === reference) delete picture.dataset.reference;
  });
}

export function dockIcon() {
  const icon = element("span", "dock-icon");
  icon.setAttribute("aria-hidden", "true");
  const picture = element("img");
  picture.alt = "";
  picture.hidden = true;
  picture.addEventListener("load", () => { picture.hidden = false; icon.firstChild.hidden = true; });
  icon.append(element("span"), picture);
  return icon;
}

export function navigationClient(request, findBookmark) {
  const events = new EventTarget();
  let catalog;
  return {
    catalog() {
      if (!catalog) {
        const loading = request("/api/module-catalog")
          .then(modules => new Map(modules.map(module => [module.id, module])))
          .catch(error => {
            if (catalog === loading) catalog = undefined;
            throw error;
          });
        catalog = loading;
      }
      return catalog;
    },
    link(catalog, id) {
      return catalog.get(id) ?? findBookmark(id);
    },
    bookmarksChanged() {
      events.dispatchEvent(new Event("bookmarks-changed"));
    },
    onBookmarksChanged(listener, signal) {
      events.addEventListener("bookmarks-changed", listener, { signal });
    },
    read: () => request("/api/navigation"),
    readDock: () => request("/api/navigation/dock"),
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

export function bindDock(navigation, types, openPanel, images, feedback) {
  const dock = document.getElementById("workspace-dock");
  const nodes = new Map();
  let generation = 0;

  async function show(ticket, saved) {
    try {
      const { dock: pins = [] } = await saved;
      const catalog = pins.length ? await navigation.catalog() : new Map();
      if (ticket !== generation) return;
      const entries = pins.filter(pin =>
        Object.hasOwn(types, pin.panel) && canAddShortcut(navigation.link(catalog, pin.panel)));
      reconcile(dock, entries, nodes, pin => pin.panel, () => {
        const button = element("button", "dock-shortcut");
        button.type = "button";
        button.append(dockIcon());
        button.addEventListener("click", () => openPanel(button.dataset.panel));
        return button;
      }, (button, pin) => {
        button.dataset.panel = pin.panel;
        const label = shortcutLabel(pin, navigation.link(catalog, pin.panel));
        button.title = label;
        button.setAttribute("aria-label", `Open ${label}`);
        updateDockIcon(button.firstChild, pin, types[pin.panel].icon, images);
      });
      dock.hidden = !entries.length;
    } catch (error) {
      if (ticket === generation) feedback(error.message || "Could not load Dock shortcuts.", true);
    }
  }

  navigation.onSaved(saved => { void show(++generation, saved); });
  navigation.onBookmarksChanged(() => { void show(++generation, navigation.readDock()); });
  void show(++generation, navigation.readDock());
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
        canAddShortcut(navigation.link(catalog, entry.panel)) && Object.hasOwn(types, entry.panel));
      reconcile(section.lastChild, entries, shortcuts.get(section), entry => entry.id, () => {
        const launch = element("button", "launcher");
        launch.type = "button";
        launch.append(launcherIcon(), element("span"));
        launch.addEventListener("click", () => openPanel(launch.dataset.panel));
        return launch;
      }, (launch, entry) => {
        launch.dataset.panel = entry.panel;
        setText(launch.firstChild, types[entry.panel].icon);
        setText(launch.lastChild, shortcutLabel(entry, navigation.link(catalog, entry.panel)));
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
  navigation.onBookmarksChanged(() => {
    if (!sidebar.hidden) void show(++generation);
  });
  toggle.disabled = false;
}
