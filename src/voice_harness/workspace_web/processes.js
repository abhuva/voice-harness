import { button, status } from "./operator_forms.js";
import { element, localPanel, localTime, memory, percent, reconcile, setText } from "./view.js";

const measures = { cpu: ["CPU", percent], ram: ["RAM", memory], vram: ["Attributed VRAM", memory] };
const pollMs = 2000;

function uptime(at, started) {
  const age = Math.max(0, Math.floor(at - started));
  if (age < 60) return `${age}s uptime`;
  const minutes = Math.floor(age / 60);
  if (minutes < 60) return `${minutes}m uptime`;
  return `${Math.floor(minutes / 60)}h ${minutes % 60}m uptime`;
}

function measuredTotal(processes, metric) {
  const measured = processes.map(process => process[metric]).filter(Number.isFinite);
  return { value: measured.length ? measured.reduce((sum, value) => sum + value, 0) : null,
    partial: measured.length > 0 && measured.length < processes.length };
}

function orderByMetric(a, b, metric, direction) {
  const left = a.totals[metric].value, right = b.totals[metric].value;
  if (left === null || right === null) return Number(left === null) - Number(right === null);
  return direction * (left - right);
}

export function processPanel(request) {
  return localPanel("Processes", "≡", (panel, signal) => {
    const toolbar = element("div", "process-toolbar");
    toolbar.append(element("strong", "", "This machine"));
    const refresh = button(toolbar, "Refresh", () => void read());
    panel.append(toolbar);
    const message = status(panel, "Reading local processes…");
    const sampled = element("p", "muted process-sampled");
    const scroller = element("div", "process-scroll");
    const table = element("table", "process-table");
    table.setAttribute("aria-label", "Voice Harness processes on this machine");
    const headings = table.createTHead().insertRow();
    const header = label => {
      const th = element("th", "", label);
      th.scope = "col";
      headings.append(th);
      return th;
    };
    header("Process");
    header("State");
    header("PID");
    const sortHeaders = new Map(Object.entries(measures).map(([metric, [label]]) => {
      const th = header("");
      const control = button(th, label, () => {
        direction = sort === metric ? -direction : -1;
        sort = metric;
        render();
      });
      return [metric, { th, control, label }];
    }));
    const rows = table.createTBody();
    scroller.append(table);
    panel.append(sampled, scroller);
    scroller.hidden = true;

    const expanded = new Set(), nodes = new Map(), rowFields = new WeakMap();
    let sort = "ram", direction = -1, groups = [], at, timer, busy = false;

    function render() {
      for (const [metric, { th, control, label }] of sortHeaders) {
        const selected = sort === metric;
        th.setAttribute("aria-sort", selected ? (direction < 0 ? "descending" : "ascending") : "none");
        setText(control, label + (selected ? (direction < 0 ? " ↓" : " ↑") : ""));
      }
      const items = [...groups].sort((a, b) => orderByMetric(a, b, sort, direction) || a.name.localeCompare(b.name))
        .flatMap(group => [{ ...group, group: true, id: `group:${group.id}`, key: group.id },
          ...(expanded.has(group.id) ? group.processes : [])]);
      reconcile(rows, items, nodes, item => item.id, createRow, updateRow);
      scroller.hidden = !groups.length;
    }

    function createRow(item) {
      const row = element("tr", item.group ? "process-group" : "process-child");
      const nameCell = row.insertCell();
      const name = item.group ? button(nameCell, "", () => {
        if (expanded.has(item.key)) expanded.delete(item.key);
        else expanded.add(item.key);
        render();
      }) : element("span", "process-name");
      if (!item.group) nameCell.append(name);
      const details = element("small", "process-details");
      nameCell.append(details);
      rowFields.set(row, { name, details, cells: Array.from({ length: 5 }, () => row.insertCell()) });
      return row;
    }

    function updateRow(row, item) {
      const entry = rowFields.get(row);
      const [state, pid, ...stats] = entry.cells;
      setText(entry.name, item.name);
      setText(state, item.state);
      if (item.group) {
        const open = expanded.has(item.key);
        entry.name.setAttribute("aria-expanded", String(open));
        entry.name.dataset.open = String(open);
        const count = item.processes.length;
        setText(entry.details, [`${count} ${count === 1 ? "process" : "processes"}`,
          uptime(at, item.processes[0].started), item.notice]
          .filter(Boolean).join(" · "));
        setText(pid, count === 1 ? item.processes[0].pid : "—");
      } else {
        row.style.setProperty("--process-depth", Math.min(item.depth, 6));
        setText(pid, item.pid);
        setText(entry.details, [...item.details, item.image, `Started ${localTime(item.started, true)}`]
          .filter(Boolean).join(" · "));
      }
      for (const [index, [metric, [, format]]] of Object.entries(measures).entries()) {
        const cell = stats[index];
        const value = item.group ? item.totals[metric].value : item[metric];
        const partial = item.group && item.totals[metric].partial;
        setText(cell, format(value) + (partial ? " *" : ""));
        cell.title = partial ? "Partial total. Some processes have unavailable readings."
          : metric === "ram" && item.group ? "Sum of process working sets. Shared pages may appear in multiple processes."
          : metric === "vram" ? "Windows process attribution. See adapter VRAM in use for device-wide memory consumption." : "";
      }
    }

    async function read() {
      if (busy || signal.aborted) return;
      clearTimeout(timer);
      busy = refresh.disabled = true;
      try {
        const result = await request("/api/processes", undefined, false, signal);
        if (signal.aborted) return;
        at = result.at;
        groups = result.groups.map(group => ({ ...group, totals: Object.fromEntries(
          Object.keys(measures).map(metric => [metric, measuredTotal(group.processes, metric)])) }));
        const currentGroups = new Set(groups.map(group => group.id));
        for (const key of expanded) if (!currentGroups.has(key)) expanded.delete(key);
        const count = groups.reduce((total, group) => total + group.processes.length, 0);
        setText(message, result.state === "unavailable"
          ? (result.at ? "Process readings unavailable. Showing the last sample." : "Windows process readings unavailable.")
          : result.state === "sampling" ? "Reading local processes…"
            : `${count} ${count === 1 ? "process" : "processes"} · ${groups.length} ${groups.length === 1 ? "group" : "groups"}`);
        setText(sampled, result.at ? `Adapter VRAM in use ${memory(result.adapter_vram)} · Sampled ${localTime(result.at)}` : "");
        render();
      } catch (error) {
        if (!signal.aborted) setText(message, error.message || "Could not read local processes.");
      } finally {
        busy = refresh.disabled = false;
        if (!signal.aborted) timer = setTimeout(poll, pollMs);
      }
    }

    function poll() {
      if (panel.getClientRects().length && !document.hidden) void read();
      else timer = setTimeout(poll, pollMs);
    }

    signal.addEventListener("abort", () => clearTimeout(timer), { once: true });
    void read();
  }, { minSize: { width: 425, height: 300 }, className: "processes" });
}
