import { button, field, status } from "./operator_forms.js";
import { element, setText } from "./view.js";
import { display } from "./bases_render.js";

const layouts = ["table", "list", "cards", "kanban", "map"];
const general = [
  ["name", "View name"], ["limit", "Result limit", "number"],
  ["groupBy", "Group by", "json"], ["groupOrder", "Manual group order", "json"],
  ["sort", "Sort priorities", "json"], ["filters", "This view filters", "json"],
];
const options = {
  table: [["rowHeight", "Row height", ["short", "medium", "tall", "extra-tall"]],
    ["summaries", "Column summaries", "json"]],
  list: [["marker", "List markers", ["bullet", "number", "none"]],
    ["indentProperties", "Indent properties", "checkbox"], ["separator", "Property separator"]],
  cards: [["cardSize", "Card width", "number"]],
  kanban: [["columnWidth", "Column width", "number"]],
  map: [["coordinates", "Coordinates property"], ["markerIcon", "Icon property"],
    ["markerColor", "Color property"], ["center", "Latitude, longitude"], ["mapHeight", "Height", "number"],
    ["defaultZoom", "Initial zoom", "number"], ["minZoom", "Minimum zoom", "number"],
    ["maxZoom", "Maximum zoom", "number"], ["mapTiles", "Map tiles"], ["mapTilesDark", "Dark map tiles"]],
};
const covers = [["image", "Cover property"], ["imageFit", "Cover fit", ["cover", "contain"]],
  ["imageAspectRatio", "Cover aspect ratio", "number"]];

function choices(control, items, selected) {
  control.replaceChildren(...items.map(value => {
    const option = element("option", "", value);
    option.value = value;
    return option;
  }));
  control.value = selected;
}

function setting(parent, [key, label, type], value, controls) {
  const control = field(parent, label, Array.isArray(type) ? "select" : type === "json" ? "textarea" : "input");
  if (Array.isArray(type)) choices(control, ["", ...type], String(value ?? ""));
  else if (type === "checkbox") {
    control.type = "checkbox";
    control.checked = value === true;
  } else if (type === "json") {
    control.rows = 3;
    control.spellcheck = false;
    control.value = value === undefined ? "" : JSON.stringify(value, null, 2);
  } else {
    control.type = type ?? "text";
    if (type === "number") control.step = "any";
    control.value = value ?? "";
  }
  const original = control.value;
  const checked = control.checked;
  controls?.set(key, control);
  return () => {
    if (control.value === original && control.checked === checked) return [];
    if (type === "checkbox") return [[key, control.checked]];
    if (type === "json") {
      try { return [[key, control.value.trim() ? JSON.parse(control.value) : null]]; }
      catch { throw new Error(`${label} needs valid JSON.`); }
    }
    if (type === "number") return [[key, control.value === "" ? null : control.valueAsNumber]];
    return [[key, key === "separator" ? control.value : control.value.trim() || null]];
  };
}

function propertyPicker(parent, catalog, label = "Property") {
  const control = field(parent, label, "select");
  control.append(element("option", "", "Choose a property"));
  control.firstChild.value = "";
  for (const { property, label } of catalog) {
    const option = element("option", "", label);
    option.value = property;
    control.append(option);
  }
  return control;
}

function filterBuilder(parent, control, catalog, feedback) {
  const form = element("div", "bases-controls");
  const property = propertyPicker(form, catalog, "Filter property");
  const operator = field(form, "Operator", "select");
  choices(operator, ["==", "!=", ">", ">=", "<", "<=", "contains", "startsWith", "endsWith", "isEmpty"], "==");
  const value = field(form, "Value expression");
  const conjunction = field(form, "Filter group", "select");
  choices(conjunction, ["and", "or", "not"], "and");
  button(form, "Add filter condition", () => {
    if (!property.value) { setText(feedback, "Choose a filter property."); return; }
    try {
      const current = control.value.trim() ? JSON.parse(control.value) : null;
      const key = conjunction.value;
      const match = /^(file|note|formula)\.(.+)$/.exec(property.value);
      const left = match ? `${match[1]}[${JSON.stringify(match[2])}]` : property.value;
      const right = value.value.trim() || "null";
      const operation = operator.value;
      const condition = operation === "isEmpty" ? `${left}.isEmpty()` :
        /^[a-z]/.test(operation) ? `${left}.${operation}(${right})` : `${left} ${operation} (${right})`;
      const next = Array.isArray(current?.[key]) ? [...current[key], condition]
        : current ? [current, condition] : [condition];
      control.value = JSON.stringify({ [key]: next }, null, 2);
      setText(feedback, "");
    } catch { setText(feedback, "Correct the filter JSON before adding a condition."); }
  });
  parent.append(form);
}

function sortAndGroup(parent, controls, catalog, groups, feedback) {
  const tools = element("div", "bases-controls");
  const property = propertyPicker(tools, catalog, "Sort or group property");
  const direction = field(tools, "Direction", "select");
  choices(direction, ["ASC", "DESC"], "ASC");
  const sort = controls.get("sort"), group = controls.get("groupBy"), manual = controls.get("groupOrder");
  const rows = element("div", "bases-group-options");
  const groupedProperty = () => group.value.trim() ? JSON.parse(group.value)?.property : undefined;
  const initialProperty = groupedProperty();
  let editedProperty = initialProperty;
  const knownGroups = () => groupedProperty() === initialProperty ? groups : [];
  const readManual = () => manual.value.trim() ? JSON.parse(manual.value) : knownGroups();
  const writeManual = values => {
    manual.value = JSON.stringify(values, null, 2);
    showGroups();
  };
  function showGroups() {
    rows.replaceChildren();
    try {
      const current = readManual();
      const key = value => JSON.stringify(value);
      const active = new Map(current.map(value => [key(value), value]));
      const known = new Map([...active, ...knownGroups().map(value => [key(value), value])]);
      for (const [id, value] of known) {
        const row = element("div", "bases-group-option");
        const index = [...active.keys()].indexOf(id);
        const toggle = field(row, display(value) || "No value", "checkbox", { checked: active.has(id) });
        toggle.addEventListener("change", () => writeManual(toggle.checked ? [...current, value] : current.filter(item => key(item) !== id)));
        for (const [label, by] of [["Move earlier", -1], ["Move later", 1]]) {
          const move = button(row, label, () => {
            const order = [...current];
            order.splice(index, 1);
            order.splice(index + by, 0, value);
            writeManual(order);
          });
          move.setAttribute("aria-label", `${label}: ${display(value) || "No value"}`);
          move.disabled = index < 0 || index + by < 0 || index + by >= current.length;
        }
        rows.append(row);
      }
    } catch { setText(rows, "Use a JSON list for manual group order."); }
  }
  const item = () => ({ property: property.value, direction: direction.value });
  button(tools, "Add sort", () => {
    if (!property.value) return;
    try { sort.value = JSON.stringify([...(sort.value.trim() ? JSON.parse(sort.value) : []), item()], null, 2); }
    catch { setText(feedback, "Correct the sort priorities before adding a sort."); }
  });
  button(tools, "Group by property", () => {
    if (!property.value) return;
    group.value = JSON.stringify(item(), null, 2);
    editedProperty = property.value;
    manual.value = "";
    showGroups();
  });
  button(tools, "Clear grouping", () => { group.value = manual.value = ""; editedProperty = undefined; showGroups(); });
  button(tools, "Show all groups", () => {
    try {
      if (groupedProperty() !== initialProperty) { manual.value = ""; showGroups(); return; }
      const current = readManual();
      const ordered = new Map([...current, ...knownGroups()].map(value => [JSON.stringify(value), value]));
      writeManual([...ordered.values()]);
    } catch { setText(feedback, "Correct the manual group order before showing all groups."); }
  });
  button(tools, "Hide all groups", () => writeManual([]));
  button(tools, "Use automatic group order", () => { manual.value = ""; showGroups(); });
  const newGroup = field(tools, "Empty group value");
  button(tools, "Add group", () => {
    const text = newGroup.value.trim();
    if (!text) return;
    let value;
    try { value = JSON.parse(text); } catch { value = text; }
    try { writeManual([...readManual(), value]); newGroup.value = ""; }
    catch { setText(feedback, "Correct the manual group order before adding a group."); }
  });
  manual.addEventListener("change", showGroups);
  group.addEventListener("change", () => {
    try {
      const property = groupedProperty();
      if (property !== editedProperty) manual.value = "";
      editedProperty = property;
    } catch { /* The JSON input keeps its draft for correction. */ }
    showGroups();
  });
  parent.append(tools, rows);
  showGroups();
}

export async function configureBase(panel, read, save, selected, groups = [], focusFormula = "") {
  const loaded = await read();
  if (!loaded || !panel.isConnected) return;
  const { definition, revision, catalog } = loaded;
  if (!revision) throw new Error("The Base source file is unavailable.");
  const dialog = element("dialog", "bases-dialog");
  dialog.setAttribute("aria-label", "Base settings");
  const main = element("div", "bases-settings");
  const sharedSettings = element("div", "bases-settings");
  const layoutSettings = element("div", "bases-settings");
  const footer = element("div", "bases-controls");
  const feedback = status(footer);
  feedback.setAttribute("role", "alert");
  const current = definition.views[selected] ?? definition.views[0];
  const name = field(main, "New or duplicate view name", "input");
  const type = field(main, "Layout", "select");
  choices(type, layouts, layouts.includes(current.type) ? current.type : "table");
  let busy = false;
  let readers = [];
  const sharedControls = new Map();
  const sharedReaders = general.map(spec => setting(sharedSettings, spec, current[spec[0]], sharedControls));
  filterBuilder(sharedSettings, sharedControls.get("filters"), catalog, feedback);
  sortAndGroup(sharedSettings, sharedControls, catalog, groups, feedback);
  const layoutsByType = new Map();

  function showLayoutSettings() {
    if (!layoutsByType.has(type.value)) {
      const fields = element("div", "bases-settings");
      const specific = [...options[type.value], ...(["cards", "kanban"].includes(type.value) ? covers : [])];
      layoutsByType.set(type.value, { fields, read: specific.map(spec => setting(fields, spec, current[spec[0]])) });
    }
    const layout = layoutsByType.get(type.value);
    layoutSettings.replaceChildren(layout.fields);
    readers = [...sharedReaders, ...layout.read];
  }

  async function submit(data) {
    if (busy) return;
    busy = true;
    setText(feedback, "Saving Base settings…");
    try {
      await save({ revision, ...data });
      dialog.close();
    } catch (error) {
      setText(feedback, error.message);
    } finally {
      busy = false;
    }
  }

  button(main, "Add view", () => submit({ operation: "add", name: name.value, type: type.value }));
  button(main, "Duplicate view", () => submit({ operation: "duplicate", name: name.value }));
  const earlier = button(main, "Move view earlier", () => submit({ operation: "move", to: selected - 1 }));
  const later = button(main, "Move view later", () => submit({ operation: "move", to: selected + 1 }));
  earlier.disabled = selected === 0;
  later.disabled = selected === definition.views.length - 1;
  const remove = button(main, "Delete view", () => {
    if (window.confirm(`Delete the ${current.name ?? "Table"} view?`)) void submit({ operation: "remove" });
  });
  remove.disabled = definition.views.length === 1;
  const viewSection = element("fieldset");
  viewSection.append(element("legend", "", "View settings"), sharedSettings, layoutSettings);
  button(viewSection, "Save view settings", () => {
    try {
      void submit({ operation: "settings", settings: { type: type.value, ...Object.fromEntries(readers.flatMap(read => read())) } });
    } catch (error) {
      setText(feedback, error.message);
    }
  });
  const baseSection = element("fieldset");
  baseSection.append(element("legend", "", "All views"));
  const sections = [["filters", "All views filters", "json"], ["formulas", "Formula names and expressions", "json"],
    ["properties", "Property display names", "json"], ["summaries", "Custom summary names and expressions", "json"]];
  const controls = new Map();
  const readSections = sections.map(spec => setting(baseSection, spec, definition[spec[0]], controls));
  filterBuilder(baseSection, controls.get("filters"), catalog, feedback);
  const formulaName = field(baseSection, "Formula name", "text", { value: focusFormula });
  const formula = field(baseSection, "Formula expression", "text", { value: definition.formulas?.[focusFormula] ?? "" });
  button(baseSection, "Apply formula", () => {
    if (!formulaName.value.trim() || !formula.value.trim()) { setText(feedback, "Enter a formula name and expression."); return; }
    try {
      const control = controls.get("formulas");
      const formulas = control.value.trim() ? JSON.parse(control.value) : {};
      control.value = JSON.stringify({ ...formulas, [formulaName.value.trim()]: formula.value.trim() }, null, 2);
    } catch { setText(feedback, "Correct the formulas JSON before adding a formula."); }
  });
  button(baseSection, "Save shared settings", () => {
    try {
      const entries = readSections.flatMap(read => read()).map(([key, value]) => [key, key === "filters" ? value : value ?? {}]);
      void submit({ operation: "sections", sections: Object.fromEntries(entries) });
    } catch (error) {
      setText(feedback, error.message);
    }
  });
  button(footer, "Close", () => { if (!busy) dialog.close(); });
  type.addEventListener("change", showLayoutSettings);
  dialog.addEventListener("close", () => dialog.remove(), { once: true });
  dialog.addEventListener("cancel", event => { if (busy) event.preventDefault(); });
  dialog.append(main, viewSection, baseSection, footer);
  panel.append(dialog);
  showLayoutSettings();
  dialog.showModal();
  if (focusFormula) formula.focus();
}

export function tabularText(data, delimiter, protectSpreadsheet = true) {
  const encode = value => {
    let text = display(value);
    if (protectSpreadsheet && typeof value !== "number" && /^(?:[\t\r\n]|\s*[=+@-])/.test(text)) text = "'" + text;
    return text.includes(delimiter) || /["\r\n]/.test(text) ? '"' + text.replaceAll('"', '""') + '"' : text;
  };
  return [data.columns.map(column => column.label), ...data.rows.map(row => row.values)]
    .map(row => row.map(encode).join(delimiter)).join("\r\n") + "\r\n";
}
