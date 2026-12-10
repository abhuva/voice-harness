import { actionPopover, button, field, positionPopover, status } from "./operator_forms.js";
import { element, setText } from "./view.js";
import { editBaseCell } from "./bases_cell.js";
import { baseRenderer, display } from "./bases_render.js";
import { configureBase, tabularText } from "./bases_controls.js";
import { renderBaseMap } from "./bases_map.js";
import { baseGrid } from "./bases_grid.js";

const endpoint = "/api/bases";
const columnLimit = 32;

function choices(select, items, selected) {
  if (select.options.length !== items.length || items.some(([value, name], index) =>
    select.options[index].value !== String(value) || select.options[index].text !== name)) {
    select.replaceChildren(...items.map(([value, name]) => {
      const option = element("option", "", name);
      option.value = value;
      return option;
    }));
  }
  select.value = String(selected);
  select.disabled = !items.length;
}

export function basesPanel(request, openNote, embed = null) {
  return {
    title: "Bases", icon: "▦", minSize: { width: 390, height: 300 },
    mount(root, origin) {
      const lifetime = new AbortController();
      const { signal } = lifetime;
      const send = data => request(endpoint, data, false, signal);
      const panel = element("section", "view-body bases");
      const toolbar = element("div", "bases-controls");
      const folderPicker = field(toolbar, "Folder", "select");
      const basePicker = field(toolbar, "Base", "select");
      const viewPicker = field(toolbar, "View", "select");
      button(toolbar, "Add folder", () => window.open("/native/picker/bases-folder", "_blank"));
      const remove = button(toolbar, "Remove folder", () => changeRoot({ action: "remove-root", root: folder }));
      const refresh = button(toolbar, "Refresh view", () => load(true));
      const newBase = button(toolbar, "New base", () => createBase());
      const settings = button(toolbar, "View settings", () => editSettings());
      const newNote = button(toolbar, "New note", () => createNote());
      const search = field(toolbar, "Search results", "search", { maxLength: 1024 });
      const activeNote = field(toolbar, "Use active note as context", "checkbox");
      const exportButton = button(toolbar, "Results", () => {});
      const exportMenu = actionPopover(panel, "bases-results-menu");
      exportMenu.bind(exportButton, "Base results", menu => {
        button(menu, "Limit results", () => editSettings());
        button(menu, "Copy results", () => exportResults(false));
        button(menu, "Export CSV", () => exportResults(true));
      });
      const properties = button(toolbar, "Properties", () => {});
      const propertiesMenu = actionPopover(panel, "bases-property-menu");
      properties.hidden = true;
      const saved = status(panel);
      saved.className = "bases-save-status";
      const feedback = status(panel, "Loading saved index…");
      feedback.setAttribute("aria-label", "Bases index status");
      const error = element("p", "muted");
      error.setAttribute("role", "alert");
      error.hidden = true;
      const issues = element("details", "bases-issues");
      const issueCount = element("summary");
      const issueList = element("ul");
      issues.append(issueCount, issueList);
      issues.hidden = true;
      const viewport = element("div", "bases-viewport");
      const table = element("table");
      table.setAttribute("aria-label", "Base results");
      const tiles = element("div", "bases-tiles");
      viewport.append(table, tiles);
      const pages = element("nav", "bases-controls");
      pages.setAttribute("aria-label", "Base results pages");
      const prev = button(pages, "Previous", () => move(-1));
      const count = status(pages);
      const next = button(pages, "Next", () => move(1));
      pages.hidden = true;
      panel.prepend(toolbar);
      if (embed) {
        panel.classList.add("bases-embedded");
        for (const control of [folderPicker, basePicker, search, activeNote]) control.closest("label").hidden = true;
        for (const control of [newBase, remove, exportButton, newNote, settings, properties]) control.hidden = true;
        toolbar.querySelector("button").hidden = true;
      }
      panel.append(error, saved, issues, viewport, pages);
      root.append(panel);

      let folder = "", base = "", view = 0, page = 0, sort = null, seed = crypto.randomUUID();
      let stamp, sequence = 0, timer, mutating = false;
      let tableData, catalog = [], layoutFocus, editing = false, sizing = false, dragging = false;
      let newestBase, searchTimer, boardDrag;
      let contextDocument = "";
      let settingsPending = false, selectionRevision = 0, refreshPending = false;
      const collapsed = new Set();
      const savedCells = new Map();
      let stopCovers = () => {};
      const { note: noteButton, value: renderValue, reset: resetRendering } = baseRenderer(panel, {
        open: (path, fragment) => openNote(folder, path, origin, signal, fragment),
        request: (data, requestSignal) => request(endpoint, { root: folder, ...data }, false,
          requestSignal ? AbortSignal.any([signal, requestSignal]) : signal),
        report, signal,
      });
      const grid = baseGrid(table, {
        signal, report, ready: () => !editing && !mutating && !dragging && !sizing,
        async change(edits) {
          const result = await mutate({ action: "change-cells", edits });
          if (!result) throw new Error("Wait for the current edit to finish.");
          for (const change of result.applied) {
            const key = JSON.stringify([change.path, change.property]);
            rememberCell(key, change.previous, change.value);
          }
          setText(saved, `${result.applied.length} cells saved`);
          results(tableData);
          return result;
        },
        async edit(cell, details, apply) {
          const current = await send({ action: "note-property", root: folder, path: details.path, property: details.property })
            .catch(error => { report(error.message); return null; });
          if (!current || !cell.isConnected) return;
          if (current.kind === "checkbox") {
            await apply([{ path: details.path, property: details.property, revision: current.revision, value: !current.value }]);
          } else beginEdit(cell, { label: details.label, noteProperty: details.property }, details.path,
            JSON.stringify([details.path, details.property]), details.value);
        },
      });
      const propertySearch = element("input");
      propertySearch.type = "search";
      propertySearch.placeholder = "Find a property";
      propertySearch.setAttribute("aria-label", "Find a property");
      const propertyList = element("div", "bases-property-list");
      propertiesMenu.bind(properties, "Visible properties", menu => {
        catalog = [];
        propertySearch.value = "";
        menu.append(propertySearch, propertyList);
        renderProperties();
        void loadProperties(menu);
      });
      propertySearch.addEventListener("input", renderProperties, { signal });

      function setBusy(busy) {
        folderPicker.disabled = busy || !folderPicker.options.length;
        basePicker.disabled = busy || !basePicker.options.length;
        viewPicker.disabled = busy || !viewPicker.options.length;
        remove.disabled = busy || !folder;
        refresh.disabled = busy;
        newBase.disabled = busy || !folder;
        settings.disabled = busy || !base;
        newNote.disabled = busy || !tableData?.baseRevision;
        exportButton.disabled = busy || !tableData;
        search.disabled = busy || !base;
        properties.disabled = busy || !tableData?.baseRevision;
      }

      const queryOptions = () => ({ root: folder, base, view, page, sort, seed, search: search.value,
        contextDocument: activeNote.checked ? contextDocument : "" });

      async function mutate(command) {
        if (mutating || editing) return;
        mutating = true;
        ++sequence;
        setBusy(true);
        report();
        const progress = { "create-base": "Creating Base…", "create-note": "Creating note…",
          "move-card": "Moving card…", "change-cells": "Saving cells…", "change-configuration": "Saving Base settings…" };
        setText(saved, progress[command.action] ?? "Saving…");
        try {
          const result = await send({ ...queryOptions(), revision: tableData?.baseRevision, ...command });
          if (!signal.aborted) setText(saved, "Saved");
          return result;
        } catch (error) {
          if (!signal.aborted) setText(saved, "Save failed");
          throw error;
        } finally {
          mutating = false;
          if (!signal.aborted) {
            setBusy(false);
            restartPolling();
          }
        }
      }

      async function createBase() {
        const name = window.prompt("Base filename or path within the approved folder", "Untitled.base")?.trim();
        if (!name) return;
        try {
          const created = await mutate({ action: "create-base", path: /\.base$/i.test(name) ? name : name + ".base" });
          if (!created) return;
          newestBase = created.path;
          select({ nextBase: created.path });
          await load(true);
        } catch (failure) { report(failure.message); }
      }

      async function editSettings(focusFormula) {
        if (settingsPending || panel.querySelector("dialog[open]")) return;
        settingsPending = true;
        const selection = selectionRevision;
        const current = () => selection === selectionRevision && !signal.aborted;
        try {
          const scope = queryOptions();
          await configureBase(panel, async () => {
            const config = await send({ ...scope, action: "configuration" });
            let catalog = [];
            try { catalog = (await send({ ...scope, action: "properties" })).properties; }
            catch { /* The configuration can repair a view whose expressions fail validation. */ }
            return current() ? { ...config, catalog } : null;
          }, async command => {
            if (!current()) throw new Error("Open View settings for the selected Base.");
            const result = await mutate({ ...scope, action: "change-configuration", ...command });
            if (!result) throw new Error("Wait for the current edit to finish.");
            if (current()) {
              select({ nextView: result.view });
              await load(true);
            }
          }, view, tableData?.availableGroups ?? [], focusFormula);
        } catch (failure) {
          if (current()) report(failure.message);
        } finally {
          settingsPending = false;
        }
      }

      async function createNote(group) {
        const name = window.prompt("Name of the new note", "Untitled")?.trim();
        if (!name) return;
        const selectedRoot = folder;
        try {
          const data = await mutate({ action: "create-note", root: selectedRoot, name, ...(group ? { group: group.value } : {}) });
          if (data) {
            setText(saved, "Note created. The index will pick it up.");
            void openNote(selectedRoot, data.path, origin, signal).catch(error => report(error.message));
          }
        } catch (failure) { report(failure.message); }
      }

      async function exportResults(download) {
        const options = queryOptions();
        try {
          const data = await send({ action: "results", ...options });
          const text = tabularText(data, download ? "," : "\t");
          if (download) {
            const href = URL.createObjectURL(new Blob([text], { type: "text/csv;charset=utf-8" }));
            const link = element("a");
            link.href = href;
            link.download = options.base.split("/").at(-1).replace(/\.base$/i, ".csv");
            link.click();
            setTimeout(() => URL.revokeObjectURL(href), 10000);
          } else {
            await navigator.clipboard.writeText(text);
            setText(saved, "Results copied");
          }
          exportMenu.close();
        } catch (failure) { report(failure.message); }
      }

      function columnOrder() {
        return tableData?.columns.map(column => column.property) ?? [];
      }

      function renderProperties() {
        const focused = propertyList.contains(document.activeElement) ? document.activeElement.value : undefined;
        const order = columnOrder();
        const term = propertySearch.value.trim().toLocaleLowerCase();
        propertyList.replaceChildren();
        if (!catalog.length) {
          propertyList.append(element("p", "muted", "Loading properties…"));
          return;
        }
        for (const column of catalog) {
          if (term && ![column.label, column.property].some(text => text.toLocaleLowerCase().includes(term))) continue;
          const label = element("label", "bases-property-choice");
          const input = element("input");
          input.type = "checkbox";
          input.value = column.property;
          input.checked = order.includes(column.property);
          input.disabled = mutating || (!input.checked && order.length >= columnLimit);
          input.addEventListener("change", () => {
            const order = columnOrder();
            const next = input.checked ? [...order, column.property] : order.filter(prop => prop !== column.property);
            void changeLayout({ order: next });
          });
          label.append(input, element("span", "", column.label), element("small", "muted", column.property));
          propertyList.append(label);
          if (input.checked && tableData.layout.type !== "table") {
            const actions = element("span", "bases-property-order");
            const index = order.indexOf(column.property);
            for (const [direction, offset] of [["Move earlier", -1], ["Move later", 1]]) {
              const control = button(actions, direction, () => {
                const next = [...order];
                next.splice(index, 1);
                next.splice(index + offset, 0, column.property);
                void changeLayout({ order: next });
              });
              control.setAttribute("aria-label", `${direction}: ${column.label}`);
              control.disabled = mutating || index + offset < 0 || index + offset >= order.length;
            }
            propertyList.append(actions);
          }
        }
        if (!propertyList.children.length) propertyList.append(element("p", "muted", "No matching properties"));
        if (order.length >= columnLimit) propertyList.append(element("p", "muted", "Hide a property to show another."));
        if (focused) restorePropertyFocus(focused);
      }

      function restorePropertyFocus(prop) {
        const input = [...propertyList.querySelectorAll("input")].find(input => input.value === prop);
        (input?.disabled ? propertySearch : input)?.focus({ preventScroll: true });
      }

      async function loadProperties(menu) {
        const current = [folder, base, view];
        try {
          const data = await send({ action: "properties", root: folder, base, view });
          if (!menu.matches(":popover-open") || [folder, base, view].some((value, i) => value !== current[i])) return;
          catalog = data.properties;
          renderProperties();
          positionPopover(menu, properties);
        } catch (failure) {
          if (menu.matches(":popover-open")) setText(propertyList, failure.message);
        }
      }

      async function changeLayout(change) {
        if (mutating || editing || !tableData?.baseRevision) return;
        const focused = document.activeElement;
        if (propertyList.contains(focused)) layoutFocus = { choice: focused.value };
        else if (table.contains(focused) && focused.closest("th")?.dataset.property) {
          layoutFocus = { column: focused.closest("th").dataset.property,
            divider: focused.classList.contains("bases-column-divider") };
        }
        mutating = true;
        sequence += 1;
        setBusy(true);
        propertyList.querySelectorAll("input").forEach(input => { input.disabled = true; });
        setText(saved, "Saving column layout…");
        report();
        try {
          await send({ action: "change-layout", root: folder, base, view, revision: tableData.baseRevision, ...change });
          setText(saved, "Column layout saved");
        } catch (failure) {
          setText(saved, "");
          report(failure.code === "file-changed" ? "The Base changed on disk. Reloaded the current layout." : failure.message);
        } finally {
          mutating = false;
          if (!signal.aborted) {
            if (tableData) tableData.baseRevision = null;
            setBusy(false);
            void load(true, Boolean(error.textContent));
          }
        }
      }

      function report(message = "") {
        setText(error, message);
        error.hidden = !message;
      }

      function select({ nextFolder = folder, nextBase = base, nextView = 0 } = {}) {
        ++selectionRevision;
        if (folder !== nextFolder) {
          savedCells.clear();
          newestBase = undefined;
        }
        folder = nextFolder;
        base = nextBase;
        view = nextView;
        page = 0;
        sort = null;
        seed = crypto.randomUUID();
        stamp = undefined;
        tableData = undefined;
        layoutFocus = undefined;
        propertiesMenu.close();
        properties.hidden = true;
        setText(saved, "");
        stopCovers();
        collapsed.clear();
        grid.reset();
        resetRendering();
        table.replaceChildren();
        tiles.replaceChildren();
        pages.hidden = true;
      }

      function move(delta) {
        if (editing || mutating) return;
        page += delta;
        void load(true);
      }

      function groupedRows(data) {
        const summaries = new Map(data.summaries.map(item => [JSON.stringify(item.group), item.values]));
        if (!data.grouped) return [{ rows: data.rows, summary: summaries.get("null") ?? [] }];
        const order = data.groupOrder ?? (data.layout.type === "kanban"
          ? (data.availableGroups ?? []).map(key => ({ key, value: key })) : []);
        const groups = new Map(order.map(({ value, key }) => {
          const id = JSON.stringify(key);
          return [id, { key: id, value, label: display(key), rows: [], summary: summaries.get(id) ?? [] }];
        }));
        for (const row of data.rows) {
          const key = JSON.stringify(row.group);
          if (!groups.has(key)) groups.set(key, { key, value: row.group, label: display(row.group),
            rows: [], summary: summaries.get(key) ?? [] });
          groups.get(key).rows.push(row);
        }
        return [...groups.values()];
      }

      function groupHeading(parent, group) {
        const toggle = button(parent, group.label || "No value", () => {
          if (mutating || editing || boardDrag) return;
          if (collapsed.has(group.key)) collapsed.delete(group.key);
          else collapsed.add(group.key);
          results(tableData);
          [...viewport.querySelectorAll("[data-group]")].find(item => item.dataset.group === group.key)?.focus();
        });
        toggle.dataset.group = group.key;
        toggle.setAttribute("aria-expanded", String(!collapsed.has(group.key)));
        return toggle;
      }

      function summaryRow(items, width) {
        const row = element("tr", "bases-summary");
        const byColumn = new Map(items.map(item => [item.index, item]));
        for (let index = 0; index < width; index += 1) {
          const item = byColumn.get(index);
          const text = item ? `${item.label} ${display(item.value)}` : "";
          row.append(element("td", "", text));
        }
        return row;
      }

      function renderTable(data, groups) {
        table.dataset.rowHeight = ({ 1: "short", 2: "medium", 3: "tall", 4: "extra-tall" })[data.layout.rowHeight]
          ?? data.layout.rowHeight;
        const columnGroup = element("colgroup");
        const head = element("thead");
        const headers = element("tr");
        const body = element("tbody");
        const fileColumn = data.columns.findIndex(column => ["file.name", "file.path"].includes(column.property));
        const widths = data.columns.map(column => data.layout.columnSize?.[column.property]
          ?? (column.property === "file.name" ? 208 : 164));
        if (fileColumn < 0) widths.push(96);
        const cols = widths.map(() => element("col"));
        columnGroup.append(...cols);
        function applyWidths() {
          table.style.width = `${widths.reduce((sum, width) => sum + width, 0)}px`;
          widths.forEach((width, index) => { cols[index].style.width = `${width}px`; });
        }
        applyWidths();
        data.columns.forEach((column, index) => {
          const cell = element("th");
          cell.scope = "col";
          cell.dataset.property = column.property;
          const direction = sort?.property === column.property ? sort.direction : "";
          if (direction) cell.setAttribute("aria-sort", direction === "ASC" ? "ascending" : "descending");
          const heading = button(cell, column.label, () => {
            if (editing || mutating || dragging || sizing) return;
            sort = { property: column.property, direction: direction === "ASC" ? "DESC" : "ASC" };
            page = 0;
            void load(true);
          });
          if (data.baseRevision) setupHeader(cell, heading, column, index, widths, applyWidths);
          headers.append(cell);
        });
        if (fileColumn < 0) {
          const cell = element("th", "", "Open");
          cell.scope = "col";
          headers.append(cell);
        }
        head.append(headers);
        const width = data.columns.length + Number(fileColumn < 0);
        for (const group of groups) {
          if (data.grouped) {
            const heading = element("tr", "bases-group");
            const label = element("th");
            label.colSpan = width;
            groupHeading(label, group);
            heading.append(label);
            body.append(heading);
            if (group.summary.length) body.append(summaryRow(group.summary, width));
          }
          for (const row of collapsed.has(group.key) ? [] : group.rows) {
            const line = element("tr");
            line.dataset.basePath = row.path;
            line.dataset.baseGroup = group.key ?? "";
            const cells = fileColumn < 0 ? [...row.values, row.path] : row.values;
            cells.forEach((value, index) => {
              const cell = element("td");
              const column = data.columns[index];
              cell.dataset.column = String(index);
              let shown = value;
              if (index === fileColumn || !column) {
                noteButton(cell, row.path, column ? display(value) : "Open file");
              } else if (column?.noteProperty && !row.attachment) {
                const key = JSON.stringify([row.path, column.noteProperty]);
                const overlay = savedCells.get(key);
                if (overlay && !overlay.previous.has(JSON.stringify(value))) savedCells.delete(key);
                shown = savedCells.has(key) ? savedCells.get(key).value : value;
                renderValue(cell, shown);
                cell.classList.add("bases-editable");
                cell.title = "Double-click or press Enter to edit";
                const openCell = () => beginEdit(cell, column, row.path, key, value);
                cell.addEventListener("dblclick", event => {
                  if (!event.target.closest("button, a")) openCell();
                });
                cell.addEventListener("keydown", event => {
                  if (event.target === cell && event.key === "F2") {
                    event.preventDefault();
                    openCell();
                  }
                });
              } else {
                renderValue(cell, value);
                if (column?.property.startsWith("formula.") && data.baseRevision && !embed) {
                  cell.addEventListener("keydown", event => {
                    if (event.target === cell && event.key === "Enter") {
                      event.preventDefault();
                      void editSettings(column.property.slice("formula.".length));
                    }
                  });
                }
              }
              grid.cell(cell, { path: row.path, property: row.attachment ? null : column?.noteProperty,
                column: column?.property, value: shown, label: column?.label });
              line.append(cell);
            });
            body.append(line);
          }
        }
        const restoreGridFocus = table.contains(document.activeElement) && document.activeElement.tagName === "TD";
        table.replaceChildren(columnGroup, head, body);
        grid.rendered(restoreGridFocus);
        if (!mutating && layoutFocus?.column) {
          const target = [...headers.cells].find(cell => cell.dataset.property === layoutFocus.column);
          target?.querySelector(layoutFocus.divider ? ".bases-column-divider" : "button")?.focus({ preventScroll: true });
        }
        if (!data.grouped && groups[0]?.summary.length) {
          const foot = element("tfoot");
          foot.append(summaryRow(groups[0].summary, width));
          table.append(foot);
        }
      }

      function rememberCell(key, indexed, value) {
        const previousEdit = savedCells.get(key);
        const previous = new Set(previousEdit?.previous);
        previous.add(JSON.stringify(indexed));
        if (previousEdit) previous.add(JSON.stringify(previousEdit.value));
        previous.delete(JSON.stringify(value));
        savedCells.set(key, { value, previous });
      }

      function beginEdit(cell, column, path, key, indexed) {
        if (editing || mutating || dragging || sizing) return;
        sequence += 1;
        editing = true;
        setBusy(true);
        propertiesMenu.close();
        setText(saved, "");
        const scope = { root: folder, path, property: column.noteProperty };
        void editBaseCell(panel, cell, column.label, (command, requestSignal) =>
          request(endpoint, { ...scope, ...command }, false,
            requestSignal ? AbortSignal.any([signal, requestSignal]) : signal), result => {
          editing = false;
          setBusy(false);
          if (result) {
            rememberCell(key, indexed, result.value);
            grid.record([{ path, property: column.noteProperty, ...result }]);
            cell.replaceChildren();
            renderValue(cell, result.value);
            setText(saved, "Property saved");
          }
          void load();
        });
      }

      function setupHeader(cell, heading, column, index, widths, applyWidths) {
        const prop = column.property;
        cell.draggable = true;
        cell.title = "Drag to move, or use Alt+Left or Alt+Right";
        cell.addEventListener("dragstart", event => {
          if (editing || mutating || sizing || event.target !== cell) {
            event.preventDefault();
            return;
          }
          dragging = true;
          event.dataTransfer.setData("text/plain", prop);
          event.dataTransfer.effectAllowed = "move";
        });
        cell.addEventListener("dragend", () => {
          dragging = false;
          clearDrop();
          restartPolling();
        });
        cell.addEventListener("dragover", event => {
          if (!dragging) return;
          event.preventDefault();
          event.dataTransfer.dropEffect = "move";
          clearDrop();
          cell.dataset.drop = leading(event) ? "before" : "after";
        });
        cell.addEventListener("dragleave", event => {
          if (!cell.contains(event.relatedTarget)) delete cell.dataset.drop;
        });
        cell.addEventListener("drop", event => {
          if (!dragging) return;
          event.preventDefault();
          const from = event.dataTransfer.getData("text/plain");
          clearDrop();
          if (from === prop || !columnOrder().includes(from)) return;
          const current = columnOrder();
          const order = current.filter(key => key !== from);
          order.splice(order.indexOf(prop) + Number(!leading(event)), 0, from);
          if (order.some((key, index) => key !== current[index])) void changeLayout({ order });
        });

        function leading(event) {
          const bounds = cell.getBoundingClientRect();
          return event.clientX < bounds.left + bounds.width / 2;
        }
        function clearDrop() {
          table.querySelectorAll("th[data-drop]").forEach(header => { delete header.dataset.drop; });
        }
        heading.addEventListener("keydown", event => {
          if (!event.altKey || !["ArrowLeft", "ArrowRight"].includes(event.key)) return;
          event.preventDefault();
          const order = columnOrder();
          const to = index + (event.key === "ArrowLeft" ? -1 : 1);
          if (to < 0 || to >= order.length) return;
          order.splice(index, 1);
          order.splice(to, 0, prop);
          void changeLayout({ order });
        });

        const grip = element("span", "bases-column-divider");
        grip.tabIndex = 0;
        grip.setAttribute("role", "separator");
        grip.setAttribute("aria-orientation", "vertical");
        grip.setAttribute("aria-label", `Resize ${column.label}`);
        grip.setAttribute("aria-valuemin", "48");
        grip.setAttribute("aria-valuemax", "2000");
        grip.setAttribute("aria-valuenow", widths[index]);
        grip.title = "Drag to resize, or use Left and Right";
        cell.append(grip);
        let drag;
        function preview(width) {
          widths[index] = Math.max(48, Math.min(2000, Math.round(width)));
          grip.setAttribute("aria-valuenow", widths[index]);
          applyWidths();
        }
        grip.addEventListener("pointerdown", event => {
          if (event.button !== 0 || !event.isPrimary || editing || mutating) return;
          event.preventDefault();
          grip.focus({ preventScroll: true });
          sizing = true;
          drag = { start: event.clientX, width: widths[index], scale: cell.getBoundingClientRect().width / cell.offsetWidth };
          grip.setPointerCapture(event.pointerId);
        });
        grip.addEventListener("pointermove", event => {
          if (drag && grip.hasPointerCapture(event.pointerId))
            preview(drag.width + (event.clientX - drag.start) / drag.scale);
        });
        grip.addEventListener("pointerup", () => {
          if (!drag) return;
          const changed = widths[index] !== drag.width;
          drag = undefined;
          sizing = false;
          if (changed) void changeLayout({ property: prop, width: widths[index] });
          else restartPolling();
        });
        grip.addEventListener("lostpointercapture", () => {
          if (!drag) return;
          preview(drag.width);
          drag = undefined;
          sizing = false;
          restartPolling();
        });
        grip.addEventListener("keydown", event => {
          if (editing || mutating || !["ArrowLeft", "ArrowRight"].includes(event.key)) return;
          event.preventDefault();
          preview(widths[index] + (event.key === "ArrowLeft" ? -12 : 12));
          void changeLayout({ property: prop, width: widths[index] });
        });
      }

      function renderTiles(data, groups) {
        const selectedRoot = folder;
        const controller = new AbortController();
        const pending = [];
        let active = 0;
        function nextCover() {
          if (controller.signal.aborted || active >= 2 || !pending.length) return;
          const img = pending.shift();
          active += 1;
          void request(endpoint, { action: "cover", root: selectedRoot, path: img.dataset.path }, false, controller.signal)
            .then(({ image }) => {
              if (!controller.signal.aborted) img.src = image;
            })
            .catch(() => img.remove())
            .finally(() => {
              active -= 1;
              nextCover();
            });
        }
        const observer = new IntersectionObserver(items => {
          for (const item of items) {
            if (!item.isIntersecting) continue;
            observer.unobserve(item.target);
            pending.push(item.target);
            nextCover();
          }
        }, { root: viewport, rootMargin: "100px" });
        stopCovers = () => {
          observer.disconnect();
          controller.abort();
        };
        tiles.className = `bases-tiles bases-${data.layout.type}`;
        tiles.style.setProperty("--base-card-size", `${data.layout.cardSize}px`);
        tiles.style.setProperty("--base-aspect", data.layout.imageAspectRatio);
        tiles.style.setProperty("--base-fit", data.layout.imageFit);
        tiles.style.setProperty("--base-column-width", `${data.layout.columnWidth}px`);
        tiles.replaceChildren();
        const isList = data.layout.type === "list";
        const isBoard = data.layout.type === "kanban";
        const canMove = isBoard && Boolean(data.baseRevision)
          && (data.groupProperty?.startsWith("note.") || data.groupProperty === "file.folder"
              || data.groupProperty && !/^(?:file|formula)[.[]/.test(data.groupProperty));
        if (isBoard && !data.grouped) {
          tiles.append(element("p", "muted", "Choose a grouping property in View settings."));
          return;
        }
        for (const group of groups) {
          const section = element("section", isBoard ? "bases-board-column" : "");
          tiles.append(section);
          if (data.grouped) {
            const heading = element("header", "bases-group-label");
            section.append(heading);
            groupHeading(heading, group);
            if (canMove) button(heading, "New", () => createNote(group));
            if (isBoard && data.baseRevision) {
              heading.draggable = true;
              heading.addEventListener("dragstart", event => {
                if (mutating || editing) { event.preventDefault(); return; }
                boardDrag = { group };
                refreshPending = true;
                event.dataTransfer.setData("text/plain", group.label);
              });
              heading.addEventListener("dragend", () => { boardDrag = undefined; restartPolling(); });
            }
          }
          if (isBoard && data.baseRevision) {
            section.addEventListener("dragover", event => {
              if (boardDrag?.group && boardDrag.group.key !== group.key || canMove && boardDrag?.row) event.preventDefault();
            });
            section.addEventListener("drop", async event => {
              if (!boardDrag) return;
              event.preventDefault();
              const { row, group: from } = boardDrag;
              boardDrag = undefined;
              if (from.key === group.key) return;
              try {
                if (row && canMove) {
                  await mutate({ action: "move-card", path: row.path, from: from.value, to: group.value });
                  setText(saved, "Card moved. The index will pick up the change.");
                } else if (!row) {
                  const order = groups.filter(item => item.key !== from.key);
                  order.splice(order.indexOf(group), 0, from);
                  await mutate({ action: "change-configuration", operation: "settings",
                    settings: { groupOrder: order.map(item => item.value) } });
                }
                void load(true);
              } catch (failure) { report(failure.message); }
            });
          }
          if (group.summary.length) {
            section.append(element("p", "bases-summary", group.summary.map(item =>
              `${data.columns[item.index].label} ${item.label} ${display(item.value)}`).join(" · ")));
          }
          const list = element(isList && data.layout.marker === "number" ? "ol" : "ul", "bases-items");
          if (isList) list.dataset.marker = data.layout.marker;
          for (const row of collapsed.has(group.key) ? [] : group.rows) {
            const item = element("li", "bases-item");
            if (canMove && (!row.attachment || data.groupProperty === "file.folder")) {
              item.draggable = true;
              item.addEventListener("dragstart", event => {
                if (mutating || editing) { event.preventDefault(); return; }
                boardDrag = { row, group };
                refreshPending = true;
                event.dataTransfer.setData("text/plain", row.path);
              });
              item.addEventListener("dragend", () => { boardDrag = undefined; restartPolling(); });
            }
            if (row.cover?.color) {
              const swatch = element("span", "bases-cover");
              swatch.style.backgroundColor = row.cover.color;
              item.append(swatch);
            } else if (row.cover?.url && /^https?:\/\//i.test(row.cover.url)) {
              const img = element("img", "bases-cover");
              img.alt = "";
              img.loading = "lazy";
              img.referrerPolicy = "no-referrer";
              img.src = row.cover.url;
              item.append(img);
            } else if (row.cover?.path) {
              const img = element("img", "bases-cover");
              img.alt = "";
              img.dataset.path = row.cover.path;
              item.append(img);
              observer.observe(img);
            }
            const details = element("div", data.layout.indentProperties ? "bases-properties indented" : "bases-properties");
            const title = element("strong");
            const titleIndex = data.columns.length ? 0 : -1;
            const titleText = titleIndex < 0 ? row.path.split("/").at(-1) : display(row.values[titleIndex]);
            noteButton(title, row.path, titleText || row.path.split("/").at(-1));
            details.append(title);
            row.values.forEach((value, index) => {
              if (index === titleIndex || display(value) === "") return;
              if (isList && !data.layout.indentProperties) {
                details.append(data.layout.separator);
                renderValue(details, value);
                return;
              }
              const property = element("div", "bases-property");
              property.append(element("span", "muted", data.columns[index].label));
              const text = element("span");
              renderValue(text, value);
              property.append(text);
              details.append(property);
            });
            item.append(details);
            list.append(item);
          }
          section.append(list);
        }
      }

      function results(data) {
        page = data.page;
        stopCovers();
        resetRendering();
        const isTable = data.layout.type === "table";
        tableData = data;
        properties.hidden = Boolean(embed);
        properties.disabled = !tableData?.baseRevision;
        if (propertyList.isConnected) {
          renderProperties();
          if (layoutFocus?.choice && propertyList.closest(":popover-open")) restorePropertyFocus(layoutFocus.choice);
        }
        table.hidden = !isTable;
        tiles.hidden = isTable;
        const groups = groupedRows(data);
        if (isTable) {
          tiles.replaceChildren();
          renderTable(data, groups);
        } else if (data.layout.type === "map") {
          table.replaceChildren();
          stopCovers = renderBaseMap(tiles, data, path => openNote(folder, path, origin, signal));
        } else {
          table.replaceChildren();
          renderTiles(data, groups);
        }
        layoutFocus = undefined;
        const from = page * data.pageSize;
        setText(count, data.total ? `${from + 1}–${from + data.rows.length} of ${data.total}` : "No matching files");
        prev.disabled = page === 0;
        next.disabled = from + data.rows.length >= data.total;
        pages.hidden = false;
        setBusy(mutating || editing);
      }

      function restartPolling() {
        clearTimeout(timer);
        timer = setTimeout(load, 2500);
      }

      async function changeRoot(command) {
        if (mutating || editing) return;
        mutating = true;
        sequence += 1;
        remove.disabled = true;
        report();
        setText(feedback, command.action === "add-root" ? "Approving folder…" : "Removing folder from Bases…");
        try {
          const data = await send(command);
          if (signal.aborted) return;
          select({ nextFolder: data.root || "", nextBase: "" });
        } catch (failure) {
          if (!signal.aborted) report(failure.message);
        } finally {
          mutating = false;
          if (!signal.aborted) void load(true, Boolean(error.textContent));
        }
      }

      async function load(force = false, keepError = false) {
        if (force) refreshPending = true;
        if (mutating || editing || sizing || dragging || boardDrag || signal.aborted) return;
        force = refreshPending;
        refreshPending = false;
        clearTimeout(timer);
        const ticket = ++sequence;
        const outdated = () => signal.aborted || ticket !== sequence || sizing || dragging || boardDrag;
        try {
          if (embed) {
            if (!panel.isConnected || !panel.getClientRects().length) return;
            const result = await send({ action: "embed-query", ...embed, ...(view === null ? {} : { view }),
              page, seed });
            if (outdated()) return;
            const revision = JSON.stringify([result.revision, result.baseRevision, result.view, result.page]);
            if (!force && stamp === revision) return;
            stamp = revision;
            folder = result.root;
            base = result.base;
            choices(viewPicker, result.views.map((name, index) => [index, name]), result.view);
            setText(feedback, "");
            report();
            results(result);
            return;
          }
          let data = await send({ action: "status", root: folder });
          if (outdated()) return;
          if (!data.roots.some(item => item.id === folder)) {
            select({ nextFolder: data.roots[0]?.id || "", nextBase: "" });
            if (folder) data = await send({ action: "status", root: folder });
          }
          if (outdated()) return;
          const index = data.roots.find(item => item.id === folder);
          choices(folderPicker, data.roots.map(item => [item.id, item.directory]), folder);
          remove.disabled = !folder;
          const available = newestBase && !data.bases.includes(newestBase) ? [...data.bases, newestBase] : data.bases;
          if (data.bases.includes(newestBase)) newestBase = undefined;
          if (!available.includes(base)) select({ nextBase: available[0] || "" });
          choices(basePicker, available.map(path => [path, path]), base);
          setBusy(false);
          const lastCheck = index?.checked ? ` · Last full check ${new Date(index.checked * 1000).toLocaleString()}` : "";
          const scanned = index?.examined ? ` · ${index.examined.toLocaleString()} files checked` : "";
          const unavailable = index?.unavailable ? ` · ${index.unavailable} unavailable` : "";
          const stage = data.online ? index?.stage : "Harness stopped or unavailable · showing saved index";
          setText(feedback, index ? `${stage} · ${data.indexed.toLocaleString()} indexed${scanned}${unavailable}${lastCheck}`
            : "Add a folder to start indexing Markdown.");
          issues.hidden = !data.issueCount;
          if (data.issueCount) {
            setText(issueCount, `${data.issueCount} frontmatter issues${data.issueCount > data.issues.length ? " (first 20 shown)" : ""}`);
            issueList.replaceChildren(...data.issues.map(issue => element("li", "", `${issue.path} · ${issue.error}`)));
          }
          if (!base) {
            choices(viewPicker, [], "");
            if (!keepError) report();
            if (index?.checked)
              setText(count, "Save a .base file in this folder to open a table.");
            pages.hidden = !index?.checked;
            prev.hidden = next.hidden = true;
            return;
          }
          prev.hidden = next.hidden = false;
          const revision = JSON.stringify([folder, base, index.revision, page, view, sort, search.value,
            activeNote.checked ? contextDocument : ""]);
          if (!force && stamp === revision) return;
          const { views } = await send({ action: "views", root: folder, base });
          if (outdated()) return;
          view = Math.min(view, views.length - 1);
          choices(viewPicker, views.map((name, index) => [index, name]), view);
          const result = await send({ action: "query", ...queryOptions() });
          if (!outdated()) {
            stamp = revision;
            if (!keepError) report();
            results(result);
          }
        } catch (failure) {
          if (!outdated()) report(failure.message);
        } finally {
          if (!outdated()) restartPolling();
        }
      }

      folderPicker.addEventListener("change", () => {
        select({ nextFolder: folderPicker.value, nextBase: "" });
        void load();
      }, { signal });
      search.addEventListener("input", () => {
        clearTimeout(searchTimer);
        searchTimer = setTimeout(() => { page = 0; void load(true); }, 200);
      }, { signal });
      activeNote.addEventListener("change", () => { page = 0; void load(true); }, { signal });
      window.addEventListener("bases-active-document", event => {
        if (contextDocument === event.detail.document) return;
        contextDocument = event.detail.document;
        if (activeNote.checked) { page = 0; void load(true); }
      }, { signal });
      basePicker.addEventListener("change", () => {
        select({ nextBase: basePicker.value });
        void load();
      }, { signal });
      viewPicker.addEventListener("change", () => {
        select({ nextView: Number(viewPicker.value) });
        void load();
      }, { signal });
      window.addEventListener("bases-folder", event => {
        if (event.detail.path) void changeRoot({ action: "add-root", directory: event.detail.path });
      }, { signal });
      window.addEventListener("bases-open-error", event => {
        if (event.detail.root === folder) report(event.detail.error);
      }, { signal });
      if (embed) view = null;
      void load();
      return () => {
        clearTimeout(timer);
        clearTimeout(searchTimer);
        stopCovers();
        lifetime.abort();
      };
    },
  };
}
