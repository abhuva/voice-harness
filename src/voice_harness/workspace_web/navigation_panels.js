import { button, field, status } from "./operator_forms.js";
import { choiceList, element, localPanel } from "./view.js";
import { canAddShortcut, dockIcon, launcherIcon, shortcutLabel, updateDockIcon } from "./workspace_navigation.js";
import { imageInput } from "./workspace_images.js";

const groupLimit = 32;
const shortcutLimit = 128;
const dockLimit = 16;
const searchText = value => value.toLocaleLowerCase().replace(/[-_]/g, " ");

function report(message, text, error = false) {
  message.textContent = text;
  if (error) message.dataset.kind = "error";
  else delete message.dataset.kind;
}

function moduleBrowser(root, signal, navigation, renderActions) {
  const filters = element("div", "navigation-toolbar");
  const query = field(filters, "Search modules", "search");
  const category = field(filters, "Category", "select");
  root.append(filters);
  const message = status(root);
  const results = element("ul", "module-results");
  results.setAttribute("aria-label", "Modules");
  root.append(results);
  const retry = button(root, "Retry loading modules", load);
  let modules = [], catalog, generation = 0;
  query.addEventListener("input", render);
  category.addEventListener("change", render);

  function matchesFilters() {
    const terms = searchText(query.value).trim().split(/\s+/).filter(Boolean);
    return modules.filter(({ panel, text }) =>
      (!category.value || category.value === panel.category) && terms.every(term => text.includes(term)));
  }

  function render() {
    const matches = matchesFilters();
    report(message, matches.length === 1 ? "1 module" : `${matches.length} modules`);
    results.replaceChildren(...matches.map(({ panel }) => {
      const row = element("li");
      row.dataset.module = panel.id;
      const title = element("h3", "", panel.title);
      title.title = panel.summary;
      const tags = element("p", "muted", [panel.category, ...panel.tags].join(" · "));
      row.append(title, tags);
      renderActions(row, panel, catalog);
      return row;
    }));
  }

  async function load() {
    const ticket = ++generation;
    retry.hidden = query.disabled = category.disabled = true;
    report(message, "Loading modules…");
    try {
      const current = await navigation.catalog();
      if (signal.aborted || ticket !== generation) return;
      catalog = current;
      modules = [...catalog.values()].sort((left, right) => left.title.localeCompare(right.title))
        .map(panel => ({ panel,
          text: searchText([panel.title, panel.launcherTitle, panel.summary, panel.category, ...panel.tags].join(" ")),
        }));
      const categories = [...new Set(modules.map(({ panel }) => panel.category))].sort();
      choiceList(category, [["", "All categories"], ...categories.map(name => [name, name])], "");
      query.disabled = category.disabled = false;
      render();
    } catch (error) {
      if (signal.aborted || ticket !== generation) return;
      catalog = undefined;
      report(message, error.message || "Could not load modules.", true);
      retry.hidden = false;
    }
  }

  navigation.onCatalogChanged(load, signal);
  void load();
}

function dragAndDrop() {
  let drag, marker;

  function clearMarker() {
    if (marker) delete marker.dataset.drop;
    marker = undefined;
  }

  function clear() {
    drag = undefined;
    clearMarker();
  }

  function source(node, item, enabled) {
    node.draggable = true;
    node.addEventListener("dragstart", event => {
      if (!enabled()) return event.preventDefault();
      event.stopPropagation();
      clear();
      drag = item;
      event.dataTransfer.effectAllowed = item.kind === "module" ? "copy" : "move";
      event.dataTransfer.setData("text/plain", node.textContent);
    });
    node.addEventListener("dragend", clear);
  }

  function target(node, accepts, position, drop) {
    function dropPosition(event) {
      if (position(drag) === "inside") return "inside";
      const { top, height } = node.getBoundingClientRect();
      return event.clientY < top + height / 2 ? "before" : "after";
    }
    node.addEventListener("dragover", event => {
      if (!drag || !accepts(drag)) return;
      event.preventDefault();
      event.stopPropagation();
      event.dataTransfer.dropEffect = drag.kind === "module" ? "copy" : "move";
      if (marker !== node) clearMarker();
      marker = node;
      marker.dataset.drop = dropPosition(event);
    });
    node.addEventListener("dragleave", event => {
      if (marker === node && !node.contains(event.relatedTarget)) clearMarker();
    });
    node.addEventListener("drop", event => {
      if (!drag || !accepts(drag)) return;
      event.preventDefault();
      event.stopPropagation();
      const item = drag;
      const where = dropPosition(event);
      clear();
      drop(item, where);
    });
  }

  return { source, target, clear };
}

function actionPopover(root) {
  const popover = element("div", "navigation-popover");
  popover.setAttribute("popover", "auto");
  popover.setAttribute("role", "dialog");
  popover.id = `navigation-actions-${crypto.randomUUID()}`;
  root.append(popover);
  let anchor;

  popover.addEventListener("beforetoggle", event => {
    if (event.newState === "closed") {
      anchor?.setAttribute("aria-expanded", "false");
      anchor = undefined;
    }
  });

  function close() {
    if (popover.matches(":popover-open")) popover.hidePopover();
  }

  function show(trigger, label, content) {
    close();
    anchor = trigger;
    popover.setAttribute("aria-label", label);
    popover.replaceChildren();
    content(popover);
    trigger.focus({ preventScroll: true });
    popover.showPopover();
    trigger.setAttribute("aria-expanded", "true");
    const bounds = trigger.getBoundingClientRect();
    const { width, height } = popover.getBoundingClientRect();
    popover.style.left = `${Math.max(4, Math.min(bounds.left, innerWidth - width - 4))}px`;
    popover.style.top = `${Math.max(4, bounds.bottom + height + 4 <= innerHeight ? bounds.bottom + 4 :
      Math.min(bounds.top - height - 4, innerHeight - height - 4))}px`;
    popover.querySelector("input, select, button:not(:disabled)")?.focus({ preventScroll: true });
  }

  function bind(trigger, label, content) {
    trigger.setAttribute("aria-haspopup", "dialog");
    trigger.setAttribute("aria-controls", popover.id);
    trigger.setAttribute("aria-expanded", "false");
    trigger.addEventListener("click", () => show(trigger, label, content));
    trigger.addEventListener("contextmenu", event => {
      if (trigger.disabled) return;
      event.preventDefault();
      show(trigger, label, content);
    });
  }

  return { show, close, bind };
}

function bindDivider(panes, divider, preferences, message, signal) {
  let preferred = preferences.state.navigationSplit ?? 30;
  let drag;

  function range() {
    const width = panes.clientWidth;
    if (!width) return [10, 90];
    return [Math.max(10, Math.ceil(100 * Math.min(120, .4 * width) / width)),
      Math.min(90, Math.floor(100 * (width - Math.min(150, .45 * width) - 10) / width))];
  }

  function clamp(value) {
    const [min, max] = range();
    return Math.max(min, Math.min(max, value));
  }

  function draw() {
    const [min, max] = range();
    const value = clamp(preferred);
    panes.style.setProperty("--navigation-split", `${preferred}%`);
    divider.setAttribute("aria-valuemin", String(min));
    divider.setAttribute("aria-valuemax", String(max));
    divider.setAttribute("aria-valuenow", String(value));
    divider.setAttribute("aria-valuetext", `${value}% for Sidebar and Dock`);
  }

  async function save(previous) {
    if (previous === preferred) return;
    if (!await preferences.change({ navigationSplit: preferred }) && !signal.aborted)
      report(message, preferences.error || "Could not save the Navigation divider.", true);
    else report(message, "");
  }

  divider.addEventListener("pointerdown", event => {
    if (event.button !== 0 || drag) return;
    event.preventDefault();
    event.stopPropagation();
    divider.focus({ preventScroll: true });
    divider.setPointerCapture(event.pointerId);
    drag = { id: event.pointerId, start: event.clientX, width: panes.getBoundingClientRect().width,
      visible: clamp(preferred), previous: preferred };
    divider.dataset.dragging = "";
  });
  divider.addEventListener("pointermove", event => {
    if (drag?.id !== event.pointerId || !drag.width || event.clientX === drag.start && preferred === drag.previous) return;
    preferred = clamp(Math.round(drag.visible + 100 * (event.clientX - drag.start) / drag.width));
    draw();
  });
  divider.addEventListener("pointercancel", event => {
    if (drag?.id !== event.pointerId) return;
    preferred = drag.previous;
    draw();
  });
  divider.addEventListener("lostpointercapture", event => {
    if (drag?.id !== event.pointerId) return;
    const { previous } = drag;
    drag = undefined;
    delete divider.dataset.dragging;
    void save(previous);
  });
  divider.addEventListener("keydown", event => {
    const [min, max] = range();
    const current = clamp(preferred);
    const next = { ArrowLeft: current - 3, ArrowRight: current + 3, Home: min, End: max }[event.key];
    if (next === undefined || drag) return;
    event.preventDefault();
    event.stopPropagation();
    if (clamp(next) === current) return;
    const previous = preferred;
    preferred = clamp(next);
    draw();
    void save(previous);
  });
  const observer = new ResizeObserver(draw);
  observer.observe(panes);
  signal.addEventListener("abort", () => observer.disconnect(), { once: true });
  draw();
}

export function navigationPanel(navigation, openPanel, icon, images, preferences) {
  const events = new EventTarget();
  const collapsed = new Set();
  let base, draft, draftDock, catalog, pending;
  let notice = "", error = "", reload = false;
  const changed = () => events.dispatchEvent(new Event("change"));
  const dirty = () => draft && (JSON.stringify(draft) !== JSON.stringify(base.groups) ||
    JSON.stringify(draftDock) !== JSON.stringify(base.dock ?? []));

  function setDraft(saved) {
    base = saved;
    draft = structuredClone(saved.groups);
    draftDock = structuredClone(saved.dock ?? []);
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
      setDraft(await navigation.save({ revision: base.revision, groups: draft, dock: draftDock }));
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

  function editor(root, signal) {
    root.classList.add("navigation-editor");
    const toolbar = element("div", "navigation-toolbar");
    root.append(toolbar);
    const apply = button(toolbar, "Save navigation", save, true);
    const discard = button(toolbar, "Discard changes", () => {
      setDraft(base);
      edited();
    });
    const retry = button(toolbar, "Reload saved navigation", load);
    const message = status(root);
    const splitStatus = status(root);
    const panes = element("fieldset", "navigation-panes");
    panes.setAttribute("aria-label", "Edit navigation");
    const preview = element("section", "navigation-preview");
    preview.id = "navigation-preview";
    const divider = element("div", "navigation-divider");
    divider.tabIndex = 0;
    divider.setAttribute("role", "separator");
    divider.setAttribute("aria-orientation", "vertical");
    divider.setAttribute("aria-label", "Resize Sidebar and Dock");
    divider.setAttribute("aria-controls", preview.id);
    const heading = element("div", "navigation-preview-heading");
    heading.append(element("h3", "", "Sidebar"));
    preview.append(heading);
    const create = button(heading, "New group", () => nameForm(create, "New group", "Group name", "", "Create group",
      name => {
        const duplicate = duplicateGroupName(name);
        if (duplicate) return duplicate;
        const id = `group-${crypto.randomUUID()}`;
        draft.push({ id, name, shortcuts: [] });
        edited(`Created ${name}.`, groupFocus(id));
      }));
    const groupList = element("div", "navigation-edit-groups");
    const dock = element("section", "navigation-dock");
    const dockList = element("ul", "action-list navigation-shortcuts");
    dockList.setAttribute("aria-label", "Dock pins");
    dock.append(element("h3", "", "Dock"), dockList);
    const pickerInput = imageInput();
    preview.append(groupList, dock, pickerInput);
    const picker = element("section", "navigation-catalog");
    picker.append(element("h3", "", "Modules"));
    panes.append(preview, divider, picker);
    root.append(panes);
    bindDivider(panes, divider, preferences, splitStatus, signal);
    const actions = actionPopover(root);
    const dnd = dragAndDrop();
    const groupFocus = id => `group:${id}`;
    const entryFocus = id => `shortcut:${id}`;
    const pinFocus = id => `dock:${id}`;
    const count = () => draft?.reduce((total, group) => total + group.shortcuts.length, 0) ?? 0;
    const canAdd = () => !pending && Boolean(draft?.length) && count() < shortcutLimit;
    const nameOf = entry => shortcutLabel(entry, catalog.get(entry.panel));
    const canPin = id => !pending && draftDock && draftDock.length < dockLimit && !draftDock.some(pin => pin.panel === id);
    let choosingIcon;

    pickerInput.addEventListener("change", async () => {
      const [file] = pickerInput.files;
      pickerInput.value = "";
      const pin = choosingIcon;
      choosingIcon = undefined;
      if (!file || pending || !draftDock.includes(pin)) return;
      pending = "Importing Dock icon…";
      changed();
      try {
        pin.icon = await images.import(file, "icon");
        notice = `Icon updated for ${nameOf(pin)}.`;
        error = "";
      } catch (failure) {
        error = failure.message || "Could not import the Dock icon.";
      } finally {
        pending = "";
        changed();
        focusEntry(pinFocus(pin.panel));
      }
    });

    moduleBrowser(picker, signal, navigation, (row, panel, modules) => {
      if (panel.fixed) {
        row.append(element("p", "muted", "Opens from the top bar"));
        return;
      }
      const controls = element("div", "navigation-toolbar");
      const destination = modules.get(panel.openFrom);
      const launch = button(controls, destination ? `Open ${destination.title}` : panel.launcherTitle ?? "Open",
        () => openPanel(panel.openFrom ?? panel.id));
      if (!panel.openFrom && !panel.launcherTitle) launch.setAttribute("aria-label", `Open ${panel.title}`);
      if (canAddShortcut(panel)) {
        const add = button(controls, "Add to group…");
        add.classList.add("add-shortcut");
        add.setAttribute("aria-label", `Add ${panel.title} to group`);
        add.disabled = !canAdd();
        actions.bind(add, `Add ${panel.title} to group`, menu =>
          groupForm(menu, "Add shortcut", draft, group => place({ kind: "module", panel: panel.id }, group)));
        dnd.source(row, { kind: "module", panel: panel.id }, canAdd);
        const pin = button(controls, "Pin to Dock", () => {
          if (!canPin(panel.id)) return;
          draftDock.push({ panel: panel.id });
          edited(`${nameOf(draftDock.at(-1))} pinned to the Dock draft.`, pinFocus(panel.id));
        });
        pin.classList.add("pin-to-dock");
        pin.dataset.panel = panel.id;
        pin.setAttribute("aria-label", `Pin ${panel.title} to Dock`);
        updatePinButton(pin);
      }
      row.append(controls);
    });

    function updatePinButton(button) {
      button.disabled = !canPin(button.dataset.panel);
      button.textContent = draftDock?.some(pin => pin.panel === button.dataset.panel) ? "Pinned" : "Pin to Dock";
    }

    function focusEntry(focus) {
      if (focus) preview.querySelector(`[data-focus="${CSS.escape(focus)}"]`)?.focus();
    }

    function edited(text = "", focus) {
      notice = text;
      if (!reload) error = "";
      changed();
      focusEntry(focus);
    }

    function duplicateGroupName(name, ownId) {
      if (draft.some(group => group.id !== ownId && group.name.toLocaleLowerCase() === name.toLocaleLowerCase()))
        return "Use a different name for each sidebar group.";
    }

    function nameForm(trigger, heading, label, value, submitLabel, submit, useDefault) {
      actions.show(trigger, heading, menu => {
        const form = element("form");
        const input = field(form, label, "text", { value, maxLength: useDefault ? 80 : 40, required: true });
        const controls = element("div", "navigation-toolbar");
        button(controls, submitLabel, undefined, true).type = "submit";
        if (useDefault) button(controls, "Use module name", useDefault);
        button(controls, "Cancel", actions.close);
        form.append(controls);
        const feedback = status(form);
        form.addEventListener("submit", event => {
          event.preventDefault();
          const name = input.value.trim();
          const error = name ? submit(name) : `Enter a ${label.toLocaleLowerCase()}.`;
          if (error) report(feedback, error, true);
        });
        menu.append(form);
      });
    }

    function groupForm(menu, label, groups, submit) {
      const form = element("form");
      const choose = field(form, "Destination group", "select");
      choiceList(choose, groups.map(group => [group.id, group.name]), groups[0]?.id ?? "");
      const controls = element("div", "navigation-toolbar");
      button(controls, label, undefined, true).type = "submit";
      button(controls, "Cancel", actions.close);
      form.append(controls);
      form.addEventListener("submit", event => {
        event.preventDefault();
        const target = groups.find(group => group.id === choose.value);
        if (target) submit(target);
      });
      menu.append(form);
    }

    function reorder(list, from, to, focus) {
      if (from === to) return;
      list.splice(to, 0, list.splice(from, 1)[0]);
      edited("Order updated.", focus);
    }

    function place(source, target, anchor, after = false) {
      if (source.entry && source.entry === anchor) return;
      const entry = source.entry ?? { id: `shortcut-${crypto.randomUUID()}`, panel: source.panel };
      if (source.entry) source.group.shortcuts.splice(source.group.shortcuts.indexOf(entry), 1);
      const index = anchor ? target.shortcuts.indexOf(anchor) + Number(after) : target.shortcuts.length;
      target.shortcuts.splice(index, 0, entry);
      collapsed.delete(target.id);
      const verb = source.entry ? "moved" : "added";
      edited(`${nameOf(entry)} ${verb} to ${target.name}.`, entryFocus(entry.id));
    }

    const acceptsEntry = source => !pending &&
      (source.kind === "shortcut" || (source.kind === "module" && canAdd()));

    function orderButtons(menu, items, index, focus) {
      button(menu, "Move up", () => reorder(items, index, index - 1, focus)).disabled = index === 0;
      button(menu, "Move down", () => reorder(items, index, index + 1, focus)).disabled = index === items.length - 1;
    }

    function renderPin(pin, index) {
      const name = nameOf(pin);
      const focus = pinFocus(pin.panel);
      const row = element("li");
      const trigger = button(row, name);
      trigger.classList.add("launcher", "navigation-item");
      trigger.dataset.focus = focus;
      trigger.title = `Actions for ${name}`;
      const image = dockIcon();
      updateDockIcon(image, pin, icon(pin.panel), images);
      trigger.prepend(image);
      if (!canAddShortcut(catalog.get(pin.panel))) trigger.append(element("span", "muted", " (unavailable)"));
      dnd.source(trigger, { kind: "dock", pin }, () => !pending);
      dnd.target(row, source => !pending && source.kind === "dock", () => "between", (source, position) => {
        if (source.pin === pin) return;
        const from = draftDock.indexOf(source.pin);
        const to = index + Number(position === "after") - Number(from < index);
        reorder(draftDock, from, to, pinFocus(source.pin.panel));
      });
      actions.bind(trigger, `Actions for ${name}`, menu => {
        button(menu, "Change icon…", () => {
          choosingIcon = pin;
          actions.close();
          pickerInput.click();
        });
        if (pin.icon) button(menu, "Use module icon", () => {
          delete pin.icon;
          edited(`Default icon restored for ${name}.`, focus);
        });
        orderButtons(menu, draftDock, index, focus);
        button(menu, "Remove from Dock", () => {
          draftDock.splice(index, 1);
          const next = draftDock[index] ?? draftDock[index - 1];
          edited(`${name} removed from the Dock draft.`, next && pinFocus(next.panel));
          if (!next) picker.querySelector(`.pin-to-dock[data-panel="${CSS.escape(pin.panel)}"]`)?.focus();
        });
      });
      return row;
    }

    function renderShortcut(group, entry, index) {
      const panel = catalog.get(entry.panel);
      const name = nameOf(entry);
      const focus = entryFocus(entry.id);
      const row = element("li", "navigation-shortcut");
      row.dataset.shortcut = entry.id;
      const trigger = button(row, name);
      trigger.classList.add("launcher", "navigation-item");
      trigger.prepend(launcherIcon(icon(entry.panel)));
      trigger.dataset.focus = focus;
      if (!canAddShortcut(panel)) trigger.append(element("span", "muted", " (unavailable)"));
      trigger.title = `Actions for ${name}`;
      const source = { kind: "shortcut", group, entry };
      dnd.source(trigger, source, () => !pending);
      dnd.target(row, acceptsEntry, () => "between", (item, position) => place(item, group, entry, position === "after"));

      function rename(label) {
        if (label === undefined) delete entry.label;
        else entry.label = label;
        edited(`Shortcut named ${nameOf(entry)}.`, focus);
      }

      actions.bind(trigger, `Actions for ${name}`, menu => {
        button(menu, "Rename…", () => nameForm(trigger, "Rename shortcut", "Shortcut label", name, "Rename",
          rename, () => rename()));
        button(menu, "Move to group…", () => actions.show(trigger, `Move ${name}`, form =>
          groupForm(form, "Move shortcut", draft.filter(target => target !== group), target => place(source, target))))
          .disabled = draft.length < 2;
        orderButtons(menu, group.shortcuts, index, focus);
        button(menu, "Remove shortcut", () => {
          group.shortcuts.splice(index, 1);
          const next = group.shortcuts[index] ?? group.shortcuts[index - 1];
          edited(`${name} removed from the sidebar draft.`, next ? entryFocus(next.id) : groupFocus(group.id));
        });
      });
      return row;
    }

    function renderGroup(group, index) {
      const section = element("section", "navigation-edit-group");
      section.dataset.group = group.id;
      const header = element("div", "navigation-group-heading");
      const list = element("ul", "action-list navigation-shortcuts");
      list.id = `navigation-entries-${group.id}`;
      list.setAttribute("aria-label", `${group.name} shortcuts`);
      const toggle = button(header, "", () => {
        if (collapsed.has(group.id)) collapsed.delete(group.id);
        else collapsed.add(group.id);
        showEntries();
      });
      toggle.classList.add("navigation-disclosure");
      toggle.setAttribute("aria-controls", list.id);

      function showEntries() {
        const open = !collapsed.has(group.id);
        toggle.textContent = open ? "▾" : "▸";
        toggle.setAttribute("aria-expanded", String(open));
        toggle.setAttribute("aria-label", `${open ? "Collapse" : "Expand"} ${group.name}`);
        list.hidden = !open;
      }

      showEntries();
      const trigger = button(header, group.name);
      const focus = groupFocus(group.id);
      trigger.classList.add("navigation-item");
      trigger.dataset.focus = focus;
      trigger.title = `Actions for ${group.name}`;
      actions.bind(trigger, `Actions for ${group.name}`, menu => {
        button(menu, "Rename…", () => nameForm(trigger, "Rename group", "Group name", group.name, "Rename", name => {
          const duplicate = duplicateGroupName(name, group.id);
          if (duplicate) return duplicate;
          group.name = name;
          edited(`Renamed group to ${name}.`, focus);
        }));
        orderButtons(menu, draft, index, focus);
        button(menu, "Delete group", () => {
          const removed = group.shortcuts.length;
          draft.splice(index, 1);
          collapsed.delete(group.id);
          const next = draft[index] ?? draft[index - 1];
          edited(`Deleted ${group.name} and its ${removed} ${removed === 1 ? "shortcut" : "shortcuts"}.`,
            next && groupFocus(next.id));
          if (!next) create.focus();
        });
      });
      dnd.source(trigger, { kind: "group", group }, () => !pending);
      dnd.target(header, source => !pending && (source.kind === "group" || acceptsEntry(source)),
        source => source.kind === "group" ? "between" : "inside", (source, position) => {
          if (source.kind !== "group") return place(source, group);
          if (source.group === group) return;
          const from = draft.indexOf(source.group);
          const to = index + Number(position === "after") - Number(from < index);
          reorder(draft, from, to, groupFocus(source.group.id));
        });
      dnd.target(list, acceptsEntry, () => "inside", source => place(source, group));
      list.append(...group.shortcuts.map((entry, position) => renderShortcut(group, entry, position)));
      if (!group.shortcuts.length) list.append(element("li", "muted", "No shortcuts"));
      section.append(header, list);
      return section;
    }

    function render() {
      actions.close();
      dnd.clear();
      panes.disabled = Boolean(pending);
      divider.hidden = preview.hidden = !draft;
      apply.disabled = !dirty() || Boolean(pending) || reload;
      discard.disabled = !dirty() || Boolean(pending) || reload;
      retry.hidden = !reload;
      retry.disabled = Boolean(pending);
      report(message, pending || error || [notice, dirty() && "Unsaved changes.",
        draft?.length >= groupLimit && `Group limit reached (${groupLimit}).`,
        count() >= shortcutLimit && `Shortcut limit reached (${shortcutLimit}).`,
        draftDock?.length >= dockLimit && `Dock limit reached (${dockLimit}).`].filter(Boolean).join(" "),
      Boolean(error && !pending));
      if (!draft || pending) return;
      const focus = document.activeElement?.dataset.focus;
      create.disabled = draft.length >= groupLimit;
      for (const add of picker.querySelectorAll(".add-shortcut")) add.disabled = !canAdd();
      for (const pin of picker.querySelectorAll(".pin-to-dock")) updatePinButton(pin);
      groupList.replaceChildren(...draft.map(renderGroup));
      if (!draft.length) groupList.append(element("p", "muted", "Create a group to add shortcuts."));
      dockList.replaceChildren(...draftDock.map(renderPin));
      if (!draftDock.length) dockList.append(element("li", "muted", "No pinned modules"));
      focusEntry(focus);
    }

    events.addEventListener("change", render, { signal });
    navigation.onCatalogChanged(async () => {
      try {
        const current = await navigation.catalog();
        if (signal.aborted) return;
        catalog = current;
        render();
      } catch {
        // The catalog browser shows the retry control.
      }
    }, signal);
    render();
    if (!draft && !pending && !reload) void load();
  }

  return localPanel("Navigation", "☷", editor, {
    className: "navigation-panel", minSize: { width: 340, height: 240 },
  });
}
