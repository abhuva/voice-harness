import { button, field, status } from "./operator_forms.js";
import { choiceList, element } from "./view.js";
import { paletteFields } from "./workspace_themes.js";

export function monitorPreferences(request, loaded) {
  const events = new EventTarget();
  const ready = loaded.status === "fulfilled";
  let state = ready ? loaded.value : { zoom: "stepped", quick: ["dark", "light"], colors: {}, theme: "dark" };
  let pending = false;
  let error = ready ? "" : "Could not load Monitor settings. Reopen Monitor to try again.";
  const changed = () => events.dispatchEvent(new Event("change"));
  return {
    ready,
    get state() { return state; },
    get pending() { return pending; },
    get error() { return error; },
    subscribe(listener, signal) { events.addEventListener("change", listener, { signal }); },
    async change(patch) {
      if (!ready || pending) return false;
      pending = true;
      error = "";
      changed();
      try {
        state = await request("/api/ui-settings", patch, true);
        return true;
      } catch (failure) {
        error = failure.message || "Could not save Monitor settings.";
        return false;
      } finally {
        pending = false;
        changed();
      }
    },
  };
}

function localPanel(title, icon, mount) {
  return {
    title, icon, singleton: true,
    minSize: { width: 300, height: 180 },
    mount(root) {
      const panel = element("section", "view-body ui-panel");
      root.classList.add("monitor-view");
      root.append(panel);
      const lifetime = new AbortController();
      mount(panel, lifetime.signal);
      return () => lifetime.abort();
    },
  };
}

function preferenceStatus(message, preferences, confirmation) {
  message.textContent = preferences.pending ? "Saving…" : preferences.error || confirmation;
  if (preferences.error) message.dataset.kind = "error";
  else delete message.dataset.kind;
}

export function monitorUiPanels(preferences, themes) {
  return {
    monitorSettings: localPanel("Monitor Settings", "⚙", (root, signal) => {
      const zoom = field(root, "Workspace Map zoom", "select", { id: "workspace-zoom-mode" });
      choiceList(zoom, [["stepped", "Stepped"], ["direct", "Direct"]], preferences.state.zoom);
      root.append(element("p", "muted", "Stepped keeps the full-size tile as a stop. Zoom in again to enter."),
        element("p", "muted", "Direct enters when the tile fills the map and returns to a wider view."));
      const message = status(root);
      const render = () => {
        if (!preferences.pending) zoom.value = preferences.state.zoom;
        zoom.disabled = !preferences.ready || preferences.pending;
        preferenceStatus(message, preferences, "");
      };
      zoom.addEventListener("change", async () => {
        if (await preferences.change({ zoom: zoom.value }))
          preferenceStatus(message, preferences, "Zoom setting saved.");
      });
      preferences.subscribe(render, signal);
      render();
    }),

    colorThemes: localPanel("Color Themes", "◐", (root, signal) => {
      const picker = element("div", "theme-picker");
      picker.setAttribute("role", "group");
      picker.setAttribute("aria-label", "Theme presets");
      root.append(picker);
      const actions = element("div", "theme-actions");
      const controls = element("div", "theme-controls");
      root.append(actions, controls);
      const quick = field(controls, "Include in the top-bar theme cycle", "checkbox");
      const order = element("p", "muted");
      controls.append(order);
      const message = status(root);
      const inputs = new Map(), cards = new Map();
      let selected = themes.current;
      let draft = themes.overrides(selected);

      for (const [id, palette] of Object.entries(themes.palettes)) {
        const card = button(picker, palette.name, () => {
          if (selected === id) return;
          select(id);
          preview();
        });
        const samples = element("span", "theme-samples");
        samples.setAttribute("aria-hidden", "true");
        const colors = ["page", "surface", "mint"].map(() => element("i"));
        samples.append(...colors);
        card.prepend(samples);
        cards.set(id, { card, colors });
      }

      const apply = button(actions, "Apply theme", async () => {
        if (await themes.use(selected, edited() ? draft : undefined) && !signal.aborted)
          preferenceStatus(message, preferences, "Theme applied.");
      }, true);
      const cancel = button(actions, "Cancel preview", () => select(themes.current));
      const reset = button(actions, "Reset colors", () => {
        draft = {};
        preview();
      });

      for (const [section, fields] of Object.entries(paletteFields)) {
        const details = element("details", "theme-section");
        const grid = element("div", "theme-colors");
        details.append(element("summary", "", section), grid);
        root.append(details);
        for (const [key, title] of Object.entries(fields)) {
          const color = field(grid, title, "color");
          inputs.set(key, color);
          color.addEventListener("input", () => {
            const value = color.value;
            draft = { ...draft };
            if (value === themes.defaultColors(selected)[key]) delete draft[key];
            else draft[key] = value;
            preview();
          });
        }
      }

      function edited() {
        const saved = themes.overrides(selected);
        return Array.from(inputs.keys()).some(key => draft[key] !== saved[key]);
      }

      function render() {
        const available = preferences.ready && !preferences.pending;
        const defaults = themes.defaultColors(selected);
        for (const [id, { card, colors }] of cards) {
          const base = themes.defaultColors(id);
          const values = id === selected ? draft : themes.overrides(id);
          card.setAttribute("aria-pressed", String(selected === id));
          card.disabled = preferences.pending;
          ["page", "surface", "mint"].forEach((key, index) => {
            colors[index].style.background = values[key] ?? base[key];
          });
        }
        for (const [key, input] of inputs) {
          const value = draft[key] ?? defaults[key];
          if (input.value !== value) input.value = value;
          input.disabled = !available;
        }
        if (!preferences.pending) quick.checked = preferences.state.quick.includes(selected);
        quick.disabled = !available;
        const names = preferences.state.quick.filter(id => Object.hasOwn(themes.palettes, id))
          .map(id => themes.palettes[id].name);
        order.textContent = names.length ? `Cycle order: ${names.join(" → ")}` : "Theme cycle is empty.";
        const changed = edited();
        apply.disabled = !available || (!changed && selected === themes.current);
        cancel.disabled = preferences.pending || (!changed && selected === themes.current);
        reset.disabled = !available || !Object.keys(draft).length;
        preferenceStatus(message, preferences, "");
      }

      function select(id) {
        selected = id;
        draft = themes.overrides(id);
        themes.cancel(signal);
        render();
      }

      function preview() {
        themes.preview(selected, draft, signal);
        render();
      }

      quick.addEventListener("change", async () => {
        if (await preferences.change({ theme: selected, quick: quick.checked }))
          preferenceStatus(message, preferences, "Theme cycle saved.");
      });
      preferences.subscribe(render, signal);
      themes.subscribe(() => select(themes.current), signal);
      signal.addEventListener("abort", () => themes.cancel(signal));
      render();
    }),
  };
}
