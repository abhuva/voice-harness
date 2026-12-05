import { element, reconcile } from "./view.js";

const whole = { x: 0, y: 0, w: 1, h: 1 };

function place(node, { x, y, w, h }) {
  node.style.left = `${100 * x}%`;
  node.style.top = `${100 * y}%`;
  node.style.width = `${100 * w}%`;
  node.style.height = `${100 * h}%`;
}

export function bindMinimap(workspace, preferences, status) {
  const region = document.getElementById("workspace-minimap");
  const toggle = document.getElementById("workspace-minimap-toggle");
  const board = region.querySelector(".minimap-board");
  const desktop = region.querySelector(".minimap-desktop");
  const tiles = region.querySelector(".minimap-tiles");
  const camera = region.querySelector(".minimap-camera");
  const nodes = new Map();
  let mapOpen = false, drawFrame = 0, saving = false;
  let visible = preferences.state.minimap ?? false;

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
    desktop.hidden = !stage;
    if (stage) place(desktop, stage);
    const panels = entries.filter(({ node }) => node.kind === "panel")
      .map(({ node, rect }) => ({ panel: node, rect, floating: false }));
    for (const { panel, rect: { x, y, w, h }, layer } of [...layout.floating].sort((a, b) => a.z - b.z)) {
      const base = layer === "stage" ? stage ?? whole : whole;
      panels.push({ panel, rect: { x: base.x + x * base.w, y: base.y + y * base.h,
        w: w * base.w, h: h * base.h }, floating: true });
    }
    reconcile(tiles, panels, nodes, ({ panel }) => panel.id, () => {
      const button = element("button", "minimap-tile");
      button.type = "button";
      button.addEventListener("click", () => {
        if (button.hasAttribute("data-floating")) workspace.focus(button.dataset.view);
        else workspace.navigation.frame(button.dataset.panel);
      });
      return button;
    }, (button, { panel, rect, floating }) => {
      const view = layout.views[panel.selected];
      const name = workspace.view(panel.selected)?.title ?? view?.title ?? view?.type ?? "panel";
      button.title = button.ariaLabel = `Go to ${name}`;
      button.dataset.panel = panel.id;
      button.dataset.view = panel.selected;
      button.toggleAttribute("data-floating", floating);
      button.toggleAttribute("data-focused", focusedPanel === panel.id);
      const hue = [...(view?.type ?? name)].reduce((value, char) => (value * 31 + char.codePointAt(0)) % 360, 0);
      button.style.setProperty("--minimap-panel-color", `hsl(${hue} 52% 56%)`);
      place(button, rect);
    });
    place(camera, workspace.navigation.camera);
  }

  function schedule() {
    if (!region.hidden && !drawFrame) drawFrame = requestAnimationFrame(draw);
  }

  function render() {
    region.hidden = mapOpen || !visible;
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
