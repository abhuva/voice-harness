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

export function resizableComposer(root, title, className, attrs) {
  const box = element("div", `field resizable-composer ${className}`);
  const label = element("label", "", title);
  const text = Object.assign(element("textarea"), attrs, { id: `message-${crypto.randomUUID()}` });
  label.htmlFor = text.id;
  const grip = element("span", "composer-grip");
  grip.tabIndex = 0;
  grip.setAttribute("role", "separator");
  grip.setAttribute("aria-label", "Resize message box");
  grip.setAttribute("aria-controls", text.id);
  grip.title = "Drag or use Up and Down to resize the message box";
  box.append(label, text, grip);
  root.append(box);

  let drag;
  function resize(height) {
    const { minHeight, maxHeight } = getComputedStyle(text);
    const min = Math.ceil(parseFloat(minHeight));
    const max = Math.floor(parseFloat(maxHeight));
    const next = Math.max(min, Math.min(max, Math.round(height)));
    text.style.height = `${next}px`;
    grip.setAttribute("aria-valuemin", min);
    grip.setAttribute("aria-valuemax", max);
    grip.setAttribute("aria-valuenow", next);
  }

  grip.addEventListener("focus", () => resize(text.offsetHeight));
  grip.addEventListener("keydown", event => {
    if (event.key !== "ArrowUp" && event.key !== "ArrowDown") return;
    event.preventDefault();
    resize(text.offsetHeight + (event.key === "ArrowUp" ? 16 : -16));
  });
  grip.addEventListener("pointerdown", event => {
    if (event.button !== 0 || !event.isPrimary) return;
    event.preventDefault();
    grip.focus({ preventScroll: true });
    const height = text.offsetHeight;
    drag = { y: event.clientY, height, scale: text.getBoundingClientRect().height / height };
    grip.setPointerCapture(event.pointerId);
  });
  grip.addEventListener("pointermove", event => {
    if (drag && grip.hasPointerCapture(event.pointerId))
      resize(drag.height + (drag.y - event.clientY) / drag.scale);
  });
  grip.addEventListener("lostpointercapture", () => { drag = undefined; });
  return text;
}

export function button(root, name, action, primary = false) {
  const control = element("button", primary ? "primary" : "quiet", name);
  control.type = "button";
  control.addEventListener("click", action);
  root.append(control);
  return control;
}

export function positionPopover(popover, trigger) {
  const { left, top, bottom } = trigger.getBoundingClientRect();
  const { width, height } = popover.getBoundingClientRect();
  const zoom = popover.currentCSSZoom ?? 1;
  const x = Math.max(4, Math.min(left, innerWidth - width - 4));
  const y = Math.max(4, bottom + height + 4 <= innerHeight ? bottom + 4 :
    Math.min(top - height - 4, innerHeight - height - 4));
  popover.style.left = `${x / zoom}px`;
  popover.style.top = `${y / zoom}px`;
}

export function actionPopover(root, className) {
  const popover = element("div", `workspace-popover ${className}`);
  popover.setAttribute("popover", "auto");
  popover.setAttribute("role", "dialog");
  popover.id = "workspace-action-" + crypto.randomUUID();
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
    positionPopover(popover, trigger);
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

export function picker(root, event, selected) {
  return () => {
    window.addEventListener(event, message => {
      if (root.isConnected) selected(message.detail);
    }, { once: true });
    window.open(`/native/picker/${event}`, "_blank");
  };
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
    if (renderBody) renderBody(row.lastChild, body, message);
    else setText(row.lastChild, body);
  });
  root.scrollTop = follow ? root.scrollHeight : scroll;
}
