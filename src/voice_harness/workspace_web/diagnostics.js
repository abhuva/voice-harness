import { element, memory, percent, seconds, summary, table } from "./view.js";

const modules = [
  "Harness / job scheduler", "Call orchestrator", "Microphone / speech detection", "Speech recognition",
  "Kindroid connector", "Speech synthesis", "Audio playback", "Decision workflow", "Jevos scorer",
];
const capabilities = { stt: "Speech recognition", tts: "Speech synthesis", decision: "Decision scoring" };
const recognizers = {
  multilingual: "Parakeet multilingual", german: "German Conformer", "fluid-speech-pro": "Fluid Speech Pro",
};

function modelName(item) {
  if (item.kind === "stt") return recognizers[item.model] ?? item.model;
  if (item.kind === "tts") return item.model === "silencio2" ? "Silencio-2 English" :
    `Pocket TTS ${item.model.toUpperCase()} REFL`;
  return item.kind === "decision" ? "Jevos v5" : item.model;
}

function render(name, data) {
  if (name === "Modules") {
    const active = new Set([modules[0], ...data.modules]);
    return table(["Module", "State"], [...new Set([...modules, ...active])].map(module =>
      [module, element("span", `badge ${active.has(module) ? "good" : ""}`, active.has(module) ? "Online" : "Idle")]));
  }
  if (name === "Models") {
    const models = data.models.map(item => {
      const observed = data.usage[item.id] ?? {};
      const accelerated = ["cuda", "vulkan"].includes(item.backend);
      return [
        capabilities[item.kind] ?? item.kind,
        `${modelName(item)} · ${item.backend.toUpperCase()}`,
        item.state,
        memory(observed.rss ?? item.memory),
        item.kind === "stt" && item.id && !item.pid ? "Shared" : percent(observed.cpu_pct),
        accelerated ? percent(observed.gpu_pct) : "0.0%",
        accelerated ? memory(observed.vram) : "0 MiB",
      ];
    });
    const measured = element("p", "muted",
      `Last cold STT load ${seconds(data.load_seconds)} · memory released at idle ${memory(data.released_bytes)}`);
    const list = element("div");
    list.append(measured, table(["Capability", "Model and device", "State", "RAM", "CPU", "GPU", "VRAM"], models));
    if (!models.length) list.append(element("p", "empty", "No loaded local models."));
    return list;
  }
  if (name === "Jobs") {
    if (!data.jobs) return element("p", "notice", "Job history is temporarily unavailable.");
    return table(["Capability", "State", "Owner", "Job", "Turn"], data.jobs.map(([id, capability, status, owner, turn]) =>
      [capability, status, owner, id.slice(0, 8), turn?.slice(0, 8)]));
  }
  return table(["Started", "Speech → STT", "Send → reply", "Text → audio", "Turn"],
    data.turns.map(([start, times, turn]) => [start, ...times.map(value => seconds(value, 3)), turn.slice(0, 8)]));
}

export const diagnostics = {
  title: "Diagnostics",
  icon: "⌁",
  fullWidth: 300,
  indicator: () => "",
  compact(root, snapshot) {
    const data = snapshot.diagnostics;
    summary(root, "Diagnostics", [
      ["Modules active", String(data.modules.length)],
      ["Loaded models", String(data.models.length)],
      ["Recent jobs", data.jobs ? String(data.jobs.length) : "Unavailable"],
    ]);
  },
  mount(root) {
    const hardware = element("p", "hardware-summary", "Waiting for host diagnostics.");
    const nav = element("div", "segmented");
    nav.setAttribute("role", "group");
    nav.setAttribute("aria-label", "Diagnostic tables");
    const display = element("div", "table-scroll");
    root.append(hardware, nav, display);
    let active = "Models";
    let data;
    let rendered;
    function update() {
      if (!data) return;
      if (hardware.textContent !== data.hardware) hardware.textContent = data.hardware;
      for (const button of nav.children) button.setAttribute("aria-pressed", String(button.textContent === active));
      const key = JSON.stringify([active, data[active === "Call timings" ? "turns" : active.toLowerCase()],
        active === "Models" ? [data.usage, data.load_seconds, data.released_bytes] : null]);
      if (rendered !== key) {
        rendered = key;
        display.replaceChildren(render(active, data));
      }
    }
    for (const name of ["Models", "Modules", "Jobs", "Call timings"]) {
      const button = element("button", "", name);
      button.type = "button";
      button.addEventListener("click", () => { active = name; update(); });
      nav.append(button);
    }
    return snapshot => { data = snapshot.diagnostics; update(); };
  },
};
