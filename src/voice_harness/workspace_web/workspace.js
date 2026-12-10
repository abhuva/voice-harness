import { createDocument, createWorkspace, emptyDocument, layout as L, layoutRects, sanitize } from "./vendor/trellis.js";
import { viewType } from "./view.js";
import { nodes } from "./nodes.js";
import { timeline, log } from "./activity.js";
import { diagnostics } from "./diagnostics.js";
import { processPanel } from "./processes.js";
import { routing, settings } from "./configuration.js";
import { workspaceControls, zoomablePanels } from "./workspace_controls.js";
import { bindDock, bindSidebar, navigationClient } from "./workspace_navigation.js";
import { workspaceWallpaper } from "./workspace_desktop.js";
import { workspaceImages } from "./workspace_images.js";
import { bindMinimap } from "./workspace_minimap.js";
import { navigationPanel } from "./navigation_panels.js";
import { workspaceMap } from "./workspace_map.js";
import { workspaceSwitcher } from "./workspace_switcher.js";
import { desktopLayout, GROUP_TYPE, migrateGroups } from "./workspace_layout.js";
import { workspaceGroups } from "./workspace_groups.js";
import { workspaceThemes } from "./workspace_themes.js";
import { monitorPreferences, monitorUiPanels } from "./workspace_ui.js";
import { codexPanel } from "./codex_panel.js";
import { codexManager } from "./codex_manager.js";
import { agentSkills } from "./agent_skills.js";
import { fileExplorer } from "./file_explorer.js";
import { codeGraphPanel } from "./code_graph.js";
import { basesPanel } from "./bases.js";
import { supernotePanel } from "./supernote.js";
import { ocrPanel } from "./ocr.js";
import { webViewer } from "./web_viewer.js";
import { musicPlayer } from "./music_player.js";
import { FILE_EDITOR, fileEditors } from "./file_editor.js";
import { tasksPanel } from "./tasks.js";
import { hannahTasksPanel } from "./hannah_tasks.js";
import { taskSettings } from "./task_settings.js";
import { bindHostControl, showConnectionError } from "./host.js";
import { sst, tts, cloning } from "./voice.js";
import { sessions } from "./sessions.js";
import { dbMeters, soundControl } from "./session_audio.js";
import { profile } from "./session_profile.js";
import { localModel } from "./local_model.js";
import { cloudModel } from "./cloud_model.js";
import { jevos, hermesChat, hermesSettings } from "./operator_panels.js";

const panelInputs = {
  nodes: state => [state.snapshot?.nodes, state.snapshot?.presence, state.snapshot?.inventory_error],
  timeline: state => [state.snapshot?.activity, state.snapshot?.at],
  log: state => [state.snapshot?.activity, state.snapshot?.at],
  diagnostics: state => [state.snapshot?.diagnostics],
  routing: state => [state.snapshot?.routing, state.connected, state.saving],
  settings: state => [state.snapshot?.phone, state.connected, state.saving],
  sessions: state => {
    const session = state.operator?.session;
    return [session?.id, session?.title, session?.label, session?.provider, session?.model_id, session?.prompt_id,
      session?.controls, session?.page, session?.operation, session?.startup_error, state.operatorPending, state.saving];
  },
  dbMeters: state => [state.operator?.session.mic, state.operator?.session.speaker, state.operator?.session.controls.busy],
  profile: state => {
    const session = state.operator?.session;
    return [session?.id, session?.title, session?.model_id, session?.prompt_id, session?.label, session?.provider,
      session?.controls.busy, state.operator?.sessions, state.operator?.models, state.operator?.prompts,
      state.operatorPending, state.saving];
  },
  soundControl: state => [state.operator?.playback, state.operator?.session.controls.busy, state.operatorPending, state.saving],
  localModel: state => [state.operator?.completion, state.operator?.models, state.operator?.session.controls.busy,
    state.operator?.session.operation.stage, state.operatorPending, state.saving],
  cloudModel: state => [state.operator?.models, state.operator?.cloud_defaults, state.operator?.session.controls.busy,
    state.operatorPending, state.saving],
  jevos: state => [state.operator?.decision, state.operator?.session.controls.busy, state.operatorPending, state.saving],
  hermesChat: state => [state.operator?.hermes, state.operatorPending],
  hermesSettings: state => [state.operator?.hermes, state.operatorPending],
};
const voiceInputs = state => [state.snapshot?.voice, state.connected, state.saving];
const launchToken = location.hash.slice(1);
let token = sessionStorage.getItem("monitor-session");
if (/^[\w-]{43}$/.test(launchToken)) {
  token = launchToken;
  sessionStorage.setItem("monitor-session", token);
}
if (location.hash) history.replaceState(null, "", "/");

document.getElementById("workspace-fullscreen").addEventListener("click", () =>
  window.open("/native/window/fullscreen", "_blank"));

async function request(path, data, keepalive = false, signal) {
  const headers = { Authorization: `Bearer ${token ?? ""}` };
  const options = { headers, cache: "no-store", keepalive, signal };
  if (data !== undefined) {
    headers["Content-Type"] = "application/json";
    options.method = "PUT";
    options.body = JSON.stringify(data);
  }
  const response = await fetch(path, options);
  const result = await response.json();
  if (!response.ok) throw Object.assign(new Error(result.error), { status: response.status, code: result.code });
  return result;
}

async function codexStream(path, signal, receive) {
  const response = await fetch(path, { signal, cache: "no-store",
    headers: { Authorization: `Bearer ${token ?? ""}` } });
  if (!response.ok) {
    const result = await response.json();
    throw Object.assign(new Error(result.error), { status: response.status });
  }
  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = "";
  try {
    for (let part; !(part = await reader.read()).done;) {
      buffer += part.value;
      let end;
      while ((end = buffer.indexOf("\n")) >= 0) {
        const line = buffer.slice(0, end);
        buffer = buffer.slice(end + 1);
        if (line) receive(JSON.parse(line));
      }
    }
  } finally {
    await reader.cancel();
  }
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
    connectionMessage: "Checking the local harness.", operator: null, operatorPending: false };
  listeners = new Set();
  reading = false;
  revision = 0;
  timer = 0;
  operatorFailures = 0;
  catalog = { sessions: [], models: {}, prompts: {} };
  catalogRevision = null;
  catalogReading = null;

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
      const host = lifecycle.value?.host ?? snapshot?.host ?? null;
      const change = { connected: Boolean(snapshot) };
      if (!this.state.hostPending) change.host = host;
      if (operator.status === "fulfilled") {
        this.operatorFailures = 0;
        const operatorSnapshot = operator.value.snapshot;
        change.operator = operatorSnapshot?.catalog_revision ? { ...operatorSnapshot, ...this.catalog } : operatorSnapshot;
      } else if (++this.operatorFailures >= 2 || ["stopped", "failed"].includes(host?.state)) {
        change.operator = null;
      }
      if (snapshot) {
        change.snapshot = snapshot;
        change.connectionMessage = "Connected to the local harness.";
      } else if (observations.status === "fulfilled") {
        change.connectionMessage = "Waiting for runtime observations.";
      } else {
        const error = observations.reason;
        change.connectionMessage = error instanceof TypeError ? "Workspace connection lost." : error.message;
      }
      this.update(change);
      const catalogRevision = this.state.operator?.catalog_revision;
      if (catalogRevision && catalogRevision !== this.catalogRevision && !this.catalogReading)
        void this.refreshCatalog(catalogRevision);
    } finally {
      this.reading = false;
      const live = this.state.operator?.session?.controls.busy || this.state.operator?.hermes?.run_id;
      this.timer = setTimeout(() => this.refresh(), document.hidden ? 15000 : live ? 400 : 1000);
    }
  }

  async refreshCatalog(revision) {
    this.catalogReading = revision;
    try {
      const kinds = ["sessions", "models", "prompts"];
      const collections = await Promise.all(kinds.map(async kind => {
        const items = [];
        let offset = 0;
        while (offset !== null && this.catalogReading === revision && this.state.operator?.catalog_revision === revision) {
          const { snapshot } = await request("/api/operator/operator_catalog", { kind, offset, revision });
          items.push(...snapshot.items);
          offset = snapshot.next;
        }
        return kind === "sessions" ? items : Object.fromEntries(items);
      }));
      if (this.state.operator?.catalog_revision !== revision) return;
      this.catalog = Object.fromEntries(kinds.map((kind, index) => [kind, collections[index]]));
      this.catalogRevision = revision;
      this.update({ operator: { ...this.state.operator, ...this.catalog } });
    } catch (error) {
      if (error.status !== 409) console.error("Could not read the Monitor session catalog.", error);
    } finally {
      this.catalogReading = null;
    }
  }

  async hostCommand(command) {
    if (this.state.hostPending) return;
    const previous = this.state.host;
    this.revision++;
    this.update({ hostPending: true, host: { state: command === "start" ? "starting" : "stopping" } });
    try {
      const { host } = await request("/api/host", command);
      this.update({ host });
    } catch (error) {
      this.update({ host: previous });
      throw error;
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

function savedDocument(layout) {
  return layout?.version === 1 && layout?.schema === 1 ? migrateGroups(layout) : null;
}

async function start() {
  if (!token) {
    showConnectionError("Open Monitor from the launcher to connect.");
    return;
  }
  const [layouts, loadedPreferences, loadedWebsites] = await Promise.allSettled([
    request("/api/workspaces"), request("/api/ui-settings"),
    request("/api/web-viewer", undefined, false, AbortSignal.timeout(8000)),
  ]);
  const saved = layouts.value;
  const preferences = monitorPreferences(request, loadedPreferences);
  const themes = workspaceThemes(preferences);
  const store = new MonitorStore();
  bindHostControl(store);
  const specs = { nodes, timeline, log, diagnostics, routing, settings, sst, tts, cloning,
    jevos, hermesChat, hermesSettings, sessions, dbMeters, profile, soundControl, localModel, cloudModel };
  const editors = fileEditors(request, { windows: () => groups.windows() });
  const images = workspaceImages(request);
  const graph = codeGraphPanel(request);
  const browser = webViewer(request, loadedWebsites);
  const navigation = navigationClient(request, id => browser.shortcuts.find(bookmark => bookmark.id === id));
  const launchers = {
    ...Object.fromEntries(Object.entries(specs).map(([id, spec]) =>
      [id, viewType(spec, store, panelInputs[id] ?? voiceInputs)])),
    ...monitorUiPanels(preferences, themes),
    processes: processPanel(request),
    navigation: navigationPanel(navigation, id => store.openPanel(id), id => launchers[id]?.icon, images, preferences),
    codex: codexPanel(request, codexStream, editors.openCodexLink, () => store.openPanel("codexManager")),
    codexManager: codexManager(request, params => store.openPanel("codex", params)),
    agentSkills: agentSkills(request),
    fileExplorer: fileExplorer(request, editors.open, async (entry, signal) => {
      const { path } = await request("/api/code-graph", { action: "explorer", entry }, false, signal);
      if (!signal.aborted) {
        store.openPanel("codeGraph");
        graph.showFile(path);
      }
    }),
    codeGraph: graph,
    bases: basesPanel(request, editors.openBaseNote),
    taskInbox: editors.inboxType,
    tasks: tasksPanel(request, editors, () => store.openPanel("taskInbox"), () => store.openPanel("taskSettings")),
    hannahTasks: hannahTasksPanel(request),
    taskSettings: taskSettings(request, store, editors),
    supernote: supernotePanel(request),
    ocr: ocrPanel(request),
    webViewer: browser.type,
    musicPlayer: musicPlayer(request),
  };
  const host = document.getElementById("workspace");
  const types = zoomablePanels(host, { ...launchers, [FILE_EDITOR]: editors.type });
  let websiteLaunchers = [];
  function registerWebsites() {
    for (const id of websiteLaunchers) delete launchers[id];
    websiteLaunchers = browser.shortcuts.map(({ id, title }) => {
      launchers[id] = { icon: browser.type.icon, target: "webViewer", title, params: { shortcut: id } };
      return id;
    });
  }
  registerWebsites();
  browser.onChange(() => {
    registerWebsites();
    navigation.bookmarksChanged();
  });
  const view = id => L.view(id, { id });
  const initial = createDocument(L.row([
    L.column([L.panel(view("nodes")), L.panel(view("timeline"))], [0.47, 0.53]),
    L.column([L.panel(view("sessions")), L.panel({ id: "details-group" }, view("log"))], [0.72, 0.28]),
  ], [0.67, 0.33]), { version: 1 });
  const restored = savedDocument(saved?.resume ?? saved?.layout);
  let desktopVisible = restored?.monitorDesktop !== false;
  let switcher;
  const groups = workspaceGroups(types, restored?.monitorGroups, themes.scheme, () => switcher?.layoutChanged());
  const options = { types: { ...types, [GROUP_TYPE]: groups.type }, theme: themes.scheme,
    navigation: "free", floating: desktopVisible ? "stage" : "overlay",
    defaultLayout: desktopLayout(initial, desktopVisible),
    onMissingType: type => ["host", "modules", "monitorSettings", "desktopTile"].includes(type) ? "drop" : "placeholder" };
  let workspace;
  if (restored) {
    try {
      workspace = createWorkspace(host, { ...options, document: desktopLayout(restored, desktopVisible) });
    } catch {
      host.replaceChildren();
    }
  }
  workspace ??= createWorkspace(host, options);
  const desktopToggle = document.getElementById("workspace-desktop-toggle");
  function renderDesktop() {
    desktopToggle.setAttribute("aria-pressed", String(desktopVisible));
    workspace.update({ floating: desktopVisible ? "stage" : "overlay" });
  }
  renderDesktop();
  desktopToggle.disabled = false;
  desktopToggle.addEventListener("click", () => {
    if (switcher.busy || workspace.getSnapshot().dragging) return;
    desktopVisible = !desktopVisible;
    renderDesktop();
    workspace.setDocument(desktopLayout(workspace.getDocument(), desktopVisible));
    if (desktopVisible) workspace.navigation.overview();
  });
  const wallpaper = workspaceWallpaper(workspace.element, images, () => switcher?.layoutChanged());
  wallpaper.restore(restored?.monitorWallpaper);
  function reportPresentation(text, failed) {
    const feedback = document.getElementById("workspace-save-status");
    feedback.textContent = text;
    if (failed) feedback.dataset.kind = "error";
    else delete feedback.dataset.kind;
  }
  const setMinimapMapOpen = bindMinimap(workspace, preferences, reportPresentation);
  let suspended;
  const capture = () => suspended ??
    { ...workspace.getDocument({ includeLiftedTab: true }), monitorGroups: groups.serialize() };
  function captureSaved() {
    const layout = capture();
    const omitEditors = document => Object.values(document.views).some(view => view.type === FILE_EDITOR) ?
      sanitize(document, type => type !== FILE_EDITOR) : document;
    const snapshot = { ...omitEditors(layout), monitorGroups: Object.fromEntries(
      Object.entries(layout.monitorGroups).map(([id, document]) => [id, omitEditors(document)])) };
    if (wallpaper.reference) snapshot.monitorWallpaper = wallpaper.reference;
    else delete snapshot.monitorWallpaper;
    if (!desktopVisible) snapshot.monitorDesktop = false;
    return snapshot;
  }
  function restore(document) {
    groups.restore(desktopLayout(document ?? initial, desktopVisible), document?.monitorGroups);
    if (suspended) {
      map.hide();
      suspended = null;
      queueMicrotask(() => workspace.element.focus({ preventScroll: true }));
    }
  }
  groups.attach(workspace);
  switcher = workspaceSwitcher(request, saved, {
    captureSaved,
    captureMap: () => map.capture(),
    restore(layout) {
      desktopVisible = layout?.monitorDesktop !== false;
      renderDesktop();
      wallpaper.restore(layout?.monitorWallpaper);
      restore(savedDocument(layout));
    },
  });
  const map = workspaceMap({ initial: saved?.map, open: switcher.select,
    scheme: () => themes.scheme,
    onVisible(open) {
      switcher.setMapOpen(open);
      themes.setMapOpen(open);
      setMinimapMapOpen(open);
      desktopToggle.disabled = open;
    },
  });
  const defaultPreview = [...layoutRects(desktopLayout(initial, true).root).values()]
    .filter(entry => entry.node.kind === "panel")
    .map(({ rect }) => [rect.x, rect.y, rect.w, rect.h]);
  function showMap() {
    const state = switcher.state;
    if (!state || suspended || switcher.busy || workspace.getSnapshot().dragging) return false;
    suspended = capture();
    groups.restore(emptyDocument());
    map.show(state.names, { ...state.previews, Default: state.previews.Default ?? defaultPreview });
    return true;
  }
  const mapButton = document.getElementById("workspace-map-button");
  mapButton.addEventListener("click", () => {
    if (suspended) restore(suspended);
    else showMap();
  });
  workspace.on("change", switcher.layoutChanged);
  workspace.on("focus", switcher.layoutChanged);
  let closeAttempt, closeState;
  window.monitorClose = attempt => {
    if (attempt !== closeAttempt) {
      closeAttempt = attempt;
      closeState = "saving";
      void Promise.allSettled([switcher.flushResume(), editors.flushDocuments()]).then(([layout, files]) => {
        if (attempt !== closeAttempt) return;
        const layoutSaved = layout.status === "fulfilled" && layout.value;
        const filesSaved = files.status === "fulfilled" && files.value;
        closeState = layoutSaved ? (filesSaved ? "ready" : "files") : (filesSaved ? "layout" : "layout-and-files");
      });
    }
    return closeState;
  };
  themes.bindTheme(scheme => queueMicrotask(() => {
    if (scheme !== themes.scheme) return;
    workspace.update({ theme: scheme });
    groups.setTheme(scheme);
  }));
  store.openPanel = workspaceControls(workspace, launchers, groups,
    () => workspace.setDocument(desktopLayout(initial, desktopVisible), { animate: false }));
  bindSidebar(navigation, launchers, store.openPanel);
  function openInWorkspace(id) {
    if (suspended) {
      if (switcher.busy) return;
      restore(suspended);
    }
    store.openPanel(id);
  }
  bindDock(navigation, launchers, openInWorkspace, images, reportPresentation);
  const navigationButton = document.getElementById("open-navigation");
  navigationButton.addEventListener("click", () => openInWorkspace("navigation"));
  navigationButton.disabled = false;
  document.addEventListener("visibilitychange", () => store.refresh());
  store.refresh();
}

start().catch(() => showConnectionError("Could not open the Monitor workspace."));
