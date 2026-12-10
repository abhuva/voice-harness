import { display } from "./bases_render.js";
import { element } from "./view.js";

let sprite;

function icons() {
  sprite ??= fetch("/vendor/lucide-bases.svg")
    .then(response => {
      if (!response.ok) throw new Error("Icon sprite is unavailable.");
      return response.text();
    })
    .then(text => {
      const document = new DOMParser().parseFromString(text, "image/svg+xml");
      if (document.documentElement.localName !== "svg") throw new Error("Invalid icon sprite.");
      return document;
    })
    .catch(() => { sprite = undefined; return null; });
  return sprite;
}

export function renderBaseMap(target, data, open) {
  const controller = new AbortController();
  const frame = element("iframe", "bases-map-frame");
  frame.title = "Base map";
  frame.setAttribute("sandbox", "allow-scripts");
  frame.referrerPolicy = "no-referrer";
  frame.style.height = `${data.layout.mapHeight}px`;
  const rows = new Map(data.rows.filter(row => row.marker).map((row, id) => [id, row]));
  window.addEventListener("message", event => {
    if (event.source !== frame.contentWindow || event.origin !== "null") return;
    if (event.data?.type === "bases-map-ready") {
      frame.dataset.state = event.data.rendered === true ? "interactive" : "list";
      return;
    }
    if (event.data?.type !== "bases-map-open") return;
    const row = rows.get(event.data.id);
    if (row && !row.attachment) open(row.path);
  }, { signal: controller.signal });
  frame.addEventListener("load", async () => {
    const document = await icons();
    if (controller.signal.aborted) return;
    const symbols = {};
    for (const { marker: { icon } } of rows.values()) {
      if (typeof icon !== "string" || !/^[a-z0-9-]{1,60}$/.test(icon) || Object.hasOwn(symbols, icon)) continue;
      const symbol = document?.getElementById(icon);
      if (symbol) symbols[icon] = [...symbol.children].map(node => [node.localName,
        Object.fromEntries([...node.attributes].map(attribute => [attribute.name, attribute.value]))]);
    }
    frame.contentWindow.postMessage({ type: "bases-map", layout: data.layout, icons: symbols,
      markers: [...rows].map(([id, row]) => ({ id, ...row.marker, open: !row.attachment,
        title: display(row.values[0]) || row.path.split("/").at(-1),
        properties: row.values.slice(1).map((value, index) => [data.columns[index + 1].label, display(value)]) })) }, "*");
  }, { signal: controller.signal });
  frame.src = "/bases_map_frame.html";
  target.replaceChildren(frame);
  target.className = "bases-tiles";
  return () => { controller.abort(); frame.remove(); };
}
