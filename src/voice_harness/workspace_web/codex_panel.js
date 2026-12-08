import { button, field, positionPopover, resizableComposer, status } from "./operator_forms.js";
import { headingSlug, renderMarkdown } from "./session_markdown.js";
import { choiceList, element, reconcile, setHidden, setText } from "./view.js";

const api = "/api/codex";
const requestId = () => crypto.randomUUID().replaceAll("-", "");
const stateNames = { inProgress: "Running", completed: "Completed", interrupted: "Interrupted",
  failed: "Failed", running: "Running", declined: "Declined", pending: "Pending" };
const stateName = value => stateNames[value] ?? value ?? "";
const activityDetails = [["full", "Full"], ["simplified", "Simplified"], ["none", "None"]];
const readyBadge = { dot: true, tone: "good", label: "Ready" };
const workingBadge = { dot: true, tone: "warn", label: "Working" };
const icons = {
  local: "M2 3h12v8H2zM8 11v3m-3 0h6",
  remote: "M2 2h4v4H2zM10 10h4v4h-4zM4 6v6h6",
  folder: "M2 4h4l2 2h6v7H2z",
  openFolder: "M2 13V4h4l2 2h5v2M2 13l3-5h10l-2 5z",
};
const imageTypes = ["image/png", "image/jpeg", "image/webp"];
const accessOptions = full => [["restricted", "Restricted"], ...(full ? [["full", "Full access"]] : [])];
const weeklyMinutes = 7 * 24 * 60;
const resetTime = new Intl.DateTimeFormat(undefined, {
  weekday: "short", month: "short", day: "numeric", hour: "2-digit", minute: "2-digit",
});

function timeUntilReset(date) {
  const remaining = date.getTime() - Date.now();
  if (remaining <= 0) return "Reset due";
  const minutes = Math.floor(remaining / 60_000);
  if (!minutes) return "<1m";
  const hours = Math.floor(minutes / 60);
  if (hours >= 24) return `${Math.floor(hours / 24)}d ${hours % 24}h`;
  return hours ? `${hours}h ${minutes % 60}m` : `${minutes}m`;
}

const turnKey = turn => turn.key ?? turn.id;

function sameTurn(before, next) {
  return before?.id === next.id && before.status === next.status && before.truncated === next.truncated
    && before.items.length === next.items.length && next.items.every((item, index) => {
      const previous = before.items[index];
      return item.id === previous.id && item.kind === previous.kind && item.title === previous.title
        && item.text === previous.text && item.status === previous.status && item.imageCount === previous.imageCount;
    });
}

function mergeTurns(history, { reset, turns }) {
  if (!reset) {
    const latest = turns[0];
    if (!latest || sameTurn(history.at(-1), latest)) return history;
    return [...history.slice(0, -1), latest];
  }
  const previous = new Map(history.map(turn => [turnKey(turn), turn]));
  const next = turns.map(turn => {
    const existing = previous.get(turnKey(turn));
    return sameTurn(existing, turn) ? existing : turn;
  });
  return next.length === history.length && next.every((turn, index) => turn === history[index]) ? history : next;
}

function setDisabled(control, disabled) {
  if (control.disabled !== disabled) control.disabled = disabled;
}

function icon(name) {
  const namespace = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(namespace, "svg");
  svg.setAttribute("viewBox", "0 0 16 16");
  svg.setAttribute("aria-hidden", "true");
  const path = document.createElementNS(namespace, "path");
  path.setAttribute("d", icons[name]);
  svg.append(path);
  return svg;
}

function detailPill(root, symbol) {
  const trigger = element("button", "codex-pill");
  trigger.type = "button";
  const label = element("span", "truncate");
  trigger.append(symbol, label);
  const details = element("div", "codex-pill-details");
  details.id = `codex-details-${requestId()}`;
  details.setAttribute("popover", "auto");
  trigger.setAttribute("popovertarget", details.id);
  details.addEventListener("toggle", event => {
    if (event.newState === "open") positionPopover(details, trigger);
  });
  root.append(trigger, details);
  return {
    trigger,
    update(name, description) {
      setText(label, name);
      setText(details, description);
      if (trigger.title !== description) trigger.title = description;
    },
  };
}

function sessionStage({ session, loading, stopping, starting, approvals }) {
  if (loading) return ["Loading recent Codex turns…", ""];
  if (session.maintaining) return ["Maintenance in progress…", "warn"];
  if (session.worktree?.removed) return ["Worktree removed · Read-only history", ""];
  if (session.worktree?.removalPending) return ["Worktree removal pending · Read-only history", "warn"];
  if (session.deletionPending) return ["Conversation deletion pending", "warn"];
  if (session.archived) return ["Archived · Read-only history", ""];
  if (stopping) return ["Stopping…", "warn"];
  if (approvals.length) return ["Waiting for approval", "warn"];
  if (starting) return ["Starting Codex…", "warn"];
  return session.active ? ["Running…", "warn"] : ["Ready", "good"];
}

function readImage(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result);
    reader.onerror = () => reject(new Error("Could not read the selected image."));
    reader.readAsDataURL(file);
  });
}

function renderTurns(root, turns, rows, activityDetail) {
  const follow = root.scrollHeight - root.clientHeight - root.scrollTop < 36;
  const detailChanged = root.dataset.activityDetail !== activityDetail;
  if (detailChanged) root.dataset.activityDetail = activityDetail;
  const hideActivity = activityDetail === "none";
  reconcile(root, turns, rows, turnKey, () => {
    const node = element("article", "codex-turn");
    const items = element("div", "codex-turn-items");
    const note = element("p", "muted");
    node.append(items, note);
    return Object.assign(node, { items, note, rows: new Map() });
  }, (row, turn) => {
    if (row.turn === turn && !detailChanged) return;
    row.turn = turn;
    setText(row.note, [turn.truncated && !hideActivity ? "Earlier activity omitted." : "",
      ["failed", "interrupted"].includes(turn.status) ? stateName(turn.status) : ""].filter(Boolean).join(" "));
    setHidden(row.note, !row.note.textContent);
    reconcile(row.items, turn.items, row.rows, item => item.id, item => {
      if (item.kind === "user" || item.kind === "assistant") {
        const node = element("section", `codex-message codex-${item.kind}`);
        const content = element("div", "message-markdown");
        const media = element("small", "muted");
        node.append(element("strong", "", item.title), content, media);
        return Object.assign(node, { content, media });
      }
      const node = element("details", "codex-activity");
      const summary = element("summary");
      const title = element("span", "codex-activity-label");
      const kind = element("span", "codex-activity-kind", item.kind === "reasoning" ? "Thinking" : "Tool call");
      summary.append(kind, title);
      const content = element("pre");
      node.append(summary, content);
      return Object.assign(node, { summaryLabel: title, content });
    }, (itemRow, item) => {
      if (itemRow.summaryLabel) {
        const label = [item.title, stateName(item.status)].filter(Boolean).join(" · ");
        setHidden(itemRow, hideActivity);
        setText(itemRow.summaryLabel, label);
        setText(itemRow.content, item.text);
      } else {
        renderMarkdown(itemRow.content, item.text, { tables: true, links: "codex" });
        const count = item.imageCount ?? 0;
        setText(itemRow.media, count ? `${count} ${count === 1 ? "image" : "images"} attached` : "");
        setHidden(itemRow.media, !count);
      }
    });
    setHidden(row, hideActivity && row.note.hidden && !row.items.querySelector(".codex-message"));
  });
  if (follow) {
    const bottom = Math.max(0, root.scrollHeight - root.clientHeight);
    if (Math.abs(root.scrollTop - bottom) >= 1) root.scrollTop = bottom;
  }
}

export function codexPanel(request, stream, openCodexLink, openManager) {
  return {
    title: "Codex", icon: "⌘", singleton: false,
    minSize: { width: 365, height: 330 },
    mount(root, view) {
      const lifetime = new AbortController();
      const { signal } = lifetime;
      const panel = element("section", "view-body codex-panel");
      root.classList.add("monitor-view");
      root.append(panel);

      const setup = element("div", "codex-setup");
      const chat = element("div", "codex-chat");
      chat.hidden = true;
      panel.append(setup, chat);

      const host = field(setup, "Machine", "select");
      const reload = button(setup, "Refresh hosts and models", () => loadHosts());
      button(setup, "Session Manager", openManager);
      const localFolder = element("div", "codex-local-folder");
      localFolder.hidden = true;
      setup.append(localFolder);
      const localRoot = field(localFolder, "Root folder on this machine", "text", { readOnly: true });
      const browseFolder = button(localFolder, "Browse folders…", () => {
        folderRequest = requestId();
        setupControls();
        window.open(`/native/codex/choose-folder?request=${folderRequest}`, "_blank");
      });
      browseFolder.setAttribute("aria-haspopup", "dialog");
      const remoteRoot = field(setup, "Project folder on selected machine", "select");
      remoteRoot.parentElement.hidden = true;
      const sessionName = field(setup, "Session name (optional)", "text", { maxLength: 80 });
      const model = field(setup, "Model", "select");
      const effort = field(setup, "Reasoning effort", "select");
      const access = field(setup, "Access", "select");
      const begin = button(setup, "Create session", () => create(false), true);
      const isolate = button(setup, "Create task in an isolated worktree", () => create(true));
      isolate.hidden = true;
      const setupStatus = status(setup, "Checking Codex services…");

      const location = element("header", "codex-location");
      chat.append(location);
      const hostIcon = icon("local");
      const hostPill = detailPill(location, hostIcon);
      hostPill.trigger.classList.add("codex-host");
      const pathPill = detailPill(location, icon("folder"));
      pathPill.trigger.classList.add("codex-path");
      pathPill.trigger.hidden = true;
      const openFolder = button(location, "", () => {
        openingFolder = true;
        setDisabled(openFolder, true);
        setText(folderStatus, "Opening folder…");
        const query = new URLSearchParams({ session: view.params.session });
        if (sessionWorktree) query.set("worktree", "1");
        window.open(`/native/codex/open-session-folder?${query}`, "_blank");
      });
      openFolder.classList.add("codex-pill", "codex-open-folder");
      openFolder.append(icon("openFolder"));
      openFolder.title = "Open folder in Windows Explorer";
      openFolder.setAttribute("aria-label", openFolder.title);
      openFolder.hidden = true;
      const transcript = element("div", "codex-transcript");
      transcript.tabIndex = 0;
      transcript.setAttribute("aria-label", "Codex conversation and activity");
      chat.append(transcript);
      const approvalBox = element("div", "codex-approvals");
      chat.append(approvalBox);
      const sessionStatus = element("div", "codex-session-status");
      chat.append(sessionStatus);
      const info = status(sessionStatus);
      const stage = element("span", "badge codex-stage");
      const notice = element("span", "codex-notice");
      info.append(stage, notice);
      const retry = button(sessionStatus, "Retry connection", () => startAttached());
      retry.hidden = true;
      const linkStatus = status(sessionStatus);
      linkStatus.classList.add("codex-link-status");
      const folderStatus = status(sessionStatus);
      folderStatus.classList.add("codex-folder-status");
      const composer = resizableComposer(chat, "Message", "codex-composer", { rows: 3, maxLength: 6000 });
      const picker = element("input");
      picker.type = "file";
      picker.accept = imageTypes.join(",");
      picker.multiple = true;
      picker.hidden = true;
      const previews = element("ul", "codex-image-previews");
      previews.setAttribute("aria-label", "Attached images");
      composer.before(previews, picker);

      const actions = element("div", "codex-actions");
      actions.setAttribute("role", "group");
      actions.setAttribute("aria-label", "Message controls");
      chat.append(actions);
      const send = button(actions, "Send", submit, true);
      const stop = button(actions, "Stop", () => command("stop", { id: current.activeRequest }));
      const addMedia = button(actions, "+", () => picker.click());
      addMedia.classList.add("codex-add-media");
      addMedia.title = "Attach images";
      addMedia.setAttribute("aria-label", "Attach images");
      function messageSelect(label) {
        const select = element("select");
        select.title = label;
        select.setAttribute("aria-label", label);
        actions.append(select);
        return select;
      }
      const turnModel = messageSelect("Model");
      turnModel.classList.add("codex-model");
      const turnEffort = messageSelect("Reasoning effort");
      const turnAccess = messageSelect("Access");
      const detail = button(actions, "", cycleActivityDetail);
      detail.classList.add("codex-activity-detail");
      detail.title = "Cycle Codex activity detail";
      const enter = messageSelect("Send shortcut");
      choiceList(enter, [["enter", "Enter"], ["ctrl", "Ctrl+Enter"]],
        view.params.shortcut === "ctrl" ? "ctrl" : "enter");
      enter.addEventListener("change", () => view.setParams({ shortcut: enter.value }));

      const usage = element("div", "codex-usage");
      usage.title = "Checking weekly Codex allowance";
      const usageLabel = element("span", "", "Weekly —");
      const usageTrack = element("div", "codex-usage-track");
      const usageBar = element("progress");
      usageBar.max = 100;
      usageBar.hidden = true;
      usageBar.setAttribute("aria-label", "Weekly Codex allowance remaining");
      usageTrack.append(usageBar);
      usage.append(usageLabel, usageTrack);
      actions.append(usage);
      const feedback = status(chat);

      let machines = new Map(), catalog, generation = 0, creating = false, createKey, folderRequest;
      let route, online = false, current, busy = false, draft, sessionWorktree;
      let selection, previousSettings, usageTimer, attachedCatalog;
      let deleted = false;
      let openingFolder = false, folderUnavailable = false;
      let attachments = [], readingImages = false;
      const previewRows = new Map();
      let history = [];
      let detailIndex = Math.max(0, activityDetails.findIndex(([mode]) => mode === view.params.activityDetail));
      let startAttached;
      const turns = new Map(), approvals = new Map();
      const routeFor = machine => `${api}/${encodeURIComponent(machine)}`;
      const machineName = machine => machines.get(machine) || view.params.machine
        || (machine === "local" ? "This machine" : machine);

      function showStage(label, tone = "", message = "") {
        setText(stage, label);
        if (stage.dataset.tone !== tone) stage.dataset.tone = tone;
        setText(notice, message);
      }

      window.addEventListener("codex-session-folder", event => {
        if (openingFolder && event.detail.session === view.params.session) {
          openingFolder = false;
          setDisabled(openFolder, folderUnavailable);
          setText(folderStatus, event.detail.error);
        }
      }, { signal });

      window.addEventListener("codex-project-folder", ({ detail }) => {
        if (detail.request !== folderRequest) return;
        folderRequest = undefined;
        if (detail.path) localRoot.value = detail.path;
        setupControls();
      }, { signal });

      let renderedHistory;
      let openingLink = false;
      async function followLink(event) {
        const link = event.target.closest("a[data-destination]");
        if (!link || (event.type === "keydown" && event.key !== "Enter")) return;
        event.preventDefault();
        event.stopPropagation();
        if (openingLink) return;
        const destination = link.dataset.destination;
        setText(linkStatus, "");
        if (destination.startsWith("#")) {
          let slug;
          try { slug = headingSlug(decodeURIComponent(destination.slice(1))); }
          catch { /* Leave an invalid fragment unresolved. */ }
          const heading = [...link.closest(".message-markdown").querySelectorAll("[data-heading]")]
            .find(node => node.dataset.heading === slug);
          if (!heading) {
            setText(linkStatus, "The linked heading could not be found in this message.");
            return;
          }
          heading.scrollIntoView({ block: "start", container: "nearest" });
          heading.tabIndex = -1;
          heading.focus({ preventScroll: true });
          return;
        }
        if (view.params.host !== "local") {
          setText(linkStatus, "This file is on the Codex session’s machine. Open it there.");
          return;
        }
        openingLink = true;
        setText(linkStatus, "Opening linked file…");
        try {
          await openCodexLink(view.params.session, destination, Object.hasOwn(link.dataset, "wiki"), view, signal);
          if (!signal.aborted) setText(linkStatus, "");
        } catch (error) {
          if (!signal.aborted) setText(linkStatus, error.message);
        } finally {
          openingLink = false;
        }
      }
      transcript.addEventListener("click", followLink);
      transcript.addEventListener("keydown", followLink);

      function renderTranscript() {
        const detail = activityDetails[detailIndex][0];
        if (history === renderedHistory && transcript.dataset.activityDetail === detail) return;
        renderTurns(transcript, history, turns, detail);
        renderedHistory = history;
      }

      function updateActivityDetail() {
        const [, label] = activityDetails[detailIndex];
        detail.textContent = `Detail · ${label}`;
        detail.setAttribute("aria-label", `Activity detail · ${label}`);
        renderTranscript();
      }

      function cycleActivityDetail() {
        detailIndex = (detailIndex + 1) % activityDetails.length;
        updateActivityDetail();
        view.setParams({ activityDetail: activityDetails[detailIndex][0] });
      }

      function populateEfforts() {
        const selected = catalog?.models.find(item => item.id === model.value);
        const efforts = selected?.efforts ?? [];
        choiceList(effort, efforts.map(value => [value, value]), efforts.includes("high") ? "high" : selected?.defaultEffort ?? "");
      }
      model.addEventListener("change", populateEfforts);
      host.addEventListener("change", loadMachine);

      function setupControls() {
        host.disabled = !machines.size || creating;
        reload.disabled = creating;
        const ready = Boolean(catalog?.signedIn && catalog.models.length && !creating);
        for (const control of [localRoot, remoteRoot, sessionName, model, effort, access]) control.disabled = !ready;
        browseFolder.disabled = !ready || Boolean(folderRequest);
        begin.disabled = !ready || Boolean(folderRequest) || (host.value !== "local" && !catalog.roots.length);
        isolate.hidden = !catalog?.isolatedWorktrees;
        isolate.disabled = begin.disabled;
      }

      async function loadHosts() {
        const ticket = ++generation;
        catalog = null;
        setupControls();
        setupStatus.textContent = "Checking Codex services…";
        try {
          const result = await request(`${api}/hosts`);
          if (signal.aborted || ticket !== generation) return;
          machines = new Map(result.hosts.map(machine => [machine.id, machine.name]));
          if (route) return;
          choiceList(host, [...machines], machines.has(host.value) ? host.value
            : machines.has(view.params.host) ? view.params.host : "local");
          await loadMachine(result.notice);
        } catch (error) {
          if (!signal.aborted && ticket === generation) setupStatus.textContent = error.message;
        }
      }

      async function loadMachine(notice) {
        const ticket = ++generation;
        catalog = null;
        setupControls();
        const local = host.value === "local";
        localFolder.hidden = !local;
        remoteRoot.parentElement.hidden = local;
        setupStatus.textContent = local ? "Checking and starting local Codex if needed…"
          : "Checking Codex on the selected machine…";
        const base = routeFor(host.value);
        if (local) {
          try {
            await request(`${base}/start`, {});
          } catch (error) {
            if (!signal.aborted && ticket === generation) setupStatus.textContent = error.message;
            return;
          }
          if (signal.aborted || ticket !== generation) return;
        }
        try {
          const models = await request(`${base}/catalog`);
          if (signal.aborted || ticket !== generation) return;
          catalog = models;
          if (local && !localRoot.value) localRoot.value = catalog.defaultRoot;
          choiceList(remoteRoot, catalog.roots.map(name => [name, name]), catalog.roots[0] ?? "");
          const selected = catalog.models.find(item => item.default) ?? catalog.models[0];
          choiceList(model, catalog.models.map(item => [item.id, item.name]), selected?.id ?? "");
          populateEfforts();
          choiceList(access, accessOptions(catalog.fullAccess), catalog.fullAccess ? "full" : "restricted");
          setupStatus.textContent = !catalog.signedIn ? "Sign in to Codex CLI on this machine, then refresh."
            : !catalog.models.length ? "No models are available from Codex." : typeof notice === "string" ? notice : "";
        } catch (error) {
          if (signal.aborted || ticket !== generation) return;
          setupStatus.textContent = error.message;
        }
        setupControls();
      }

      function create(worktree) {
        const machine = host.value;
        const settings = { root: (machine === "local" ? localRoot.value : remoteRoot.value).trim(),
          name: sessionName.value.trim(), model: model.value, effort: effort.value, access: access.value };
        if (worktree) settings.worktree = true;
        if (!settings.root) {
          setupStatus.textContent = "Choose a project folder.";
          return;
        }
        const key = JSON.stringify([machine, settings]);
        if (createKey?.key !== key) createKey = { key, id: requestId() };
        void prepareSession(machine, { ...settings, id: createKey.id }, worktree);
      }

      async function prepareSession(machine, data, worktree) {
        if (creating) return;
        creating = true;
        setupControls();
        setupStatus.textContent = worktree ? "Preparing isolated Git worktree…" : "Creating session…";
        try {
          const result = await request(`${routeFor(machine)}/sessions`, data);
          if (!signal.aborted) attach(machine, result.session.id, result.session);
        } catch (error) {
          if (!signal.aborted) setupStatus.textContent = error.message;
        } finally {
          creating = false;
          if (!signal.aborted) setupControls();
        }
      }

      function attach(machine, id, session, restored = false) {
        const name = machineName(machine);
        if (view.params.host !== machine || view.params.session !== id)
          view.setParams({ host: machine, session: id, machine: name });
        route = `${routeFor(machine)}/sessions/${encodeURIComponent(id)}`;
        setup.hidden = true;
        chat.hidden = false;
        const local = machine === "local";
        hostIcon.firstElementChild.setAttribute("d", icons[local ? "local" : "remote"]);
        hostPill.update(name, local ? "Codex runs locally on this machine." : `Codex runs on ${name} over Tailscale.`);
        showStage("Connecting to session…");
        if (session) identify(session, name);
        chatControls();
        const connect = () => {
          const base = routeFor(machine);
          attachedCatalog = catalog;
          if (attachedCatalog && session) renderSettings(session);
          if (!attachedCatalog) {
            request(`${base}/catalog`).then(result => {
              if (signal.aborted) return;
              attachedCatalog = result;
              if (current) renderSettings(current.session);
              chatControls();
            }).catch(() => {});
          }
          refreshUsage(base);
          watch(name);
        };
        if (restored && machine === "local") {
          startAttached = async () => {
            retry.hidden = true;
            showStage("Checking local Codex…", "warn");
            try {
              await request(`${routeFor(machine)}/start`, {});
            } catch (error) {
              if (!signal.aborted) {
                showStage("Connection failed", "error", error.message);
                retry.hidden = false;
              }
              return;
            }
            if (!signal.aborted) connect();
          };
          startAttached();
        } else {
          connect();
        }
      }

      function identify(session, name) {
        const label = `Codex · ${session.name} · ${name}`;
        if (view.title !== label) view.setTitle(label);
        const task = session.worktree;
        sessionWorktree = Boolean(task);
        const folder = session.root.split(/[\\/]/).filter(Boolean).at(-1) || session.root;
        const details = task ? [session.root, "Isolated worktree", session.branch, `Base ${task.base}`, `Source ${task.source}`]
          : [session.root, session.branch];
        pathPill.update(task ? `Worktree ${folder.slice(0, 8)}` : folder, details.filter(Boolean).join("\n"));
        setHidden(pathPill.trigger, false);
        setHidden(openFolder, view.params.host !== "local");
        folderUnavailable = Boolean(session.maintaining || task?.removed || task?.removalPending || task?.pending
          || (!task && session.readOnly));
        setDisabled(openFolder, openingFolder || folderUnavailable);
        const key = JSON.stringify([session.model, session.effort, session.access]);
        if (previousSettings !== key) {
          previousSettings = key;
          renderSettings(session);
        }
      }

      function renderSettings(session) {
        const choice = selection ?? session;
        const models = attachedCatalog?.models ?? [];
        const selected = models.find(item => item.id === choice.model);
        const modelOptions = models.map(item => [item.id, item.name]);
        if (!selected) modelOptions.unshift([choice.model, choice.model]);
        choiceList(turnModel, modelOptions, choice.model);
        const efforts = selected?.efforts ?? [choice.effort];
        choiceList(turnEffort, efforts.map(value => [value, value]),
          efforts.includes(choice.effort) ? choice.effort : selected?.defaultEffort);
        const full = attachedCatalog?.fullAccess ?? session.access === "full";
        choiceList(turnAccess, accessOptions(full), full ? choice.access : "restricted");
      }

      function turnSettings() {
        return { model: turnModel.value, effort: turnEffort.value, access: turnAccess.value };
      }

      turnModel.addEventListener("change", () => {
        selection = turnSettings();
        renderSettings(current.session);
        selection = turnSettings();
      });
      for (const control of [turnEffort, turnAccess])
        control.addEventListener("change", () => { selection = turnSettings(); });

      async function refreshUsage(base) {
        if (signal.aborted || deleted) return;
        let windows = [];
        try {
          windows = (await request(`${base}/usage`)).windows ?? [];
        } catch {
          // Quota reporting is independent of the conversation connection.
        }
        if (signal.aborted || deleted) return;
        const week = windows.find(window => window.durationMinutes === weeklyMinutes);
        const remaining = week?.remainingPercent;
        const available = Number.isFinite(remaining) && remaining >= 0 && remaining <= 100;
        const left = available ? `${remaining}% left` : "";
        const date = Number.isFinite(week?.resetsAt) ? new Date(week.resetsAt * 1000) : null;
        const resetKnown = date && Number.isFinite(date.getTime());
        const reset = resetKnown ? ` · Resets ${resetTime.format(date)}` : "";
        const countdown = resetKnown ? ` · ${timeUntilReset(date)}` : "";
        const label = available ? `${left}${reset}` : "Codex did not report a weekly allowance";
        setText(usageLabel, available ? `Weekly ${left}${countdown}` : "Weekly —");
        if (usage.title !== label) usage.title = label;
        setHidden(usageBar, !available);
        if (available) {
          if (!usageBar.hasAttribute("value") || usageBar.value !== remaining) usageBar.value = remaining;
          if (usageBar.getAttribute("aria-valuetext") !== label) usageBar.setAttribute("aria-valuetext", label);
        }
        usageTimer = setTimeout(() => refreshUsage(base), 60_000);
      }

      async function watch(name) {
        while (!signal.aborted) {
          let received = false;
          try {
            await stream(`${route}/events`, signal, next => {
              if (signal.aborted) return;
              received = online = true;
              current = next;
              if (selection && ["model", "effort", "access"].every(key => selection[key] === next.session[key]))
                selection = undefined;
              identify(next.session, name);
              const [label, tone] = sessionStage(next);
              showStage(label, tone, next.notice);
              history = mergeTurns(history, next);
              renderTranscript();
              renderApprovals(next.approvals);
              chatControls();
            });
          } catch (error) {
            if (signal.aborted) break;
            online = false;
            showStage(error.status === 410 ? "Conversation deleted" : "Reconnecting…", "error", error.message);
            chatControls();
            if (error.status === 410) {
              deleted = true;
              clearTimeout(usageTimer);
              return;
            }
          }
          if (!received) await new Promise(resolve => setTimeout(resolve, 1250));
          // A normal end rotates the stream. The next connection starts with current state.
        }
      }

      function renderApprovals(requests) {
        reconcile(approvalBox, requests, approvals, item => item.id, item => {
          const node = element("section", "codex-approval");
          node.append(element("strong", "", item.title), element("pre", "", item.text));
          const controls = item.decisions.map(value => button(node, value === "accept" ? "Approve once" : "Decline",
            () => command("approve", { id: item.id, decision: value })));
          return Object.assign(node, { controls });
        }, () => {});
      }

      function renderAttachments() {
        reconcile(previews, attachments, previewRows, image => image.id, image => {
          const item = element("li");
          const thumbnail = element("img");
          thumbnail.src = image.url;
          thumbnail.alt = "";
          const name = element("span", "", image.name);
          name.title = image.name;
          item.append(thumbnail, name);
          item.removeButton = button(item, "×", () => {
            attachments = attachments.filter(entry => entry !== image);
            renderAttachments();
          });
          item.removeButton.setAttribute("aria-label", `Remove ${image.name}`);
          return item;
        }, () => {});
        chatControls();
      }

      picker.addEventListener("change", async () => {
        const files = [...picker.files];
        picker.value = "";
        const limits = attachedCatalog?.imageAttachments;
        if (!files.length || !limits || readingImages || busy) return;
        const total = [...attachments, ...files].reduce((sum, image) => sum + image.size, 0);
        if (attachments.length + files.length > limits.count || total > limits.bytes) {
          setText(feedback, `Attach up to ${limits.count} images and ${limits.bytes / (1024 * 1024)} MiB per message.`);
          return;
        }
        if (files.some(file => !imageTypes.includes(file.type) || !file.size)) {
          setText(feedback, "Choose non-empty PNG, JPEG, or WebP images.");
          return;
        }
        readingImages = true;
        setText(feedback, "Reading images…");
        chatControls();
        try {
          const ready = await Promise.all(files.map(async file => ({
            id: requestId(), name: file.name, size: file.size, url: await readImage(file),
          })));
          if (signal.aborted) return;
          attachments = [...attachments, ...ready];
          setText(feedback, "");
          renderAttachments();
        } catch (error) {
          if (!signal.aborted) setText(feedback, error.message);
        } finally {
          readingImages = false;
          if (!signal.aborted) chatControls();
        }
      });

      function chatControls() {
        const readOnly = current?.session.readOnly || current?.session.maintaining;
        const badge = !online || current.loading || readOnly ? null : current.session.active ? workingBadge : readyBadge;
        if (view.badge !== badge) view.setBadge(badge);
        const composerLocked = Boolean(readOnly || current?.session?.backgroundTask);
        setDisabled(composer, composerLocked);
        setDisabled(send, !online || composerLocked || busy || readingImages || current.loading || current.session.active);
        const imageLimit = attachedCatalog?.imageAttachments?.count;
        setDisabled(addMedia, composerLocked || busy || readingImages || !imageLimit || attachments.length >= imageLimit);
        for (const row of previewRows.values()) setDisabled(row.removeButton, busy || readingImages);
        for (const control of [turnModel, turnEffort, turnAccess])
          setDisabled(control, send.disabled || !attachedCatalog?.turnSettings || !attachedCatalog.models.length);
        setDisabled(stop, !online || busy || !current.activeRequest || current.stopping);
        for (const row of approvals.values())
          for (const control of row.controls) setDisabled(control, !online || busy);
      }

      async function command(action, data) {
        if (!online || busy) return false;
        busy = true;
        feedback.textContent = "";
        chatControls();
        try {
          await request(`${route}/${action}`, data);
          return true;
        } catch (error) {
          if (!signal.aborted) feedback.textContent = error.message;
          return false;
        } finally {
          busy = false;
          if (!signal.aborted) chatControls();
        }
      }

      async function submit() {
        const text = composer.value;
        const images = attachments;
        if ((!text.trim() && !images.length) || send.disabled) return;
        if (draft?.text !== text || draft.attachments !== images) draft = { id: requestId(), text, attachments: images };
        const settings = turnSettings();
        const knownModel = attachedCatalog?.models.some(model => model.id === settings.model);
        const data = { id: draft.id, text };
        if (attachedCatalog?.turnSettings && (selection || knownModel)) data.settings = settings;
        if (images.length) data.images = images.map(image => image.url);
        if (await command(images.length ? "send-media" : "send", data) && !signal.aborted) {
          if (composer.value === text) composer.value = "";
          if (attachments === images && images.length) {
            attachments = [];
            renderAttachments();
          }
          draft = null;
        }
      }

      composer.addEventListener("keydown", event => {
        const shortcut = enter.value === "ctrl" ? event.ctrlKey : !event.ctrlKey;
        if (event.key === "Enter" && !event.isComposing && shortcut && !event.shiftKey && !event.altKey && !event.metaKey) {
          event.preventDefault();
          submit();
        }
      });

      setupControls();
      chatControls();
      updateActivityDetail();
      if (view.params.host && view.params.session) attach(view.params.host, view.params.session, undefined, true);
      else loadHosts();
      return () => {
        lifetime.abort();
        clearTimeout(usageTimer);
      };
    },
  };
}
