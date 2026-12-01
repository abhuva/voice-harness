import { choiceList, element } from "./view.js";
import { GROUP_TYPE } from "./workspace_layout.js";

function button(text, activate, className = "") {
  const control = element("button", className, text);
  control.type = "button";
  control.addEventListener("click", activate);
  return control;
}

export function workspaceControls(workspace, specs, groups) {
  const byId = id => document.getElementById(id);
  const menu = byId("workspace-menu");
  const menuButton = byId("workspace-menu-button");
  const jump = byId("group-jump");
  const editor = byId("group-editor");
  const groupName = byId("group-name");
  const feedback = byId("group-feedback");
  const overview = byId("workspace-overview");
  const overviewContents = byId("overview-contents");
  const sections = { sst: "voice", tts: "voice", cloning: "voice",
    sessions: "chat", dbMeters: "chat", profile: "chat", soundControl: "chat",
    localModel: "chat", cloudModel: "chat", hermesChat: "hermes", hermesSettings: "hermes" };
  function openPanel(id) {
    const open = groups.windows().find(view => view.type === id);
    if (open) {
      open.focus(true);
      return;
    }
    const details = ["diagnostics", "routing", "settings"].includes(id) &&
      workspace.views().some(info => info.type !== GROUP_TYPE &&
        info.panelId === "details-group" && info.placement !== "hidden");
    const view = workspace.open(id, { id, placement: details ? { into: "details-group" } : "side" });
    if (view) workspace.navigation.frame(view.panelId);
  }
  for (const [id, spec] of Object.entries(specs)) {
    const launch = button(spec.title, () => {
      menu.hidePopover();
      openPanel(id);
    }, "launcher");
    const icon = element("span", "launcher-icon", spec.icon);
    icon.setAttribute("aria-hidden", "true");
    launch.prepend(icon);
    byId(sections[id] ? sections[id] + "-launchers" : "launchers").append(launch);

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
    menu.hidePopover();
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
    menu.hidePopover();
    groups.overview();
    renderOverview();
    overview.showModal();
  });
  byId("reset").addEventListener("click", () => {
    menu.hidePopover();
    workspace.reset();
  });
  menuButton.disabled = false;
  return openPanel;
}
