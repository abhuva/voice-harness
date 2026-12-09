import { button, positionPopover, status } from "./operator_forms.js";
import { element, setText } from "./view.js";

export async function editBaseCell(panel, cell, column, request, close) {
  const editor = element("div", "workspace-popover bases-cell-editor");
  editor.setAttribute("popover", "manual");
  editor.setAttribute("role", "dialog");
  editor.setAttribute("aria-label", `Edit ${column}`);
  const feedback = status(editor, "Reading property…");
  panel.append(editor);
  editor.showPopover();
  positionPopover(editor, cell);
  let busy = false, lookup, pending;
  const cancel = button(editor, "Cancel", () => finish());
  cancel.focus({ preventScroll: true });

  function finish(result) {
    if (busy) return;
    clearTimeout(lookup);
    pending?.abort();
    editor.remove();
    cell.focus({ preventScroll: true });
    close(result);
  }

  editor.addEventListener("keydown", event => {
    if (event.key === "Escape") {
      event.preventDefault();
      event.stopPropagation();
      finish();
    }
  });

  let source;
  try {
    source = await request({ action: "note-property" });
    if (!editor.isConnected) return;
  } catch (failure) {
    if (editor.isConnected) setText(feedback, failure.message);
    return;
  }

  const { kind, value } = source;
  let list = kind === "list" ? (value ?? []).slice() : [];
  const entries = element("div", "bases-list-values");
  const multiline = kind === "text" && value?.includes("\n");
  const offset = kind === "datetime" ? value?.match(/(?:Z|[+-]\d\d:\d\d)$/)?.[0] ?? "" : "";
  const localDate = kind === "datetime" && offset ? value.slice(0, -offset.length) : value;
  const preciseDate = kind === "datetime" && /\.\d{4,}$/.test(localDate ?? "");
  const input = element(multiline ? "textarea" : "input");
  if (!multiline) {
    input.type = { checkbox: "checkbox", number: "number", date: "date",
      datetime: preciseDate ? "text" : "datetime-local" }[kind] ?? "text";
    if (kind === "number" || kind === "datetime") input.step = "any";
  }
  input.setAttribute("aria-label", kind === "list" ? `Add to ${column}` : column);
  input.autocomplete = "off";
  input.value = kind === "list" || kind === "checkbox" ? "" : localDate ?? "";
  if (kind === "checkbox") {
    input.indeterminate = value === null;
    input.checked = value === true;
  }

  const options = element("div", "bases-suggestions");
  options.id = `base-suggestions-${crypto.randomUUID()}`;
  options.setAttribute("role", "listbox");
  options.hidden = true;
  const suggest = ["text", "number", "list"].includes(kind) && !multiline;
  if (suggest) {
    if (kind !== "number") {
      input.setAttribute("role", "combobox");
      input.setAttribute("aria-autocomplete", "list");
    }
    input.setAttribute("aria-controls", options.id);
  }
  const actions = element("div", "bases-edit-actions");
  button(actions, "Save", () => void commit());
  button(actions, "Clear", () => void commit(null));
  actions.append(cancel);
  let refresh;
  editor.replaceChildren(entries, input, options, actions, feedback);
  setText(feedback, "");
  refresh = button(actions, "Check current value", () => void recheck());
  refresh.hidden = true;

  function renderEntries() {
    entries.replaceChildren();
    list.forEach((value, index) => {
      const remove = button(entries, `${value} ×`, () => {
        list.splice(index, 1);
        renderEntries();
        input.focus();
        void search();
      });
      remove.setAttribute("aria-label", `Remove ${value}`);
    });
  }
  renderEntries();

  let matches = [], active = -1;
  function highlight(index) {
    active = index;
    options.querySelectorAll("[role=option]").forEach((option, i) => {
      option.setAttribute("aria-selected", String(i === active));
    });
    const option = options.children[active];
    if (option) {
      input.setAttribute("aria-activedescendant", option.id);
      option.scrollIntoView({ block: "nearest" });
    } else {
      input.removeAttribute("aria-activedescendant");
    }
  }

  function show(values) {
    matches = values.filter(item => kind !== "list" || !list.includes(item));
    options.replaceChildren(...matches.map((value, index) => {
      const option = element("div", "bases-suggestion", String(value));
      option.id = `${options.id}-${index}`;
      option.setAttribute("role", "option");
      option.addEventListener("pointerdown", event => event.preventDefault());
      option.addEventListener("click", () => choose(value));
      return option;
    }));
    options.hidden = !matches.length;
    if (suggest && kind !== "number") input.setAttribute("aria-expanded", String(!options.hidden));
    highlight(-1);
    positionPopover(editor, cell);
  }

  function choose(value) {
    if (kind === "list") {
      list.push(value);
      input.value = "";
      renderEntries();
      void search();
    } else {
      input.value = value;
      show([]);
    }
    input.focus();
  }

  async function search(term = input.value) {
    if (!suggest || busy) return;
    pending?.abort();
    const controller = new AbortController();
    pending = controller;
    try {
      const data = await request({ action: "suggestions", kind, search: term.slice(0, 2048) }, controller.signal);
      if (!controller.signal.aborted && editor.isConnected) show(data.values);
    } catch (failure) {
      if (!controller.signal.aborted && editor.isConnected) setText(feedback, failure.message);
    }
  }

  function setBusy(value) {
    busy = value;
    for (const control of editor.querySelectorAll("input, button, textarea")) control.disabled = value;
  }

  async function recheck() {
    setBusy(true);
    try {
      const current = await request({ action: "note-property" });
      if (current.kind !== kind) {
        setText(feedback, "The property type changed. Reopen this cell to edit it.");
        return;
      }
      source = current;
      refresh.hidden = true;
      setText(feedback, `Current value on disk: ${current.value === null ? "empty" : JSON.stringify(current.value)}. Save to replace it.`);
    } catch (failure) {
      setText(feedback, failure.message);
    } finally {
      setBusy(false);
    }
  }

  function draft() {
    if (kind === "checkbox") return input.indeterminate ? null : input.checked;
    if (kind === "list") return input.value.trim() ? [...list, input.value.trim()] : list;
    if (kind === "datetime" && input.value) return input.value + offset;
    return input.value || null;
  }

  async function commit(value) {
    if (busy || (value === undefined && !input.reportValidity())) return;
    if (value === undefined) value = draft();
    clearTimeout(lookup);
    pending?.abort();
    show([]);
    setBusy(true);
    setText(feedback, "Saving property…");
    try {
      const result = await request({ action: "change-note-property", revision: source.revision, value });
      setBusy(false);
      finish(result);
    } catch (failure) {
      setBusy(false);
      setText(feedback, failure.message);
      refresh.hidden = failure.code !== "file-changed";
      input.focus();
    }
  }

  input.addEventListener("input", () => {
    pending?.abort();
    clearTimeout(lookup);
    show([]);
    lookup = setTimeout(search, 110);
  });
  input.addEventListener("keydown", event => {
    if (event.isComposing) return;
    if (matches.length && ["ArrowDown", "ArrowUp"].includes(event.key)) {
      event.preventDefault();
      const step = event.key === "ArrowDown" ? 1 : -1;
      highlight(active === -1 && step < 0 ? matches.length - 1 : (active + step + matches.length) % matches.length);
    } else if (event.key === "Enter" && (!multiline || event.ctrlKey)) {
      event.preventDefault();
      if (active >= 0) choose(matches[active]);
      else if (kind === "list" && input.value.trim()) choose(input.value.trim());
      else void commit();
    }
  });
  input.focus({ preventScroll: true });
  if (kind === "text" && !multiline) input.select();
  positionPopover(editor, cell);
  void search("");
}
