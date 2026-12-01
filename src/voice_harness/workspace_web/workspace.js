import { createDocument, createWorkspace, layout as L } from "./vendor/trellis.js";
import { viewType } from "./view.js";
import { nodes } from "./nodes.js";
import { timeline, log } from "./activity.js";
import { diagnostics } from "./diagnostics.js";
import { routing, settings } from "./configuration.js";
import { workspaceControls } from "./workspace_controls.js";
import { GROUP_TYPE, migrateGroups } from "./workspace_layout.js";
import { workspaceGroups } from "./workspace_groups.js";
import { host } from "./host.js";
import { sst, tts, cloning } from "./voice.js";
import { sessions } from "./sessions.js";
import { localModel } from "./local_model.js";
import { cloudModel } from "./cloud_model.js";
import { jevos, hermesChat, hermesSettings } from "./operator_panels.js";

const specs = { host, nodes, timeline, log, diagnostics, routing, settings, sst, tts, cloning,
  jevos, hermesChat, hermesSettings, sessions, localModel, cloudModel };
const panelInputs = {
  host: state => [state.host, state.hostPending],
  nodes: state => [state.snapshot?.nodes, state.snapshot?.presence, state.snapshot?.inventory_error],
  timeline: state => [state.snapshot?.activity, state.snapshot?.at],
  log: state => [state.snapshot?.activity, state.snapshot?.at],
  diagnostics: state => [state.snapshot?.diagnostics],
  routing: state => [state.snapshot?.routing, state.connected, state.saving],
  settings: state => [state.snapshot?.phone, state.connected, state.saving],
  sessions: state => [state.operator?.session, state.operator?.sessions, state.operator?.models,
    state.operator?.prompts, state.operator?.playback, state.operator?.decision.enabled, state.operatorPending, state.saving],
  localModel: state => [state.operator?.completion, state.operator?.models, state.operator?.session.controls.busy,
    state.operator?.session.operation.stage, state.operatorPending, state.saving],
  cloudModel: state => [state.operator?.models, state.operator?.cloud_defaults, state.operator?.session.controls.busy,
    state.operatorPending, state.saving],
  jevos: state => [state.operator?.decision, state.operator?.session.controls.busy, state.operatorPending, state.saving],
  hermesChat: state => [state.operator?.hermes, state.operatorPending],
  hermesSettings: state => [state.operator?.hermes, state.operatorPending],
};
const voiceInputs = state => [state.snapshot?.voice, state.connected, state.saving];
const status = document.getElementById("connection");
const statusText = status.querySelector("span");
const launchToken = location.hash.slice(1);
let token = sessionStorage.getItem("monitor-session");
if (/^[\w-]{43}$/.test(launchToken)) {
  token = launchToken;
  sessionStorage.setItem("monitor-session", token);
}
if (location.hash) history.replaceState(null, "", "/");

async function request(path, data, keepalive = false) {
  const headers = { Authorization: `Bearer ${token ?? ""}` };
  const options = { headers, cache: "no-store", keepalive };
  if (data !== undefined) {
    headers["Content-Type"] = "application/json";
    options.method = "PUT";
    options.body = JSON.stringify(data);
  }
  const response = await fetch(path, options);
  const result = await response.json();
  if (!response.ok) throw new Error(result.error);
  return result;
}

function retainUnchanged(previous, next) {
  if (!previous || !next) return next;
  const entries = Object.entries(next).map(([key, value]) => {
    const before = previous[key];
    return [key, typeof value === "object" && JSON.stringify(before) === JSON.stringify(value) ? before : value];
  });
  if (entries.length === Object.keys(previous).length && entries.every(([key, value]) => value === previous[key]))
    return previous;
  return Object.fromEntries(entries);
}

class MonitorStore {
  state = { snapshot: null, connected: false, saving: false, host: null, hostPending: false,
    operator: null, operatorPending: false };
  listeners = new Set();
  reading = false;
  revision = 0;
  timer = 0;
  operatorFailures = 0;

  subscribe(fn) {
    this.listeners.add(fn);
    return () => this.listeners.delete(fn);
  }

  update(change) {
    const next = Object.fromEntries(Object.entries(change).map(([key, value]) =>
      [key, typeof value === "object" ? retainUnchanged(this.state[key], value) : value]));
    if (Object.entries(next).every(([key, value]) => this.state[key] === value)) return;
    this.state = { ...this.state, ...next };
    for (const fn of this.listeners) {
      try {
        fn();
      } catch (error) {
        console.error("Could not update a Monitor view.", error);
      }
    }
  }

  async refresh() {
    clearTimeout(this.timer);
    if (this.reading || this.state.saving) return;
    this.reading = true;
    const revision = this.revision;
    try {
      const [observations, lifecycle, operator] = await Promise.allSettled([
        request("/api/state"), request("/api/host"), request("/api/operator"),
      ]);
      if (revision !== this.revision) return;
      const snapshot = observations.value?.snapshot;
      const host = lifecycle.value?.host;
      const change = { connected: Boolean(snapshot) };
      if (host && !this.state.hostPending) change.host = host;
      if (operator.status === "fulfilled") {
        this.operatorFailures = 0;
        change.operator = operator.value.snapshot;
      } else if (++this.operatorFailures >= 2 || ["stopped", "failed"].includes(host?.state)) {
        change.operator = null;
      }
      if (snapshot) {
        change.snapshot = snapshot;
        setStatus("Connected", true);
      } else if (observations.status === "fulfilled") {
        setStatus("Waiting for runtime observations");
      } else {
        const error = observations.reason;
        setStatus(error instanceof TypeError ? "Workspace connection lost" : error.message);
      }
      this.update(change);
    } finally {
      this.reading = false;
      const live = this.state.operator?.session?.controls.busy || this.state.operator?.hermes?.run_id;
      this.timer = setTimeout(() => this.refresh(), document.hidden ? 15000 : live ? 400 : 1000);
    }
  }

  async hostCommand(command) {
    if (this.state.hostPending) return;
    this.revision++;
    this.update({ hostPending: true, host: { ...this.state.host, state: command === "start" ? "starting" : "stopping" } });
    try {
      const { host } = await request("/api/host", command);
      this.update({ host });
    } finally {
      this.update({ hostPending: false });
      this.refresh();
    }
  }

  async save(path, data) {
    if (!this.state.connected || this.state.saving) throw new Error("Wait for the local harness.");
    this.revision++;
    this.update({ saving: true });
    try {
      const { snapshot } = await request(path, data);
      if (snapshot) this.update({ snapshot });
    } finally {
      this.update({ saving: false });
      this.refresh();
    }
  }

  async operatorCommand(command, data) {
    if (!this.state.operator || this.state.operatorPending || this.state.saving)
      throw new Error("Wait for the local harness.");
    this.revision++;
    this.update({ operatorPending: true });
    try {
      const { snapshot } = await request("/api/operator/" + command, data);
      return snapshot;
    } finally {
      this.update({ operatorPending: false });
      this.refresh();
    }
  }

  promptFile() {
    return request("/api/prompt-file");
  }
}

function setStatus(message, connected = false) {
  if (status.dataset.live !== String(connected)) status.dataset.live = String(connected);
  if (statusText.textContent !== message) statusText.textContent = message;
}

function layoutPersistence(workspace, saved, theme, groups) {
  let writing = false;
  let latest = saved ? JSON.stringify(saved) : "";
  let pending;
  async function persist() {
    const current = { ...workspace.getDocument(), monitorTheme: theme.value, monitorGroups: groups.serialize() };
    const serialized = JSON.stringify(current);
    if (serialized !== latest) {
      latest = serialized;
      pending = current;
    }
    if (writing || !pending) return;
    writing = true;
    try {
      while (pending) {
        const next = pending;
        pending = null;
        await request("/api/layout", next, true);
      }
      status.removeAttribute("title");
    } catch {
      latest = "";
      status.title = "Could not save the workspace layout";
    } finally {
      writing = false;
    }
  }
  return persist;
}

async function start() {
  if (!token) {
    setStatus("Open Monitor from the launcher to connect");
    return;
  }
  let saved;
  try {
    ({ layout: saved } = await request("/api/layout"));
  } catch {
    // The workspace can open with its default arrangement.
  }
  const store = new MonitorStore();
  const types = Object.fromEntries(Object.entries(specs).map(([id, spec]) =>
    [id, viewType(spec, store, panelInputs[id] ?? voiceInputs)]));
  const view = id => L.view(id, { id });
  const initial = createDocument(L.row([
    L.column([L.panel(view("host")), L.panel(view("nodes")), L.panel(view("timeline"))], [0.23, 0.36, 0.41]),
    L.column([L.panel(view("sessions")), L.panel({ id: "details-group" }, view("log"))], [0.72, 0.28]),
  ], [0.67, 0.33]), { version: 1 });
  const theme = document.getElementById("theme");
  theme.value = saved?.monitorTheme === "light" ? "light" : "dark";
  document.documentElement.dataset.theme = theme.value;
  const restored = saved?.version === 1 && saved?.schema === 1 ? migrateGroups(saved) : null;
  const groups = workspaceGroups(types, restored?.monitorGroups, theme.value);
  const options = { types: { ...types, [GROUP_TYPE]: groups.type }, theme: theme.value,
    navigation: "free", defaultLayout: initial };
  const host = document.getElementById("workspace");
  let workspace;
  if (restored) {
    try {
      workspace = createWorkspace(host, { ...options, document: restored });
    } catch {
      saved = null;
      host.replaceChildren();
    }
  }
  workspace ??= createWorkspace(host, options);
  const persist = layoutPersistence(workspace, saved, theme, groups);
  let queued = false;
  function saveLayout() {
    if (queued) return;
    queued = true;
    queueMicrotask(() => {
      queued = false;
      persist();
    });
  }
  groups.attach(workspace, saveLayout);
  workspace.on("change", saveLayout);
  workspace.on("navigate", saveLayout);
  if (!groups.windows().some(view => view.type === "host"))
    workspace.open("host", { id: "host", placement: "side", focus: false });
  theme.addEventListener("change", () => {
    document.documentElement.dataset.theme = theme.value;
    workspace.update({ theme: theme.value });
    groups.setTheme(theme.value);
    saveLayout();
  });
  theme.disabled = false;
  store.openPanel = workspaceControls(workspace, specs, groups);
  document.addEventListener("visibilitychange", () => store.refresh());
  store.refresh();
}

start().catch(() => setStatus("Could not open the Monitor workspace"));
