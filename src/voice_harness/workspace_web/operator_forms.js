import { choiceList, element, summary } from "./view.js";

import { reconcile, setHidden, setText } from "./view.js";

export function field(root, title, type = "text", attrs = {}) {
  const box = element("label", type === "checkbox" ? "voice-check" : "field");
  const input = element(["select", "textarea"].includes(type) ? type : "input");
  if (input.tagName === "INPUT") input.type = type;
  Object.assign(input, attrs);
  if (type === "checkbox") box.append(input, document.createTextNode(title));
  else box.append(document.createTextNode(title), input);
  root.append(box);
  return input;
}

export function button(root, name, action, primary = false) {
  const control = element("button", primary ? "primary" : "quiet", name);
  control.type = "button";
  control.addEventListener("click", action);
  root.append(control);
  return control;
}

export function choice(input, items, fallback = "") {
  const old = input.value;
  choiceList(input, items, items.some(([key]) => key === old) ? old : fallback);
}

export function status(root, label = "") {
  const message = element("p", "muted", label);
  message.role = "status";
  root.append(message);
  return message;
}

export function action(store, message) {
  return async (command, data = null) => {
    message.textContent = "";
    delete message.dataset.kind;
    try {
      return await store.operatorCommand(command, data);
    } catch (error) {
      message.dataset.kind = "error";
      message.textContent = error.message;
      return undefined;
    }
  };
}

export function details(root, title) {
  const box = element("details", "voice-worker");
  box.append(element("summary", "", title));
  const body = element("div", "settings-form");
  box.append(body);
  root.append(box);
  return body;
}

export function offlineSummary(root, title, state, rows) {
  summary(root, title, state.operator ? rows : [["Host", "Start the harness"]]);
}

export function picker(root, event, attrs, selected) {
  const file = element("input");
  Object.assign(file, { type: "file", hidden: true, ...attrs });
  root.append(file);
  file.addEventListener("click", () => window.addEventListener(event, message => {
    if (root.isConnected) selected(message.detail);
  }, { once: true }));
  return () => file.click();
}

const transcriptRows = new WeakMap();

export function transcript(root, entries, key, { outgoing, renderBody } = {}) {
  if (root.dataset.rendered === key) return;
  const follow = root.scrollHeight - root.clientHeight - root.scrollTop < 36;
  const scroll = root.scrollTop;
  root.dataset.rendered = key;
  if (!transcriptRows.has(root)) transcriptRows.set(root, new Map());
  reconcile(root, entries, transcriptRows.get(root), (entry, index) => entry.id ?? index, () => {
    const row = element("article", "operator-message");
    const body = renderBody ? element("div", "message-markdown") : element("p");
    row.append(element("strong"), element("span", "muted"), body);
    return row;
  }, (row, message) => {
    const { speaker, body, origin, status: note } = message;
    if (outgoing) row.classList.toggle("outgoing", outgoing(message));
    const meta = row.children[1];
    setText(row.firstChild, speaker);
    setText(meta, [origin, note].filter(Boolean).join(" · "));
    setHidden(meta, !origin && !note);
    (renderBody ?? setText)(row.lastChild, body);
  });
  root.scrollTop = follow ? root.scrollHeight : scroll;
}
