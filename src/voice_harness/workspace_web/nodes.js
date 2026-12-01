import { element, localTime, percent, summary } from "./view.js";

const TELEMETRY = {
  live: "Live telemetry",
  sampling: "Sampling",
  stale: "Stale telemetry",
  not_enrolled: "No enrolled worker",
  unreachable: "Worker unreachable",
  unsupported: "Worker update needed",
};

function capacity(label, name, used, stale, detail) {
  const root = element("div", `capacity${stale ? " stale" : ""}`);
  const title = element("div", "capacity-title");
  title.append(element("span", "caps", label), element("span", "truncate", name));
  root.append(title);
  if (used == null) {
    root.append(element("p", "muted", detail ?? "No telemetry"));
    return root;
  }
  const bar = element("div", "capacity-bar");
  bar.setAttribute("role", "meter");
  bar.setAttribute("aria-label", `${label} utilization`);
  bar.setAttribute("aria-valuemin", "0");
  bar.setAttribute("aria-valuemax", "100");
  bar.setAttribute("aria-valuenow", used);
  bar.setAttribute("aria-valuetext", `${percent(used)} used, ${percent(100 - used)} available`);
  const usedBar = element("span", "used");
  usedBar.style.width = `${Math.min(100, Math.max(0, used))}%`;
  bar.append(usedBar);
  const labels = element("div", "capacity-values");
  labels.append(element("span", "", `${percent(used)} used`),
    element("span", "", `${percent(100 - used)} available`));
  root.append(bar, labels);
  if (detail) root.append(element("p", "muted", detail));
  return root;
}

function machine(row) {
  const card = element("article", "machine");
  const heading = element("header", "machine-header");
  const name = element("div");
  const title = element("h2", "", row.name);
  title.title = row.addresses?.join(" · ") || row.name;
  name.append(title);
  const presence = row.local ? "This PC" : row.registered ? "Inventory only" : row.state;
  name.append(element("p", "muted", [presence, row.details || row.worker].filter(Boolean).join(" · ")));
  const telemetry = row.telemetry || (row.sample ? "live" : "sampling");
  const badge = element("span", `badge ${telemetry === "live" ? "good" : telemetry === "stale" ? "warn" : ""}`,
    TELEMETRY[telemetry] || "Telemetry unavailable");
  badge.title = row.sample ? `Last sample ${localTime(row.sample.at, true)}` : `Last seen ${localTime(row.last_seen, true)}`;
  heading.append(name, badge);
  card.append(heading);
  const resources = element("div", "resources");
  const { cpu, gpus } = row.sample ?? {};
  const stale = ["stale", "unsupported", "unreachable"].includes(telemetry) || row.state === "Offline";
  resources.append(capacity("CPU", cpu?.name ?? "", cpu?.used, stale,
    cpu?.cores ? `${cpu.cores} logical CPUs` : undefined));
  const cards = element("div", "gpu-list");
  for (const gpu of gpus ?? []) {
    const free = gpu.vram_available;
    const total = gpu.vram_total;
    const vram = free != null && total != null ?
      `${Math.max(0, total - free).toLocaleString()} used / ${free.toLocaleString()} available / ${total.toLocaleString()} MiB VRAM` :
      "VRAM unavailable";
    cards.append(capacity("GPU", gpu.name, gpu.used, stale || gpu.stale,
      gpu.stale ? `${vram} · Last reading` : vram));
  }
  if (!cards.childElementCount) cards.append(capacity("GPU", "", null, stale));
  resources.append(cards);
  card.append(resources);
  if (row.last_seen) card.append(element("p", "last-seen", `Last seen ${localTime(row.last_seen, true)}`));
  return card;
}

export const nodes = {
  title: "Nodes",
  icon: "◈",
  fullHeight: 160,
  indicator(snapshot) {
    const count = snapshot.nodes.filter(row => row.telemetry === "stale" || row.telemetry === "unreachable").length;
    return count ? String(count) : "";
  },
  compact(root, snapshot) {
    summary(root, "Nodes", [
      ["Online", String(snapshot.nodes.filter(row => row.state === "Online").length)],
      ["Offline", String(snapshot.nodes.filter(row => row.state === "Offline").length)],
      ["Live telemetry", String(snapshot.nodes.filter(row => row.telemetry === "live").length)],
    ]);
  },
  mount(root) {
    const notice = element("p", "notice", "Waiting for machine readings.");
    const list = element("div", "machine-list");
    root.append(notice, list);
    let rendered;
    return snapshot => {
      const message = snapshot.inventory_error || (!snapshot.presence ? "Tailscale status unavailable. Showing known devices." : "");
      notice.hidden = !message;
      notice.textContent = message;
      const key = JSON.stringify(snapshot.nodes);
      if (key !== rendered) {
        rendered = key;
        list.replaceChildren(...snapshot.nodes.map(machine));
      }
    };
  },
};
