import { element, reconcile } from "./view.js";

const whole = { x: 0, y: 0, w: 1, h: 1 };
const dragThreshold = 4;
const tileSelector = ".minimap-tile, .minimap-desktop";

function place(node, { x, y, w, h }) {
  node.style.left = `${100 * x}%`;
  node.style.top = `${100 * y}%`;
  node.style.width = `${100 * w}%`;
  node.style.height = `${100 * h}%`;
}

function boundsBetween(first, last) {
  const x = Math.min(first.x, last.x);
  const y = Math.min(first.y, last.y);
  return { x, y, w: Math.max(first.x + first.w, last.x + last.w) - x,
    h: Math.max(first.y + first.h, last.y + last.h) - y };
}

export function bindMinimap(workspace, preferences, status) {
  const region = document.getElementById("workspace-minimap");
  const toggle = document.getElementById("workspace-minimap-toggle");
  const board = region.querySelector(".minimap-board");
  const desktop = region.querySelector(".minimap-desktop");
  const tiles = region.querySelector(".minimap-tiles");
  const camera = region.querySelector(".minimap-camera");
  const selection = element("div", "minimap-selection");
  selection.setAttribute("aria-hidden", "true");
  selection.hidden = true;
  board.append(selection);
  const nodes = new Map();
  const selectable = new Map();
  let drag, suppressClick = false;
  let mapOpen = false, drawFrame = 0, saving = false;
  let visible = preferences.state.minimap ?? false;

  function drawSelection() {
    if (!drag?.active) return;
    const first = selectable.get(drag.start);
    const last = selectable.get(drag.end);
    if (!first || !last) {
      endSelection();
      return;
    }
    drag.bounds = boundsBetween(first, last);
    place(selection, drag.bounds);
    selection.hidden = false;
  }

  function endSelection(commit = false) {
    if (!drag) return;
    const { start, pointerId, active, bounds } = drag;
    drag = null;
    selection.hidden = true;
    board.removeAttribute("data-selecting");
    if (start.hasPointerCapture(pointerId)) start.releasePointerCapture(pointerId);
    suppressClick = active;
    if (commit && bounds && workspace.navigation.frameArea(bounds))
      workspace.element.focus({ preventScroll: true });
  }

  function moveSelection(event) {
    if (drag?.pointerId !== event.pointerId) return;
    if (!drag.active) {
      if (Math.hypot(event.clientX - drag.x, event.clientY - drag.y) < dragThreshold) return;
      drag.active = true;
      board.dataset.selecting = "";
    }
    const hit = document.elementFromPoint(event.clientX, event.clientY)?.closest(tileSelector);
    if (selectable.has(hit)) drag.end = hit;
    drawSelection();
  }

  board.addEventListener("pointerdown", event => {
    if (drag || !event.isPrimary || event.button !== 0) return;
    suppressClick = false;
    const start = event.target.closest(tileSelector);
    if (!selectable.has(start)) return;
    drag = { start, end: start, pointerId: event.pointerId, x: event.clientX, y: event.clientY, active: false };
    start.setPointerCapture(event.pointerId);
  });
  board.addEventListener("pointermove", moveSelection);
  board.addEventListener("pointerup", event => {
    if (drag?.pointerId !== event.pointerId) return;
    moveSelection(event);
    endSelection(true);
  });
  for (const type of ["pointercancel", "lostpointercapture"]) {
    board.addEventListener(type, event => {
      if (drag?.pointerId === event.pointerId) endSelection();
    });
  }
  board.addEventListener("click", event => {
    if (!suppressClick || !event.detail) return;
    suppressClick = false;
    event.preventDefault();
    event.stopPropagation();
  }, true);
  window.addEventListener("keydown", event => {
    if (!drag || event.key !== "Escape") return;
    event.preventDefault();
    event.stopPropagation();
    endSelection();
  }, true);
  window.addEventListener("blur", () => endSelection());

  function draw() {
    drawFrame = 0;
    if (region.hidden) return;
    const { clientWidth, clientHeight } = workspace.element;
    if (clientWidth && clientHeight) {
      board.style.aspectRatio = `${clientWidth} / ${clientHeight}`;
      board.style.setProperty("--minimap-width", `${Math.min(224, 144 * clientWidth / clientHeight)}px`);
    }

    const { document: layout, focusedPanel } = workspace.getSnapshot();
    const entries = [...workspace.getLayoutRects().values()];
    const stage = entries.find(({ node }) => node.kind === "stage")?.rect;
    selectable.clear();
    desktop.hidden = !stage;
    if (stage) {
      selectable.set(desktop, stage);
      place(desktop, stage);
    }
    const panels = entries.filter(({ node }) => node.kind === "panel")
      .map(({ node, rect }) => ({ panel: node, rect }));
    const floats = [...layout.floating].sort((a, b) => (a.layer === "overlay") - (b.layer === "overlay") || a.z - b.z);
    for (const { panel, rect: { x, y, w, h }, layer } of floats) {
      const base = layer === "stage" ? stage ?? whole : whole;
      const rect = { x: base.x + x * base.w, y: base.y + y * base.h, w: w * base.w, h: h * base.h };
      if (layer === "stage") {
        const left = Math.max(base.x, rect.x);
        const top = Math.max(base.y, rect.y);
        rect.w = Math.min(base.x + base.w, rect.x + rect.w) - left;
        rect.h = Math.min(base.y + base.h, rect.y + rect.h) - top;
        rect.x = left;
        rect.y = top;
      }
      if (rect.w > 0 && rect.h > 0) panels.push({ panel, rect, layer });
    }
    reconcile(tiles, panels, nodes, ({ panel }) => panel.id, () => {
      const button = element("button", "minimap-tile");
      button.type = "button";
      button.addEventListener("click", () => {
        if (button.hasAttribute("data-floating")) workspace.focus(button.dataset.view);
        else workspace.navigation.frame(button.dataset.panel);
      });
      return button;
    }, (button, { panel, rect, layer }) => {
      const view = layout.views[panel.selected];
      const name = workspace.view(panel.selected)?.title ?? view?.title ?? view?.type ?? "panel";
      button.title = button.ariaLabel = `Go to ${name}`;
      button.dataset.panel = panel.id;
      button.dataset.view = panel.selected;
      button.toggleAttribute("data-floating", !!layer);
      if (layer !== "overlay") selectable.set(button, rect);
      button.toggleAttribute("data-focused", focusedPanel === panel.id);
      const hue = [...(view?.type ?? name)].reduce((value, char) => (value * 31 + char.codePointAt(0)) % 360, 0);
      button.style.setProperty("--minimap-panel-color", `hsl(${hue} 52% 56%)`);
      place(button, rect);
    });
    drawSelection();
    place(camera, workspace.navigation.camera);
  }

  function schedule() {
    if (!region.hidden && !drawFrame) drawFrame = requestAnimationFrame(draw);
  }

  function render() {
    region.hidden = mapOpen || !visible;
    if (region.hidden) endSelection();
    toggle.disabled = mapOpen || saving;
    toggle.setAttribute("aria-expanded", String(!region.hidden));
    toggle.title = region.hidden ? "Show workspace minimap" : "Hide workspace minimap";
    schedule();
  }

  toggle.addEventListener("click", async () => {
    visible = !visible;
    saving = preferences.ready;
    render();
    if (!saving) return;
    const saved = await preferences.change({ minimap: visible });
    saving = false;
    if (!saved) status(preferences.error || "Could not save minimap visibility.", true);
    render();
  });
  desktop.addEventListener("click", () => workspace.navigation.frame("stage"));
  region.querySelector(".minimap-fit").addEventListener("click", () => workspace.navigation.overview());
  board.addEventListener("click", event => { if (event.target === board) workspace.navigation.overview(); });
  for (const event of ["change", "focus", "navigate"]) workspace.on(event, schedule);
  workspace.on("camera", rect => { if (!region.hidden) place(camera, rect); });
  new ResizeObserver(schedule).observe(workspace.element);
  render();
  return open => { mapOpen = open; render(); };
}
