import { createDocument, createWorkspace, layout as L } from "./vendor/trellis.js";
import { element, viewType } from "./view.js";
import { nodes } from "./nodes.js";
import { timeline, log } from "./activity.js";
import { diagnostics } from "./diagnostics.js";
import { routing, settings } from "./configuration.js";

const specs = { nodes, timeline, log, diagnostics, routing, settings };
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

class MonitorStore {
  state = { snapshot: null, connected: false, saving: false };
  listeners = new Set();
  reading = false;
  revision = 0;
  timer = 0;

  subscribe(fn) {
    this.listeners.add(fn);
    return () => this.listeners.delete(fn);
  }

  update(change) {
    this.state = { ...this.state, ...change };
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
      const { snapshot } = await request("/api/state");
      if (revision !== this.revision) return;
      if (snapshot) {
        this.update({ snapshot, connected: true });
        setStatus("Connected", true);
      } else {
        this.update({ connected: false });
        setStatus("Waiting for runtime observations");
      }
    } catch (error) {
      if (revision !== this.revision) return;
      this.update({ connected: false });
      setStatus(error instanceof TypeError ? "Workspace connection lost" : error.message);
    } finally {
      this.reading = false;
      this.timer = setTimeout(() => this.refresh(), document.hidden ? 15000 : 1000);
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
}

function setStatus(message, connected = false) {
  status.dataset.live = String(connected);
  if (statusText.textContent !== message) statusText.textContent = message;
}

function layoutPersistence(workspace, saved) {
  let writing = false;
  let latest = saved ? JSON.stringify(saved) : "";
  let pending;
  async function persist() {
    const current = workspace.getDocument();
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
  workspace.on("change", persist);
  workspace.on("navigate", persist);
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
  const types = Object.fromEntries(Object.entries(specs).map(([id, spec]) => [id, viewType(spec, store)]));
  const view = id => L.view(id, { id });
  const initial = createDocument(L.row([
    L.column([L.panel(view("nodes")), L.panel(view("timeline"))], [0.43, 0.57]),
    L.panel({ id: "details-group" }, view("log")),
  ], [0.67, 0.33]), { version: 1 });
  const options = { types, theme: "dark", navigation: "free", defaultLayout: initial };
  const host = document.getElementById("workspace");
  let workspace;
  if (saved?.version === 1 && saved?.schema === 1) {
    try {
      workspace = createWorkspace(host, { ...options, document: saved });
    } catch {
      saved = null;
      host.replaceChildren();
    }
  }
  workspace ??= createWorkspace(host, options);
  layoutPersistence(workspace, saved);
  const launchers = document.getElementById("launchers");
  for (const [id, spec] of Object.entries(specs)) {
    const button = element("button", "launcher");
    button.type = "button";
    const icon = element("span", "launcher-icon", spec.icon);
    icon.setAttribute("aria-hidden", "true");
    button.append(icon, document.createTextNode(spec.title));
    button.addEventListener("click", () => {
      const existing = workspace.views({ type: id })[0];
      if (existing?.placement === "hidden") workspace.restore(existing.panelId);
      const tabTarget = ["diagnostics", "routing", "settings"].includes(id)
        ? workspace.views().find(info => info.panelId === "details-group" && info.placement !== "hidden")
        : null;
      workspace.open(id, { id, from: button, ...(tabTarget ? { placement: { into: tabTarget.panelId } } : {}) });
    });
    launchers.append(button);
  }
  document.getElementById("overview").addEventListener("click", () => workspace.navigation.overview());
  document.getElementById("reset").addEventListener("click", () => workspace.reset());
  document.addEventListener("visibilitychange", () => store.refresh());
  store.refresh();
}

start().catch(() => setStatus("Could not open the Monitor workspace"));
