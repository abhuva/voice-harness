import { button, field, status } from "./operator_forms.js";
import { choiceList, element, localPanel } from "./view.js";

const groupLimit = 32;
const searchText = value => value.toLocaleLowerCase().replace(/[-_]/g, " ");
const shortcut = panel => !panel.fixed && !panel.openFrom;
const byTitle = (left, right) => left.title.localeCompare(right.title);

const panelStyle = { className: "navigation-panel", minSize: { width: 340, height: 240 } };

function report(message, text, error = false) {
  message.textContent = text;
  if (error) message.dataset.kind = "error";
  else delete message.dataset.kind;
}

function moduleBrowser(root, signal, navigation, openPanel, addShortcut) {
  const filters = element("div", "navigation-toolbar");
  const query = field(filters, "Search modules", "search");
  const category = field(filters, "Category", "select");
  root.append(filters);
  const message = status(root);
  const results = element("ul", "module-results");
  results.setAttribute("aria-label", "Modules");
  root.append(results);
  const retry = button(root, "Retry loading modules", load);
  let modules = [], catalog;
  query.addEventListener("input", render);
  category.addEventListener("change", render);

  function render() {
    const terms = searchText(query.value).trim().split(/\s+/).filter(Boolean);
    const matches = modules.filter(({ panel, text }) =>
      (!category.value || category.value === panel.category) && terms.every(term => text.includes(term)));
    report(message, matches.length === 1 ? "1 module" : `${matches.length} modules`);
    results.replaceChildren(...matches.map(({ panel }) => {
      const row = element("li");
      const title = element("h3", "", panel.title);
      const tags = element("p", "muted", [panel.category, ...panel.tags].join(" · "));
      const actions = element("div", "navigation-toolbar");
      const destination = catalog?.get(panel.openFrom);
      const launch = button(actions, destination ? `Open ${destination.title}` : panel.launcherTitle ?? "Open",
        () => openPanel(panel.openFrom ?? panel.id));
      if (!panel.openFrom && !panel.launcherTitle) launch.setAttribute("aria-label", `Open ${panel.title}`);
      if (shortcut(panel)) {
        const add = button(actions, "Add to sidebar", () => addShortcut(panel.id));
        add.setAttribute("aria-label", `Add ${panel.title} to sidebar`);
      }
      row.append(title, element("p", "", panel.summary), tags, actions);
      return row;
    }));
  }

  async function load() {
    retry.hidden = query.disabled = category.disabled = true;
    report(message, "Loading modules…");
    try {
      catalog = await navigation.catalog();
      if (signal.aborted) return;
      modules = [...catalog.values()].sort(byTitle).map(panel => ({ panel,
        text: searchText([panel.title, panel.launcherTitle, panel.summary, panel.category, ...panel.tags].join(" ")),
      }));
      const categories = [...new Set(modules.map(({ panel }) => panel.category))].sort();
      choiceList(category, [["", "All categories"], ...categories.map(name => [name, name])], "");
      query.disabled = category.disabled = false;
      render();
    } catch (error) {
      if (signal.aborted) return;
      report(message, error.message || "Could not load modules.", true);
      retry.hidden = false;
    }
  }

  void load();
}

export function navigationPanels(navigation, openPanel) {
  const events = new EventTarget();
  const expanded = new Set();
  let base, draft, catalog, pending, selectedPanel, selectedGroup;
  let notice = "", error = "", reload = false;
  const changed = () => events.dispatchEvent(new Event("change"));
  const dirty = () => draft && JSON.stringify(draft) !== JSON.stringify(base.groups);

  function setDraft(saved) {
    base = saved;
    draft = structuredClone(saved.groups);
  }

  async function load() {
    if (pending) return;
    pending = "Loading navigation…";
    changed();
    try {
      const [saved, modules] = await Promise.all([navigation.read(), navigation.catalog()]);
      catalog = modules;
      setDraft(saved);
      reload = false;
      notice = error = "";
    } catch (failure) {
      error = failure.message || "Could not load navigation.";
      reload = true;
    } finally {
      pending = "";
      changed();
    }
  }

  async function save() {
    if (!dirty() || pending || reload) return;
    pending = "Saving navigation…";
    changed();
    try {
      setDraft(await navigation.save({ revision: base.revision, groups: draft }));
      notice = "Navigation saved.";
      error = "";
    } catch (failure) {
      error = failure.message || "Could not save navigation.";
      reload = failure.code === "navigation-changed";
      if (reload) error += " Reload saved navigation to discard this draft and start again.";
    } finally {
      pending = "";
      changed();
    }
  }

  function addShortcut(id) {
    selectedPanel = id;
    openPanel("navigation");
    changed();
  }

  function editor(root, signal) {
    const toolbar = element("div", "navigation-toolbar");
    root.append(toolbar);
    const apply = button(toolbar, "Save navigation", save, true);
    const discard = button(toolbar, "Discard changes", () => {
      setDraft(base);
      edited();
    });
    const retry = button(toolbar, "Reload saved navigation", load);
    const message = status(root);
    const editorFields = element("fieldset", "navigation-fields");
    root.append(editorFields);
    const create = element("form", "navigation-toolbar");
    editorFields.append(create);
    const groupName = field(create, "New group name", "text", { maxLength: 40, required: true });
    const createButton = button(create, "Create group");
    createButton.type = "submit";
    const add = element("div", "navigation-toolbar");
    editorFields.append(add);
    const panelPicker = field(add, "Available panel", "select");
    const groupPicker = field(add, "Add to group", "select");
    const addButton = button(add, "Add shortcut", () => {
      const group = draft.find(item => item.id === selectedGroup);
      if (!group || !selectedPanel) return;
      const id = selectedPanel;
      group.panels.push(id);
      selectedPanel = "";
      expanded.add(group.id);
      edited(`${title(id)} added to ${group.name}.`);
    });
    const groupList = element("div", "navigation-edit-groups");
    editorFields.append(groupList);
    let drag, marker;

    const title = id => catalog.get(id)?.title ?? `${id} (unavailable)`;
    const groupChoices = () => draft.map(group => [group.id, group.name]);

    function edited(text = "") {
      notice = text;
      if (!reload) error = "";
      changed();
    }

    function validName(name, ownId) {
      if (!name || draft.some(group => group.id !== ownId &&
          group.name.toLocaleLowerCase() === name.toLocaleLowerCase())) {
        report(message, name ? "Use a different name for each sidebar group." : "Enter a group name.", true);
        return false;
      }
      return true;
    }

    create.addEventListener("submit", event => {
      event.preventDefault();
      const name = groupName.value.trim();
      if (draft.length >= groupLimit || !validName(name)) return;
      const id = `group-${crypto.randomUUID()}`;
      draft.push({ id, name, panels: [] });
      selectedGroup = id;
      expanded.add(id);
      create.reset();
      edited(`Created ${name}.`);
      groupName.focus();
    });
    panelPicker.addEventListener("change", () => {
      selectedPanel = panelPicker.value;
      addButton.disabled = !selectedPanel || !selectedGroup;
    });
    groupPicker.addEventListener("change", () => {
      selectedGroup = groupPicker.value;
      addButton.disabled = !selectedPanel || !selectedGroup;
    });

    function reorder(list, from, to) {
      if (from === to) return;
      list.splice(to, 0, list.splice(from, 1)[0]);
      edited();
    }

    function moveShortcut(origin, id, target, anchor, after = false) {
      if (anchor === id) return;
      origin.panels.splice(origin.panels.indexOf(id), 1);
      const index = anchor ? target.panels.indexOf(anchor) + Number(after) : target.panels.length;
      target.panels.splice(index, 0, id);
      expanded.add(target.id);
      edited(`${title(id)} moved to ${target.name}.`);
    }

    function clearMarker() {
      if (marker) delete marker.dataset.drop;
      marker = undefined;
    }

    function draggable(handle, source) {
      handle.draggable = true;
      handle.addEventListener("dragstart", event => {
        if (pending) return event.preventDefault();
        drag = source;
        event.dataTransfer.effectAllowed = "move";
        event.dataTransfer.setData("text/plain", source.panel ?? source.group.id);
      });
      handle.addEventListener("dragend", () => {
        drag = undefined;
        clearMarker();
      });
    }

    function dropTarget(node, zone, accepts, drop) {
      const position = event => {
        if (zone === "inside") return zone;
        const { top, height } = node.getBoundingClientRect();
        return event.clientY < top + height / 2 ? "before" : "after";
      };
      node.addEventListener("dragover", event => {
        if (!drag || pending || !accepts(drag)) return;
        event.preventDefault();
        event.stopPropagation();
        event.dataTransfer.dropEffect = "move";
        if (marker !== node) clearMarker();
        marker = node;
        marker.dataset.drop = position(event);
      });
      node.addEventListener("dragleave", event => {
        if (marker === node && !node.contains(event.relatedTarget)) clearMarker();
      });
      node.addEventListener("drop", event => {
        if (!drag || pending || !accepts(drag)) return;
        event.preventDefault();
        event.stopPropagation();
        const source = drag;
        drag = undefined;
        clearMarker();
        drop(source, position(event));
      });
    }

    function control(parent, label, name, id, action, disabled = false) {
      const item = button(parent, label, action);
      item.setAttribute("aria-label", name);
      item.dataset.focus = id;
      item.disabled = disabled;
      return item;
    }

    function renderShortcut(list, group, id, index) {
      const name = title(id);
      const row = element("li", "navigation-shortcut");
      const handle = element("span", "navigation-drag-handle", "⋮⋮");
      handle.title = `Drag ${name}`;
      handle.setAttribute("aria-hidden", "true");
      draggable(handle, { group, panel: id });
      row.append(handle, element("span", "", name));
      const actions = element("div", "navigation-toolbar");
      row.append(actions);
      const move = element("select");
      move.setAttribute("aria-label", `Move ${name} to group`);
      move.dataset.focus = `move-${id}`;
      choiceList(move, [["", "Move to group…"], ...groupChoices().filter(([key]) => key !== group.id)], "");
      move.disabled = draft.length < 2;
      actions.append(move);
      move.addEventListener("change", () => {
        const target = draft.find(item => item.id === move.value);
        if (target) moveShortcut(group, id, target);
      });
      control(actions, "↑", `Move ${name} up`, `up-${id}`,
        () => reorder(group.panels, index, index - 1), index === 0);
      control(actions, "↓", `Move ${name} down`, `down-${id}`,
        () => reorder(group.panels, index, index + 1), index === group.panels.length - 1);
      control(actions, "Remove", `Remove ${name} shortcut`, `remove-${id}`, () => {
        group.panels.splice(index, 1);
        edited(`${name} removed from the sidebar draft.`);
        groupList.querySelector(`[data-focus="group-${group.id}"]`)?.focus();
      });
      dropTarget(row, "between", source => Boolean(source.panel), (source, position) =>
        moveShortcut(source.group, source.panel, group, id, position === "after"));
      list.append(row);
    }

    function renderGroup(group, index) {
      const section = element("details", "navigation-edit-group");
      section.open = expanded.has(group.id);
      const heading = element("summary", "", group.name);
      heading.dataset.focus = `group-${group.id}`;
      heading.title = "Drag to reorder this group or drop a shortcut here";
      draggable(heading, { group });
      dropTarget(heading, "between", () => true, (source, position) => {
        if (source.panel) return moveShortcut(source.group, source.panel, group);
        if (source.group === group) return;
        const from = draft.indexOf(source.group);
        const to = index + Number(position === "after") - Number(from < index);
        reorder(draft, from, to);
      });
      section.append(heading);
      section.addEventListener("toggle", () => {
        if (!section.isConnected) return;
        if (section.open) expanded.add(group.id);
        else expanded.delete(group.id);
      });

      const actions = element("form", "navigation-toolbar navigation-group-actions");
      const rename = field(actions, "Group name", "text", { value: group.name, maxLength: 40, required: true });
      const nameButton = button(actions, "Rename");
      nameButton.type = "submit";
      actions.addEventListener("submit", event => {
        event.preventDefault();
        const name = rename.value.trim();
        if (name === group.name || !validName(name, group.id)) return;
        group.name = name;
        edited(`Renamed group to ${name}.`);
        groupList.querySelector(`[data-focus="group-${group.id}"]`)?.focus();
      });
      control(actions, "↑", `Move group ${group.name} up`, `up-${group.id}`,
        () => reorder(draft, index, index - 1), index === 0);
      control(actions, "↓", `Move group ${group.name} down`, `down-${group.id}`,
        () => reorder(draft, index, index + 1), index === draft.length - 1);
      control(actions, "Delete group", `Delete group ${group.name}`, `delete-${group.id}`, () => {
        draft.splice(index, 1);
        expanded.delete(group.id);
        edited(`Deleted ${group.name}.`);
        groupName.focus();
      });
      const list = element("ul", "navigation-shortcuts");
      list.setAttribute("aria-label", `${group.name} shortcuts`);
      dropTarget(list, "inside", source => Boolean(source.panel), source =>
        moveShortcut(source.group, source.panel, group));
      group.panels.forEach((id, position) => renderShortcut(list, group, id, position));
      if (!group.panels.length) list.append(element("li", "muted", "No shortcuts"));
      section.append(actions, list);
      return section;
    }

    function render() {
      editorFields.hidden = !draft;
      editorFields.disabled = Boolean(pending);
      apply.disabled = !dirty() || Boolean(pending) || reload;
      discard.disabled = !dirty() || Boolean(pending) || reload;
      retry.hidden = !reload;
      retry.disabled = Boolean(pending);
      report(message, pending || error || [notice, dirty() && "Unsaved changes."].filter(Boolean).join(" "),
        Boolean(error && !pending));
      if (!draft || pending) return;
      const focus = document.activeElement?.dataset.focus;
      const pinned = new Set(draft.flatMap(group => group.panels));
      const available = [...catalog.values()].filter(panel => shortcut(panel) && !pinned.has(panel.id)).sort(byTitle);
      if (selectedPanel && pinned.has(selectedPanel)) {
        const group = draft.find(item => item.panels.includes(selectedPanel));
        expanded.add(group.id);
        report(message, `${title(selectedPanel)} is already in ${group.name}.`);
        selectedPanel = "";
      }
      const groups = groupChoices();
      if (!groups.some(([id]) => id === selectedGroup)) selectedGroup = groups[0]?.[0] ?? "";
      choiceList(groupPicker, groups, selectedGroup);
      choiceList(panelPicker, [["", "Choose a panel…"], ...available.map(panel => [panel.id, panel.title])],
        selectedPanel ?? "");
      groupPicker.disabled = !groups.length;
      panelPicker.disabled = !available.length;
      addButton.disabled = !panelPicker.value || !selectedGroup;
      createButton.disabled = draft.length >= groupLimit;
      groupList.replaceChildren(...draft.map(renderGroup));
      if (!draft.length) groupList.append(element("p", "muted", "Create a group to add shortcuts."));
      if (focus) {
        const next = groupList.querySelector(`[data-focus="${CSS.escape(focus)}"]`);
        if (next?.disabled) next.closest(".navigation-edit-group")?.firstChild.focus();
        else next?.focus();
      }
    }

    events.addEventListener("change", render, { signal });
    render();
    if (!draft && !pending && !reload) void load();
  }

  return {
    modules: localPanel("Modules", "▦", (root, signal) =>
      moduleBrowser(root, signal, navigation, openPanel, addShortcut), panelStyle),
    navigation: localPanel("Navigation", "☷", editor, panelStyle),
  };
}
