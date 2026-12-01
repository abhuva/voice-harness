import { element, localTime, percent, reconcile, setHidden, setText, summary } from "./view.js";

const TELEMETRY = {
  live: "Live telemetry",
  sampling: "Sampling",
  stale: "Stale telemetry",
  not_enrolled: "No enrolled worker",
  unreachable: "Worker unreachable",
  unsupported: "Worker update needed",
};

function attribute(node, name, value) {
  const text = String(value);
  if (node.getAttribute(name) !== text) node.setAttribute(name, text);
}

function capacity(label) {
  const root = element("div", "capacity");
  const title = element("div", "capacity-title");
  const name = element("span", "truncate");
  title.append(element("span", "caps", label), name);
  const bar = element("div", "capacity-bar");
  bar.setAttribute("role", "meter");
  bar.setAttribute("aria-label", `${label} utilization`);
  bar.setAttribute("aria-valuemin", "0");
  bar.setAttribute("aria-valuemax", "100");
  const usedBar = element("span", "used");
  bar.append(usedBar);
  const labels = element("div", "capacity-values");
  const usedLabel = element("span");
  const availableLabel = element("span");
  labels.append(usedLabel, availableLabel);
  const detail = element("p", "muted");
  root.append(title, bar, labels, detail);
  return { root, update(model, used, stale, description) {
    const known = used != null;
    root.classList.toggle("stale", stale);
    setText(name, model);
    setHidden(bar, !known);
    setHidden(labels, !known);
    if (known) {
      const reading = `${percent(used)} used`;
      const available = `${percent(100 - used)} available`;
      attribute(bar, "aria-valuenow", used);
      attribute(bar, "aria-valuetext", reading + ", " + available);
      const width = `${Math.min(100, Math.max(0, used))}%`;
      if (usedBar.style.width !== width) usedBar.style.width = width;
      setText(usedLabel, reading);
      setText(availableLabel, available);
    }
    const note = description ?? (known ? "" : "No telemetry");
    setText(detail, note);
    setHidden(detail, !note);
  } };
}

function machine() {
  const card = element("article", "machine");
  const heading = element("header", "machine-header");
  const name = element("div");
  const title = element("h2");
  const subtitle = element("p", "muted");
  const badge = element("span", "badge");
  name.append(title, subtitle);
  heading.append(name, badge);
  const resources = element("div", "resources");
  const cpu = capacity("CPU");
  const graphics = element("div", "gpu-list");
  const lastSeen = element("p", "last-seen");
  resources.append(cpu.root, graphics);
  card.append(heading, resources, lastSeen);
  const gpuNodes = new Map();
  const gpuViews = new WeakMap();
  return { card, update(row) {
    setText(title, row.name);
    attribute(title, "title", row.addresses?.join(" · ") || row.name);
    const presence = row.local ? "This PC" : row.registered ? "Inventory only" : row.state;
    setText(subtitle, [presence, row.details || row.worker].filter(Boolean).join(" · "));
    const telemetry = row.telemetry || (row.sample ? "live" : "sampling");
    setText(badge, TELEMETRY[telemetry] || "Telemetry unavailable");
    badge.classList.toggle("good", telemetry === "live");
    badge.classList.toggle("warn", telemetry === "stale");
    attribute(badge, "title", row.sample ? `Last sample ${localTime(row.sample.at, true)}` :
      `Last seen ${localTime(row.last_seen, true)}`);
    const sample = row.sample;
    const stale = ["stale", "unsupported", "unreachable"].includes(telemetry) || row.state === "Offline";
    cpu.update(sample?.cpu?.name, sample?.cpu?.used, stale,
      sample?.cpu?.cores ? `${sample.cpu.cores} logical CPUs` : undefined);
    const gpus = sample?.gpus?.length ? sample.gpus : [{}];
    reconcile(graphics, gpus, gpuNodes, (gpu, index) => gpu.id ?? index, () => {
      const view = capacity("GPU");
      gpuViews.set(view.root, view);
      return view.root;
    }, (item, gpu) => {
      const free = gpu.vram_available;
      const total = gpu.vram_total;
      const vram = free != null && total != null ?
        `${Math.max(0, total - free).toLocaleString()} used / ${free.toLocaleString()} available / ${total.toLocaleString()} MiB VRAM` :
        gpu.name ? "VRAM unavailable" : undefined;
      gpuViews.get(item).update(gpu.name, gpu.used, stale || Boolean(gpu.stale),
        gpu.stale ? `${vram} · Last reading` : vram);
    });
    setHidden(lastSeen, !row.last_seen);
    if (row.last_seen) setText(lastSeen, `Last seen ${localTime(row.last_seen, true)}`);
  } };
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
    const cards = new Map();
    const views = new WeakMap();
    return snapshot => {
      const message = snapshot.inventory_error || (!snapshot.presence ? "Tailscale status unavailable. Showing known devices." : "");
      setHidden(notice, !message);
      setText(notice, message);
      reconcile(list, snapshot.nodes, cards,
        row => JSON.stringify([row.local, row.name, row.addresses]), () => {
          const view = machine();
          views.set(view.card, view);
          return view.card;
        }, (card, row) => views.get(card).update(row));
    };
  },
};
