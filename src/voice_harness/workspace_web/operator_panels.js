import { choiceList, element, localTime } from "./view.js";
import { action, button, choice, details, field, offlineSummary, picker, status, transcript } from "./operator_forms.js";

const key = JSON.stringify;
const WORKER_DEFAULT = "worker-default";

export const jevos = {
  title: "JevOS", icon: "◫", fullWidth: 310, offline: true,
  indicator: (_snapshot, state) => state.operator?.decision.busy ? "Active" : "",
  compact(root, _snapshot, state) {
    const data = state.operator?.decision;
    offlineSummary(root, "JevOS", state, [["Scoring", data?.enabled ? "On" : "Off"],
      ["Status", data?.status], ["Recent scores", data?.scores.length]]);
  },
  mount(root, store) {
    const error = status(root);
    error.classList.add("feedback");
    const run = action(store, error);
    const stateLabel = status(root);
    const form = element("fieldset", "voice-fields");
    form.disabled = true;
    const enabled = field(form, "Enable Jevos decision scoring", "checkbox");
    const backend = field(form, "Scoring device", "select");
    const directory = field(form, "Jevos CPU installation folder");
    const folderRow = element("div", "voice-actions");
    form.append(folderRow);
    const browse = button(folderRow, "Browse…", picker(folderRow, "jevos-folder", { webkitdirectory: true }, result => {
      if (result.path) directory.value = result.path;
    }));
    const routed = field(form, "Routed device", "select");
    const questions = field(form, "Yes/no questions, one per line", "textarea", { rows: 5 });
    const restore = button(form, "Restore default questions", () => { questions.value = data.defaults.join("\n"); });
    const worker = details(form, "Worker Jevos defaults");
    const workerModel = field(worker, "Worker device", "select");
    const read = button(worker, "Reload worker defaults", () => run("decision_worker_read", { target: data.route.target }));
    const saveWorker = button(worker, "Save worker defaults", () => run("decision_worker_save", {
      target: data.route.target, revision: data.route.defaults.revision, choice: { offer: JSON.parse(workerModel.value) },
    }));
    const save = button(form, "Save Jevos settings", async () => {
      const mode = ready && data.route && routed.value ?
        (routed.value === WORKER_DEFAULT ? WORKER_DEFAULT : { offer: JSON.parse(routed.value) }) : null;
      const result = await run("decision_save", { enabled: enabled.checked, target: data.route?.target ?? null,
        directory: ready ? directory.value : data.directory,
        questions: ready ? questions.value.split("\n").map(line => line.trim()).filter(Boolean) : data.questions,
        backend: ready ? backend.value : data.backend, choice: mode });
      if (result !== undefined) error.textContent = "Jevos settings saved.";
    }, true);
    save.disabled = true;
    root.append(form);
    const h = element("h3", "", "Scores");
    const chart = element("div", "table-scroll");
    chart.setAttribute("aria-label", "Jevos score heatmap");
    chart.tabIndex = 0;
    root.append(h, chart);
    let data, available, ready, baseline, workerBaseline, plotted;
    function fields() {
      if (!data) return;
      const remote = !!data.route;
      backend.parentElement.hidden = directory.parentElement.hidden = folderRow.hidden = remote;
      routed.parentElement.hidden = !remote;
      enabled.disabled = !available || (!ready && !data.enabled);
      save.disabled = !ready && !(available && data.enabled && !enabled.checked);
      backend.disabled = routed.disabled = workerModel.disabled = !ready;
      directory.disabled = browse.disabled = !ready || !enabled.checked || backend.value !== "cpu";
      questions.disabled = restore.disabled = !ready || !enabled.checked;
    }
    enabled.addEventListener("change", fields);
    backend.addEventListener("change", fields);
    workerModel.addEventListener("change", () => {
      saveWorker.disabled = !ready || !data?.route?.editable || !workerModel.value;
    });

    function renderChart(rows, prompts) {
      const payload = key([rows, prompts]);
      if (payload === plotted) return;
      plotted = payload;
      if (!rows.length) {
        chart.replaceChildren(element("p", "muted", "Scores appear after Jevos processes three complete messages."));
        return;
      }
      const follow = chart.scrollWidth - chart.clientWidth - chart.scrollLeft < 20;
      const previous = chart.scrollLeft;
      const labels = [...new Set([...prompts, ...rows.flatMap(row => Object.keys(row.probabilities))])];
      const table = element("table", "decision-heatmap");
      const heading = table.createTHead().insertRow();
      heading.append(element("th", "", "Question"));
      for (const row of rows) {
        const th = element("th", "", localTime(row.observed));
        th.title = localTime(row.observed, true);
        th.scope = "col";
        heading.append(th);
      }
      const body = table.createTBody();
      for (const question of labels) {
        const tr = body.insertRow();
        const label = element("th", "", question);
        label.scope = "row";
        tr.append(label);
        for (const row of rows) {
          const value = row.probabilities[question];
          const cell = tr.insertCell();
          if (typeof value !== "number") continue;
          cell.textContent = Math.round(value * 100) + "%";
          cell.style.backgroundColor = `hsl(204 60% ${96 - value * 61}%)`;
          cell.style.color = value >= .68 ? "white" : "#101c25";
          cell.title = `${localTime(row.observed, true)}\n${question}\nP(yes) ${(value * 100).toFixed(1)}% · ${row.model}`;
        }
      }
      chart.replaceChildren(table);
      chart.scrollLeft = follow ? chart.scrollWidth : previous;
    }

    return (_snapshot, state) => {
      data = state.operator?.decision;
      available = !!(data && !state.operatorPending && !state.saving);
      ready = available && !state.operator.session.controls.busy;
      form.disabled = !available;
      if (!data) {
        stateLabel.textContent = "Start the harness to configure Jevos.";
        return;
      }
      const route = data.route;
      const next = key([data.enabled, data.questions, data.directory, data.backend, route?.target, route?.saved]);
      const changed = baseline !== next;
      baseline = next;
      const selected = route?.saved === WORKER_DEFAULT ? WORKER_DEFAULT : route?.saved ? key(route.saved.offer) : "";
      if (changed) {
        enabled.checked = data.enabled;
        directory.value = data.directory;
        questions.value = data.questions.join("\n");
      }
      const devices = Object.entries(data.devices);
      if (changed) choiceList(backend, devices, data.backend);
      else choice(backend, devices, data.backend);
      const offers = route?.offers.map(offer => [key(offer), (data.devices[offer.backend] ?? offer.backend)]) ?? [];
      const options = [["", "Keep saved routed device"], ...offers];
      if (route?.defaults && offers.some(([id]) => id === key(route.defaults.choice.offer))) {
        options.unshift([WORKER_DEFAULT, "Use worker default"]);
      }
      if (changed) choiceList(routed, options, options.some(([id]) => id === selected) ? selected : "");
      else choice(routed, options);
      worker.parentElement.hidden = !route?.defaults;
      read.disabled = !ready || !route?.reachable;
      if (route?.defaults) {
        const revision = key([route.target, route.defaults]);
        const selected = key(route.defaults.choice.offer);
        if (workerBaseline !== revision) choiceList(workerModel, offers, selected);
        else choice(workerModel, offers, selected);
        workerBaseline = revision;
      }
      saveWorker.disabled = !ready || !route?.editable || !workerModel.value;
      stateLabel.textContent = ["Saved · " + (data.enabled ? "On" : "Off"), route?.name ?? data.devices[data.backend],
        data.error || data.status].filter(Boolean).join(" · ");
      fields();
      renderChart(data.scores, data.questions);
    };
  },
};

export const hermesChat = {
  title: "Hermes Chat", icon: "✦", fullWidth: 300, offline: true,
  indicator: (_snapshot, state) => state.operator?.hermes.run_id ? "Active" : "",
  compact(root, _snapshot, state) {
    offlineSummary(root, "Hermes Chat", state, [["Status", state.operator?.hermes.status ?? "Ready"]]);
  },
  mount(root, store) {
    const feedback = status(root);
    feedback.classList.add("feedback");
    const run = action(store, feedback);
    const history = element("div", "operator-transcript");
    history.setAttribute("aria-label", "Hermes chat history");
    history.tabIndex = 0;
    root.append(history);
    const pages = element("div", "voice-actions");
    root.append(pages);
    const older = button(pages, "Older messages", async () => {
      const request = ++navigation;
      const data = await run("hermes_page", (page ?? hermes).before);
      if (data && hermes && request === navigation) { page = data; renderHistory(); history.scrollTop = 0; }
    });
    const latest = button(pages, "Latest messages", () => { navigation++; page = null; renderHistory(); });
    const activity = details(root, "Run activity");
    activity.parentElement.open = true;
    const activityText = element("pre", "operator-pre");
    activity.append(activityText);
    const phase = status(root);
    const prompt = field(root, "Message Hermes", "textarea", { rows: 2, maxLength: 12000 });
    const row = element("div", "voice-actions");
    root.append(row);
    const send = button(row, "Send", async () => {
      const draft = prompt.value;
      if (await run("hermes_send", draft) !== undefined) {
        if (prompt.value === draft) prompt.value = "";
        navigation++;
        page = null;
        renderHistory();
      }
    }, true);
    const stop = button(row, "Stop run", () => run("hermes_cancel"));
    const check = button(row, "Check run", () => run("hermes_check"));
    const acknowledge = button(row, "I checked Hermes", () => run("hermes_ack"));
    button(row, "Hermes Settings", () => store.openPanel("hermesSettings"));
    let hermes, page, waiting;
    let navigation = 0;
    for (const control of [send, stop, check, acknowledge, prompt, older, latest]) control.disabled = true;
    function enableSend() {
      send.disabled = !hermes?.editable || waiting || !prompt.value.trim();
    }
    prompt.addEventListener("input", enableSend);
    prompt.addEventListener("keydown", event => {
      if (event.key === "Enter" && (event.ctrlKey || event.metaKey)) {
        event.preventDefault();
        send.click();
      }
    });
    function renderHistory() {
      if (!hermes) return;
      const selected = page ?? hermes;
      transcript(history, selected.turns.flatMap(turn => [
        { speaker: "You", body: turn.prompt },
        ...(turn.reply ? [{ speaker: "Hermes", body: turn.reply, status: turn.truncated ? "Preview" : "" }] : []),
        ...(["pending", "completed"].includes(turn.status) ? [] : [{ speaker: "System", body: turn.status }]),
      ]), key(selected.turns));
      older.hidden = selected.before === null;
      latest.hidden = !page;
    }

    return (_snapshot, state) => {
      hermes = state.operator?.hermes;
      waiting = state.operatorPending;
      enableSend();
      prompt.disabled = !hermes;
      stop.disabled = check.disabled = !hermes?.run_id || hermes.busy || waiting;
      acknowledge.disabled = waiting;
      acknowledge.hidden = !hermes?.acknowledge;
      older.disabled = !hermes || waiting;
      latest.disabled = !hermes;
      phase.textContent = hermes?.status ?? "Start the harness to reach Hermes.";
      if (hermes) {
        renderHistory();
        activityText.textContent = hermes.activity.join("\n");
      }
    };
  },
};

export const hermesSettings = {
  title: "Hermes Settings", icon: "⚙", fullWidth: 285, fullHeight: 160, offline: true,
  indicator: () => "",
  compact(root, _snapshot, state) {
    offlineSummary(root, "Hermes Settings", state, [["API origin", state.operator?.hermes.origin]]);
  },
  mount(root, store) {
    const feedback = status(root);
    feedback.classList.add("feedback");
    const run = action(store, feedback);
    const origin = field(root, "API origin", "url");
    status(root, "Use the local Hermes launcher or set HERMES_API_KEY in the host’s .env for a separate gateway.");
    const row = element("div", "voice-actions");
    root.append(row);
    const save = button(row, "Save settings", () => run("hermes_save", origin.value.trim()), true);
    const test = button(row, "Test connection", () => run("hermes_test"));
    button(row, "Hermes Chat", () => store.openPanel("hermesChat"));
    const connection = status(root);
    let baseline;
    origin.disabled = save.disabled = test.disabled = true;
    return (_snapshot, state) => {
      const data = state.operator?.hermes;
      origin.disabled = save.disabled = !data?.editable || state.operatorPending;
      test.disabled = !data || data.testing || state.operatorPending;
      if (data && baseline !== data.origin) {
        baseline = data.origin;
        origin.value = data.origin;
      }
      connection.textContent = data ? data.connection_status : "Start the harness to configure Hermes.";
    };
  },
};
