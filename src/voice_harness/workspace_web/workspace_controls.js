import { choiceList, element } from "./view.js";
import { openFloatingPanel } from "./workspace_desktop.js";

function button(text, activate, className = "") {
  const control = element("button", className, text);
  control.type = "button";
  control.addEventListener("click", activate);
  return control;
}

const clampContentZoom = percent => Math.min(200, Math.max(50, percent));

function contentZoom(view) {
  const { contentZoom } = view.params;
  return Number.isInteger(contentZoom) ? clampContentZoom(contentZoom) : 100;
}

export function zoomablePanels(host, types) {
  const views = new WeakMap();
  const surfaceSelector = '[data-trellis-part="surface"]';
  const panelSelector = `${surfaceSelector}, [data-trellis-part="panel"], [data-trellis-part="tabbar"]`;

  function adjust(target, direction) {
    const panel = target?.closest?.(`${panelSelector}, :modal, :popover-open`);
    if (!panel?.matches(panelSelector) || !host.contains(panel)) return false;
    const tab = panel.matches(surfaceSelector) ? null : panel.querySelector('[role="tab"][aria-selected="true"]');
    const surface = tab ? document.getElementById(tab.getAttribute("aria-controls")) : panel;
    const view = views.get(surface);
    if (!view?.visible) return false;
    const current = contentZoom(view);
    const next = clampContentZoom(current + 10 * direction);
    if (next !== current) view.setParams({ contentZoom: next });
    return true;
  }

  // The desktop window forwards wheel input even over cross-origin frames.
  window.monitorZoomPanel = (x, y, direction) => adjust(document.elementFromPoint(x, y), direction);
  host.addEventListener("wheel", event => {
    if (!event.shiftKey || event.ctrlKey || event.altKey || event.metaKey) return;
    const direction = -Math.sign(event.deltaY || event.deltaX);
    if (direction && adjust(event.target, direction)) {
      event.preventDefault();
      event.stopPropagation();
    }
  }, { capture: true, passive: false });

  return Object.fromEntries(Object.entries(types).map(([id, type]) => [id, {
    ...type,
    mount(root, view, outlets) {
      const surface = root.parentElement;
      const content = element("div", "panel-content-zoom");
      root.append(content);
      views.set(surface, view);
      function syncZoom() {
        const percent = contentZoom(view);
        const value = percent === 100 ? "" : String(percent / 100);
        if (content.style.zoom !== value) content.style.zoom = value;
      }
      syncZoom();
      const cleanup = type.mount(content, view, outlets);
      const unsubscribe = view.on("change", syncZoom);
      return () => {
        unsubscribe();
        views.delete(surface);
        cleanup?.();
      };
    },
  }]));
}

export function workspaceControls(workspace, specs, groups, reset) {
  const byId = id => document.getElementById(id);
  const jump = byId("group-jump");
  const editor = byId("group-editor");
  const groupName = byId("group-name");
  const feedback = byId("group-feedback");
  const overview = byId("workspace-overview");
  const overviewContents = byId("overview-contents");
  function openPanel(id, params) {
    if (!Object.hasOwn(specs, id)) return;
    const launcher = specs[id];
    const type = launcher.target ?? id;
    params = launcher.params ?? params;
    const multiple = specs[type].singleton === false;
    const samePanel = view => !multiple || (params?.shortcut
      ? view.params.shortcut === params.shortcut
      : params?.session && view.params.host === params.host && view.params.session === params.session);
    const open = groups.windows().find(view => view.type === type && samePanel(view));
    if (open) open.focus();
    else openFloatingPanel(workspace, type, { ...(multiple ? {} : { id }), params,
      ...(launcher.target ? { title: launcher.title } : {}) });
  }
  function refreshGroups() {
    const current = new Map(groups.groups().map(group => [group.id, group.title]));
    choiceList(jump, [["", "Jump to group"], ...current], "");
    jump.hidden = !current.size;
  }

  jump.addEventListener("change", () => {
    const group = groups.groups().find(item => item.id === jump.value);
    jump.value = "";
    if (group) groups.focus(group);
  });
  workspace.on("change", refreshGroups);
  workspace.on("navigate", refreshGroups);
  refreshGroups();

  byId("new-group").addEventListener("click", () => {
    byId("group-form").reset();
    feedback.textContent = "";
    editor.showModal();
  });
  byId("cancel-group").addEventListener("click", () => editor.close());
  byId("group-form").addEventListener("submit", event => {
    event.preventDefault();
    const name = groupName.value.trim();
    if (!name) {
      feedback.textContent = "Enter a group name.";
      return;
    }
    if (groups.groups().some(group => group.title.toLowerCase() === name.toLowerCase())) {
      feedback.textContent = "Choose a different name. A group already uses that name.";
      return;
    }
    editor.close();
    groups.create(name);
    groups.overview();
  });

  function overviewSection(title) {
    const section = element("section", "overview-section");
    section.append(element("h3", "", title));
    overviewContents.append(section);
    return section;
  }

  function renderOverview() {
    overviewContents.replaceChildren();
    const currentGroups = groups.groups();
    const views = groups.windows();
    if (currentGroups.length) {
      const section = overviewSection("Groups");
      for (const group of currentGroups) {
        const row = element("div", "overview-group");
        const description = views.filter(view => view.group === group.title).map(view => view.title).join(", ");
        const focus = button(group.title, () => {
          overview.close();
          groups.focus(group);
        }, "launcher");
        const dissolve = button("Ungroup", () => {
          groups.dissolve(group);
          renderOverview();
          overview.querySelector("button").focus();
        }, "quiet");
        dissolve.setAttribute("aria-label", `Ungroup ${group.title}`);
        row.append(focus, dissolve, element("span", "muted", description || "Empty group"));
        section.append(row);
      }
    }
    const section = overviewSection("Windows");
    if (!views.length) section.append(element("p", "muted", "No windows open."));
    for (const view of views) {
      const focus = button(view.title, () => {
        overview.close();
        view.focus();
      }, "launcher");
      if (view.group || view.placement === "hidden") {
        focus.append(element("span", "muted", view.group ?? "Hidden"));
      }
      section.append(focus);
    }
  }

  byId("overview").addEventListener("click", () => {
    groups.overview();
    renderOverview();
    overview.showModal();
  });
  byId("reset").addEventListener("click", reset);
  return openPanel;
}
