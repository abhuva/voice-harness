import { button, field, status } from "./operator_forms.js";
import { renderMarkdown } from "./session_markdown.js";
import { choiceList, element, localTime, reconcile, setHidden, setText } from "./view.js";

const api = "/api/codex";
const requestId = () => crypto.randomUUID().replaceAll("-", "");
const stateNames = { inProgress: "Running", completed: "Completed", interrupted: "Interrupted",
  failed: "Failed", running: "Running", declined: "Declined", pending: "Pending" };
const stateName = value => stateNames[value] ?? value ?? "";
const activityDetails = [["full", "Full"], ["simplified", "Simplified"], ["none", "None"]];
const readyBadge = { dot: true, tone: "good", label: "Ready" };
const workingBadge = { dot: true, tone: "warn", label: "Working" };

function renderTurns(root, turns, rows, activityDetail) {
  const follow = root.scrollHeight - root.clientHeight - root.scrollTop < 36;
  root.dataset.activityDetail = activityDetail;
  const hideActivity = activityDetail === "none";
  reconcile(root, turns, rows, turn => turn.key ?? turn.id, () => {
    const node = element("article", "codex-turn");
    const items = element("div", "codex-turn-items");
    const note = element("p", "muted");
    node.append(items, note);
    return Object.assign(node, { items, note, rows: new Map() });
  }, (row, turn) => {
    setText(row.note, [turn.truncated && !hideActivity ? "Earlier activity omitted." : "",
      ["failed", "interrupted"].includes(turn.status) ? stateName(turn.status) : ""].filter(Boolean).join(" "));
    setHidden(row.note, !row.note.textContent);
    reconcile(row.items, turn.items, row.rows, item => item.id, item => {
      if (item.kind === "user" || item.kind === "assistant") {
        const node = element("section", `codex-message codex-${item.kind}`);
        const content = element("div", "message-markdown");
        node.append(element("strong", "", item.title), content);
        return Object.assign(node, { content });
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
        renderMarkdown(itemRow.content, item.text);
      }
    });
    setHidden(row, hideActivity && row.note.hidden && !row.items.querySelector(".codex-message"));
  });
  if (follow) root.scrollTop = root.scrollHeight;
}

export function codexPanel(request, stream) {
  return {
    title: "Codex", launcherTitle: "New Codex panel", icon: "⌘", singleton: false,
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
      const resume = field(setup, "Saved session", "select");
      const reopen = button(setup, "Open session", () => {
        if (resume.value) attach(host.value, resume.value);
      });
      const localRoot = field(setup, "Root folder on this machine", "text", { spellcheck: false });
      localRoot.parentElement.hidden = true;
      const remoteRoot = field(setup, "Project folder on selected machine", "select");
      remoteRoot.parentElement.hidden = true;
      const sessionName = field(setup, "Session name (optional)", "text", { maxLength: 80 });
      const model = field(setup, "Model", "select");
      const effort = field(setup, "Reasoning effort", "select");
      const access = field(setup, "Access", "select");
      const begin = button(setup, "Create session", create, true);
      const setupStatus = status(setup, "Checking Codex services…");

      const location = element("p", "codex-location");
      const meta = element("p", "muted codex-meta");
      chat.append(location, meta);
      const info = status(chat);
      const transcript = element("div", "codex-transcript");
      transcript.tabIndex = 0;
      transcript.setAttribute("aria-label", "Codex conversation and activity");
      chat.append(transcript);
      const approvalBox = element("div", "codex-approvals");
      chat.append(approvalBox);
      const composer = field(chat, "Message", "textarea", { rows: 3, maxLength: 6000 });
      const actions = element("div", "codex-actions");
      chat.append(actions);
      const send = button(actions, "Send", submit, true);
      const stop = button(actions, "Stop", () => command("stop", { id: current.activeRequest }));
      const detail = button(actions, "", cycleActivityDetail);
      detail.classList.add("codex-activity-detail");
      detail.title = "Cycle Codex activity detail";
      const retry = button(actions, "Retry connection", () => startAttached());
      retry.hidden = true;
      const enter = field(actions, "Send shortcut", "select");
      choiceList(enter, [["enter", "Enter to send"], ["ctrl", "Ctrl+Enter to send"]],
        view.params.shortcut === "ctrl" ? "ctrl" : "enter");
      enter.addEventListener("change", () => view.setParams({ shortcut: enter.value }));
      const feedback = status(chat);

      let machines = new Map(), catalog, generation = 0, creating = false, createKey;
      let route, online = false, current, busy = false, draft;
      let history = [];
      let detailIndex = Math.max(0, activityDetails.findIndex(([mode]) => mode === view.params.activityDetail));
      let startAttached;
      const turns = new Map(), approvals = new Map();
      const routeFor = machine => `${api}/${encodeURIComponent(machine)}`;
      const machineName = machine => machines.get(machine) || view.params.machine || machine;

      function renderTranscript() {
        renderTurns(transcript, history, turns, activityDetails[detailIndex][0]);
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
        choiceList(effort, (selected?.efforts ?? []).map(value => [value, value]), selected?.defaultEffort ?? "");
      }
      model.addEventListener("change", populateEfforts);
      host.addEventListener("change", loadMachine);

      function setupControls() {
        host.disabled = !machines.size || creating;
        reload.disabled = creating;
        const ready = Boolean(catalog?.signedIn && catalog.models.length && !creating);
        for (const control of [localRoot, remoteRoot, sessionName, model, effort, access]) control.disabled = !ready;
        begin.disabled = !ready || (host.value !== "local" && !catalog.roots.length);
        resume.disabled = creating || resume.options.length <= 1;
        reopen.disabled = resume.disabled || !resume.value;
      }
      resume.addEventListener("change", setupControls);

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
          choiceList(host, [...machines], machines.has(host.value) ? host.value : "local");
          await loadMachine(result.notice);
        } catch (error) {
          if (!signal.aborted && ticket === generation) setupStatus.textContent = error.message;
        }
      }

      async function loadMachine(notice) {
        const ticket = ++generation;
        catalog = null;
        choiceList(resume, [], "");
        setupControls();
        const local = host.value === "local";
        localRoot.parentElement.hidden = !local;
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
        const [models, saved] = await Promise.allSettled([request(`${base}/catalog`), request(`${base}/sessions`)]);
        if (signal.aborted || ticket !== generation) return;
        if (saved.status === "fulfilled") {
          const entries = saved.value.sessions.map(session => [session.id,
            [session.name, session.branch, localTime(session.created, true), session.active ? "Running" : ""]
              .filter(Boolean).join(" · ")]);
          choiceList(resume, [["", "Choose a session"], ...entries], "");
        }
        if (models.status === "fulfilled") {
          catalog = models.value;
          if (!localRoot.value) localRoot.value = catalog.defaultRoot;
          choiceList(remoteRoot, catalog.roots.map(name => [name, name]), catalog.roots[0] ?? "");
          const selected = catalog.models.find(item => item.default) ?? catalog.models[0];
          choiceList(model, catalog.models.map(item => [item.id, item.name]), selected?.id ?? "");
          populateEfforts();
          choiceList(access, [["restricted", "Restricted"], ...(catalog.fullAccess ? [["full", "Full access"]] : [])],
            "restricted");
          setupStatus.textContent = !catalog.signedIn ? "Sign in to Codex CLI on this machine, then refresh."
            : !catalog.models.length ? "No models are available from Codex." : typeof notice === "string" ? notice : "";
        } else {
          setupStatus.textContent = models.reason.message;
        }
        setupControls();
      }

      async function create() {
        const machine = host.value;
        const settings = { root: (machine === "local" ? localRoot.value : remoteRoot.value).trim(),
          name: sessionName.value.trim(), model: model.value, effort: effort.value, access: access.value };
        if (!settings.root) {
          setupStatus.textContent = "Choose a project folder.";
          return;
        }
        const key = JSON.stringify([machine, settings]);
        if (createKey?.key !== key) createKey = { key, id: requestId() };
        creating = true;
        setupControls();
        setupStatus.textContent = "Creating session…";
        try {
          const result = await request(`${routeFor(machine)}/sessions`, { ...settings, id: createKey.id });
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
        location.textContent = name;
        info.textContent = "Connecting to session…";
        if (session) identify(session, name);
        chatControls();
        if (restored && machine === "local") {
          startAttached = async () => {
            retry.hidden = true;
            info.textContent = "Checking and starting local Codex if needed…";
            try {
              await request(`${routeFor(machine)}/start`, {});
            } catch (error) {
              if (!signal.aborted) {
                info.textContent = error.message;
                retry.hidden = false;
              }
              return;
            }
            if (!signal.aborted) watch(name);
          };
          startAttached();
        } else {
          watch(name);
        }
      }

      function identify(session, name) {
        const label = `Codex · ${session.name} · ${name}`;
        if (view.title !== label) view.setTitle(label);
        location.textContent = `${name} · ${session.root}`;
        meta.textContent = [session.branch, session.model, session.effort,
          session.access === "full" ? "Full access" : "Restricted"].filter(Boolean).join(" · ");
      }

      async function watch(name) {
        while (!signal.aborted) {
          let received = false;
          try {
            await stream(`${route}/events`, signal, next => {
              if (signal.aborted) return;
              received = online = true;
              current = next;
              identify(next.session, name);
              const stage = next.loading ? "Loading recent Codex turns…" : next.stopping ? "Stopping…"
                : next.approvals.length ? "Waiting for approval" : next.starting ? "Starting Codex…"
                : next.session.active ? "Running…" : "Ready";
              info.textContent = [stage, next.notice].filter(Boolean).join(" · ");
              if (next.reset) history = next.turns;
              else if (next.turns.length) history[history.length - 1] = next.turns[0];
              renderTranscript();
              renderApprovals(next.approvals);
              chatControls();
            });
          } catch (error) {
            if (signal.aborted) break;
            online = false;
            info.textContent = error.message || "Connection lost. Reconnecting…";
            chatControls();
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

      function chatControls() {
        const badge = !online || current.loading ? null : current.session.active ? workingBadge : readyBadge;
        if (view.badge !== badge) view.setBadge(badge);
        send.disabled = !online || busy || current?.loading || current?.session.active;
        stop.disabled = !online || busy || !current?.activeRequest || current.stopping;
        for (const row of approvals.values())
          for (const control of row.controls) control.disabled = !online || busy;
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
        if (!text.trim() || send.disabled) return;
        if (draft?.text !== text) draft = { id: requestId(), text };
        if (await command("send", draft) && !signal.aborted) {
          if (composer.value === text) composer.value = "";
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
      return () => lifetime.abort();
    },
  };
}
