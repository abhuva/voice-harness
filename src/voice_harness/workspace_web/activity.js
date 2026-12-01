import { choiceList, element, localTime, seconds, summary } from "./view.js";

const periods = [15, 60, 300, 900, 3600];
const periodNames = ["15 seconds", "1 minute", "5 minutes", "15 minutes", "1 hour"];
const phase = span => /^(loading|preparing|opening|starting)/i.test(span.stage) ? "loading" :
  /^(waiting|listening|reserved|cancelling)/i.test(span.stage) ? "waiting" : "executing";
const elapsed = (span, now) => seconds(Math.max(0, (span.end ?? now) - span.start));
const outcome = span => span.outcome || (span.end == null ? "Active" : "Ended");

function details(span, now) {
  const dialog = document.getElementById("details");
  const fields = document.getElementById("detail-fields");
  const values = {
    Machine: span.machine, Module: span.module, Stage: span.stage,
    Started: localTime(span.start, true), Ended: localTime(span.end, true),
    Duration: elapsed(span, now), Outcome: outcome(span),
    Model: span.model, Job: span.job, Workflow: span.workflow, Turn: span.turn,
  };
  fields.replaceChildren(...Object.entries(values).flatMap(([label, value]) =>
    [element("dt", "", label), element("dd", "", value || "—")]));
  if (!dialog.open) dialog.showModal();
}

function activityIndicator(snapshot) {
  const count = snapshot.activity.filter(span => span.end == null).length;
  return count ? String(count) : "";
}

function activitySummary(root, snapshot, name) {
  const active = snapshot.activity.filter(span => span.end == null);
  const outcomes = snapshot.activity.filter(span => span.outcome).sort((a, b) => b.end - a.end);
  summary(root, name, [
    ["Active stages", String(active.length)],
    ["Running", active[0]?.module ?? "Idle"],
    ["Last outcome", outcomes[0]?.outcome ?? "—"],
  ]);
}

function toolbar() {
  const filters = element("div", "timeline-tools");
  const period = element("select");
  period.setAttribute("aria-label", "Time window");
  choiceList(period, periods.map((value, i) => [String(value), periodNames[i]]), "300");
  const machine = element("select");
  machine.setAttribute("aria-label", "Filter by machine");
  choiceList(machine, [["", "All machines"]], "");
  const legend = element("div", "legend");
  for (const [label, type] of [["Loading", "loading"], ["Waiting", "waiting"], ["Executing", "executing"]]) {
    legend.append(element("span", type, label));
  }
  filters.append(period, machine, legend);
  return { filters, period, machine };
}

function timelineGrid(snapshot, period, machine) {
  const end = snapshot.at;
  const start = end - period;
  const axis = element("div", "timeline-axis");
  for (let i = 0; i <= 4; i++) {
    axis.append(element("span", "", i === 4 ? "Now" : localTime(start + period * i / 4)));
  }
  const grid = element("div", "timeline-grid");
  const scale = at => Math.max(0, Math.min(1, (at - start) / period)) * 100;
  const laneMap = new Map();
  for (const span of [...snapshot.activity].sort((a, b) => a.start - b.start)) {
    if ((machine && span.node !== machine) || (span.end ?? end) < start) continue;
    const key = `${span.machine} · ${span.module}`;
    if (!laneMap.has(key)) laneMap.set(key, []);
    laneMap.get(key).push(span);
  }
  const rows = [...laneMap].sort(([a], [b]) => a.localeCompare(b)).map(([label, spans]) => {
    const row = element("div", "timeline-lane");
    const laneLabel = element("span", "lane-label truncate", label);
    laneLabel.title = label;
    const track = element("div", "timeline-track");
    const occupied = [];
    for (const span of spans) {
      const stop = span.end ?? end;
      const x = scale(span.start);
      const finish = Math.max(x + 0.9, scale(stop));
      let level = occupied.findIndex(right => right <= x);
      if (level < 0) level = occupied.length;
      occupied[level] = finish;
      const bar = element("button", `timeline-bar ${phase(span)}`, finish - x >= 12 ? span.stage : "");
      bar.type = "button";
      bar.dataset.span = span.id;
      bar.style.left = `${Math.min(x, 99.1)}%`;
      bar.style.width = `${Math.min(finish - x, 100 - Math.min(x, 99.1))}%`;
      bar.style.top = `${level * 23 + 4}px`;
      bar.title = `${span.stage} · ${elapsed(span, end)} · ${outcome(span)}`;
      bar.setAttribute("aria-label", `${label}: ${bar.title}`);
      bar.addEventListener("click", () => details(span, end));
      track.append(bar);
    }
    track.style.minHeight = `${occupied.length * 23 + 6}px`;
    row.append(laneLabel, track);
    return row;
  });
  grid.append(axis, ...(rows.length ? rows : [element("p", "empty", "No activity in this time window.")]));
  return grid;
}

export const timeline = {
  title: "Timeline",
  icon: "≋",
  fullWidth: 475,
  indicator: activityIndicator,
  compact: (root, snapshot) => activitySummary(root, snapshot, "Timeline"),
  mount(root) {
    const { filters, period, machine } = toolbar();
    const display = element("div", "timeline-display");
    root.append(filters, display);
    let snapshot;
    function render() {
      if (!snapshot) return;
      const selection = machine.value;
      const options = [...new Map(snapshot.activity.map(span => [span.node, span.machine]))];
      options.sort((a, b) => a[1].localeCompare(b[1]));
      choiceList(machine, [["", "All machines"], ...options], options.some(([id]) => id === selection) ? selection : "");
      const focused = display.contains(document.activeElement) ? document.activeElement.dataset.span : null;
      display.replaceChildren(timelineGrid(snapshot, Number(period.value), machine.value));
      if (focused) display.querySelector(`[data-span="${CSS.escape(focused)}"]`)?.focus({ preventScroll: true });
    }
    period.addEventListener("change", render);
    machine.addEventListener("change", render);
    return next => {
      snapshot = next;
      render();
    };
  },
};

export const log = {
  title: "Log",
  icon: "☷",
  fullWidth: 290,
  indicator: activityIndicator,
  compact: (root, snapshot) => activitySummary(root, snapshot, "Activity log"),
  mount(root) {
    const entries = element("ol", "activity-log");
    const empty = element("p", "empty", "Waiting for activity.");
    root.append(empty, entries);
    const known = new Map();
    return snapshot => {
      const spans = [...snapshot.activity].sort((a, b) => b.start - a.start);
      empty.hidden = Boolean(spans.length);
      const ids = new Set(spans.map(span => span.id));
      for (const [id, row] of known) {
        if (!ids.has(id)) {
          row.item.remove();
          known.delete(id);
        }
      }
      for (const [index, span] of spans.entries()) {
        let row = known.get(span.id);
        if (!row) {
          const item = element("li");
          const button = element("button", "log-entry");
          button.type = "button";
          const top = element("div", "log-title");
          const bottom = element("div", "log-meta");
          const stamp = element("time", "", localTime(span.start));
          const stage = element("strong", "", span.stage);
          const source = element("span", "truncate", `${span.machine} · ${span.module}`);
          const status = element("span", "log-outcome");
          top.append(stamp, stage);
          bottom.append(source, status);
          button.append(top, bottom);
          item.append(button);
          row = { item, status, button };
          button.addEventListener("click", () => details(row.span, row.now));
          known.set(span.id, row);
        }
        row.span = span;
        row.now = snapshot.at;
        const label = `${outcome(span)} · ${elapsed(span, row.now)}`;
        if (row.status.textContent !== label) row.status.textContent = label;
        if (entries.children[index] !== row.item) entries.insertBefore(row.item, entries.children[index] ?? null);
      }
    };
  },
};
