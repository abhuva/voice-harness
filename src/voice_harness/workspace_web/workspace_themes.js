export const palettes = {
  dark: { name: "Dark", scheme: "dark" },
  light: { name: "Light", scheme: "light" },
  midnight: { name: "Midnight", scheme: "dark" },
  slate: { name: "Slate", scheme: "dark" },
  forest: { name: "Forest", scheme: "dark" },
  ember: { name: "Ember", scheme: "dark" },
  lavender: { name: "Lavender", scheme: "light" },
  sand: { name: "Sand", scheme: "light" },
  contrast: { name: "High Contrast", scheme: "dark" },
};

export const paletteFields = {
  "Surfaces": {
    page: "Canvas", "surface-tint": "Canvas tint", surface: "Panels", raised: "Controls",
    masthead: "Top bar and sidebar", line: "Borders",
  },
  "Text and accents": {
    ink: "Text", muted: "Secondary text", mint: "Accent and focus", "mint-fill": "Primary buttons",
    "mint-ink": "Primary button text", "brand-surface": "Logo background", "brand-line": "Logo border",
  },
  "Status and activity": {
    good: "Online and success", danger: "Errors and offline", amber: "Warnings and waiting", blue: "Information",
    lavender: "Activity highlight", "phase-ink": "Activity label text", "good-surface": "Success background",
    "good-line": "Success border", "warn-surface": "Warning background", "warn-line": "Warning border",
  },
};

const tokens = Object.values(paletteFields).flatMap(Object.keys);
const normalized = id => Object.hasOwn(palettes, id) ? id : "dark";

export function workspaceThemes(preferences) {
  const root = document.documentElement;
  const button = document.getElementById("theme");
  const feedback = document.getElementById("theme-error");
  const defaults = new Map();
  const events = new EventTarget();
  const current = () => normalized(preferences.state.theme);
  let preview;
  let mapOpen = false;
  let scheme, onScheme;

  function defaultColors(id) {
    if (!defaults.has(id)) {
      const probe = document.createElement("span");
      probe.hidden = true;
      probe.className = "palette-probe";
      probe.dataset.theme = id;
      probe.dataset.scheme = palettes[id].scheme;
      document.body.append(probe);
      const style = getComputedStyle(probe);
      defaults.set(id, Object.fromEntries(tokens.map(key => [key, style.getPropertyValue("--" + key).trim()])));
      probe.remove();
    }
    return defaults.get(id);
  }

  function overrides(id) {
    const saved = preferences.state.colors[id] ?? {};
    return Object.fromEntries(tokens.filter(key => Object.hasOwn(saved, key)).map(key => [key, saved[key]]));
  }

  function nextTheme() {
    const active = current();
    const order = preferences.state.quick.filter(id => Object.hasOwn(palettes, id));
    if (!order.length) return undefined;
    const next = order[(order.indexOf(active) + 1) % order.length];
    return next === active ? undefined : next;
  }

  function render() {
    const id = preview?.id ?? current();
    const colors = preview?.colors ?? overrides(id);
    for (const key of tokens) {
      if (Object.hasOwn(colors, key)) root.style.setProperty("--" + key, colors[key]);
      else root.style.removeProperty("--" + key);
    }
    root.dataset.theme = id;
    root.dataset.scheme = palettes[id].scheme;
    if (scheme !== root.dataset.scheme) {
      scheme = root.dataset.scheme;
      onScheme?.(scheme);
    }
    const next = nextTheme();
    button.textContent = palettes[id].name;
    button.setAttribute("aria-label", `Cycle color theme (current: ${palettes[id].name})`);
    button.title = !preferences.ready ? preferences.error :
      next ? `Next theme: ${palettes[next].name}` : "Choose themes for cycling in Color Themes";
    button.disabled = mapOpen || !preferences.ready || preferences.pending || !next;
  }

  async function use(id, colors) {
    feedback.hidden = true;
    const patch = colors === undefined ? { theme: id } : { theme: id, colors };
    if (!await preferences.change(patch)) return false;
    preview = undefined;
    render();
    events.dispatchEvent(new Event("change"));
    return true;
  }

  button.addEventListener("click", async () => {
    const next = nextTheme();
    if (next && !await use(next)) {
      feedback.textContent = preferences.error || "Could not apply the theme.";
      feedback.hidden = false;
    }
  });
  preferences.subscribe(render);
  render();
  return {
    palettes, defaultColors, overrides, use,
    get current() { return current(); },
    get scheme() { return scheme; },
    bindTheme(applyScheme) { onScheme = applyScheme; },
    setMapOpen(value) { mapOpen = value; render(); },
    subscribe(listener, signal) { events.addEventListener("change", listener, { signal }); },
    preview(id, colors, owner) {
      preview = { id, colors, owner };
      render();
    },
    cancel(owner) {
      if (preview?.owner !== owner) return;
      preview = undefined;
      render();
    },
  };
}
