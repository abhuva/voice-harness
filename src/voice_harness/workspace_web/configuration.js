import { choiceList, element, memory, summary } from "./view.js";

const capabilities = { stt: "Speech recognition", tts: "Speech synthesis", decision: "Jevos", completion: "Text completion" };

function field(label, control) {
  const root = element("label", "field");
  root.append(element("span", "", label), control);
  return root;
}

function feedback(root, submit) {
  const note = element("p", "feedback");
  note.setAttribute("role", "status");
  root.addEventListener("submit", async event => {
    event.preventDefault();
    note.textContent = "Saving…";
    note.dataset.kind = "";
    try {
      note.textContent = await submit();
    } catch (error) {
      note.dataset.kind = "error";
      note.textContent = error.message || "Could not save settings.";
    }
  });
  return note;
}

function workerCard(worker) {
  const result = element("article", "worker-card");
  const title = element("h3", "", worker.name);
  const subtitle = worker.local ? "This machine" : worker.status ? `${Math.round(worker.latency * 1000)} ms` : "";
  const details = [subtitle, worker.missed ? "Retrying worker check" : ""].filter(Boolean).join(" · ");
  result.append(title);
  if (details) result.append(element("p", "muted", details));
  if (!worker.status) {
    result.append(element("p", "notice", worker.error || "Worker unreachable."));
    return result;
  }
  const status = worker.status;
  const fields = element("dl", "catalogue");
  const key = offer => JSON.stringify(offer);
  const warm = new Set(status.warm.map(key));
  const failed = new Set((status.failed ?? []).map(key));
  for (const [kind, label] of Object.entries(capabilities)) {
    const allowed = worker.approved.includes(kind);
    const discovered = kind === "completion" ? status.discovered ?? [] : [];
    if (!allowed && kind !== "completion") continue;
    const offers = status.offers.filter(offer => offer.kind === kind);
    const state = !allowed ? "Approval required" : kind === "completion" && status.completion_stale ? "Inventory stale" :
      status.busy.includes(kind) ? "Busy" : offers.length || discovered.length ? "Available" : "No model advertised";
    const content = element("dd");
    content.append(element("span", "badge", state));
    if (allowed && (offers.length || discovered.length)) {
      const list = element("ul", "offer-list");
      const labels = discovered.length ? discovered.map(model =>
        [model.model, model.backend, model.source === "file" ? "Local file" : "Local server",
          model.reason || (model.busy ? "GPU reserved" : ""), model.capabilities?.includes("review") ? "Pi review" : ""]
          .filter(Boolean).join(" · ")) : offers.map(offer => [
        offer.model, offer.backend, failed.has(key(offer)) ? "Recent failure" : warm.has(key(offer)) ? "Warm" : "",
      ].filter(Boolean).join(" · "));
      for (const label of new Set(labels)) list.append(element("li", "", label));
      content.append(list);
    }
    fields.append(element("dt", "", label), content);
  }
  result.append(fields, element("p", "muted", `Free RAM ${memory(status.ram)} · Free VRAM ${memory(status.vram)}`));
  return result;
}

export const routing = {
  title: "Routing",
  icon: "⇄",
  fullWidth: 300,
  indicator: snapshot => snapshot.routing.discovery_error ? "!" : "",
  compact(root, snapshot) {
    const routing = snapshot.routing;
    summary(root, "Routing", Object.entries(capabilities).map(([kind, label]) =>
      [label, routing.options[kind].find(([id]) => id === routing.routes[kind])?.[1] ?? "Unavailable"]));
  },
  mount(root, store) {
    const form = element("form", "settings-form");
    const controls = Object.entries(capabilities).map(([kind, label]) => {
      const control = element("select");
      form.append(field(label, control));
      return [kind, control];
    });
    const button = element("button", "primary", "Save routing");
    button.disabled = true;
    const note = feedback(form, async () => {
      await store.save("/api/routing", Object.fromEntries(controls.map(([kind, select]) => [kind, select.value])));
      return "Routing saved for new work.";
    });
    form.append(button, note);
    const notice = element("p", "notice");
    const workers = element("div", "workers");
    root.append(form, notice, workers);
    let saved = {};
    let rendered;
    return (snapshot, state) => {
      const view = snapshot.routing;
      for (const [kind, select] of controls) {
        const active = view.routes[kind];
        const options = view.options[kind].map(row => [...row]);
        if (!options.some(([id]) => id === active)) options.push([active, "Saved placement unavailable"]);
        const current = saved[kind] === active && options.some(([id]) => id === select.value) ? select.value : active;
        choiceList(select, options, current);
      }
      saved = view.routes;
      button.disabled = !state.connected || state.saving || !view.editable;
      const message = view.discovery_error || view.notice || (!view.editable ? "Routing can be changed when the harness is idle." : "");
      notice.hidden = !message;
      notice.textContent = message;
      const key = JSON.stringify(view.nodes);
      if (rendered !== key) {
        rendered = key;
        workers.replaceChildren(...view.nodes.map(workerCard));
      }
    };
  },
};

function safeURL(value) {
  try {
    const url = new URL(value);
    if ((url.protocol === "https:" || url.protocol === "http:") && !url.username && !url.password) return url.href;
  } catch {
    // The host may not have enabled a gateway.
  }
  return "";
}

export const settings = {
  title: "Settings",
  icon: "⚙",
  fullWidth: 300,
  indicator: snapshot => snapshot.phone.error ? "!" : "",
  compact(root, snapshot) {
    const view = snapshot.phone;
    summary(root, "Phone settings", [
      ["Gateway", view.origin ? "Enabled" : "Disabled"],
      ["Playback", view.destinations.find(([, id]) => id === view.saved)?.[0] ?? "Unavailable"],
    ]);
  },
  mount(root, store) {
    const availability = element("p", "notice", "Waiting for phone settings.");
    const form = element("form", "settings-form");
    const link = element("input");
    const receiver = element("input");
    link.readOnly = receiver.readOnly = true;
    link.placeholder = receiver.placeholder = "Gateway disabled";
    const output = element("select");
    const save = element("button", "primary", "Save playback destination");
    save.disabled = true;
    const note = feedback(form, async () => {
      await store.save("/api/phone-output", output.value);
      return "Saved for the next phone call.";
    });
    const host = element("select");
    const open = element("a", "button quiet", "Open playback receiver");
    open.target = "_blank";
    open.rel = "noopener noreferrer";
    host.addEventListener("change", () => { open.href = safeURL(host.value); });
    const endpoints = element("section", "settings-form");
    endpoints.hidden = true;
    endpoints.append(field("Playback receiver host", host), open);
    form.append(field("Phone link", link), field("Playback receiver link", receiver),
      field("Play phone call replies on", output), save, note, endpoints);
    root.append(availability, form);
    let saved;
    return (snapshot, state) => {
      const view = snapshot.phone;
      const origin = safeURL(view.origin ?? "");
      availability.textContent = view.error || (origin ?
        origin.startsWith("https:") ? "Phone gateway is available through private Tailscale Serve."
          : "Phone gateway is available on this PC." : "Start the harness with -Phone to use the phone link.");
      if (link.value !== origin) link.value = origin;
      const receiverLink = origin ? new URL("listen", origin).href : "";
      if (receiver.value !== receiverLink) receiver.value = receiverLink;
      const options = view.destinations.map(([label, id]) => [id, label]);
      const selected = saved === view.saved && options.some(([id]) => id === output.value) ? output.value : view.saved;
      choiceList(output, options, selected);
      saved = view.saved;
      save.disabled = !state.connected || state.saving || !output.value;
      const receivers = view.endpoints.map(([label, url]) => [safeURL(url), label]).filter(([url]) => url);
      endpoints.hidden = !receivers.length;
      const preferred = receivers.some(([url]) => url === host.value) ? host.value : receivers[0]?.[0];
      choiceList(host, receivers, preferred ?? "");
      if (preferred) open.href = preferred;
    };
  },
};
