import { choiceList, element, summary } from "./view.js";

const WORKER_DEFAULT = "worker-default";
const devices = { cpu: "CPU", vulkan: "GPU (Vulkan)", cuda: "GPU (CUDA)" };
const json = JSON.stringify;

function field(parent, label, type, options = {}) {
  const wrapper = element("label", type === "checkbox" ? "voice-check" : "field");
  const input = element(type === "select" || type === "textarea" ? type : "input");
  if (input.tagName === "INPUT") input.type = type;
  Object.assign(input, options);
  wrapper.append(input);
  if (type === "checkbox") wrapper.append(document.createTextNode(label));
  else wrapper.prepend(document.createTextNode(label));
  parent.append(wrapper);
  return input;
}

function numbers(root, definitions) {
  return Object.fromEntries(definitions.map(([key, label, min, max, step = 1]) =>
    [key, field(root, label, "number", { min, max, step, required: true })]));
}

function voiceForm(root, store, titles) {
  const form = element("form", "settings-form voice-form");
  const fields = element("fieldset", "voice-fields");
  fields.disabled = true;
  const notice = element("p", "muted");
  const operation = element("p", "muted");
  const error = element("p", "feedback");
  const progress = element("progress");
  progress.hidden = true;
  progress.setAttribute("aria-label", "Voice operation progress");
  error.dataset.kind = "error";
  error.role = operation.role = "status";
  const actions = element("div", "voice-actions");
  const cancel = button("Cancel operation", () => send("stop_voice", active?.id));
  cancel.hidden = true;
  form.append(notice, fields, actions, error, operation, progress, cancel);
  form.addEventListener("submit", event => event.preventDefault());
  root.append(form);
  let active;
  let enabled = false;

  async function send(command, data, validate = false) {
    if (validate && !form.reportValidity()) return;
    error.textContent = "";
    try {
      await store.save("/api/voice/" + command, data);
    } catch (failure) {
      error.textContent = failure.message;
    }
  }

  function button(label, run, primary = false) {
    const control = element("button", primary ? "primary" : "quiet", label);
    control.type = "button";
    control.addEventListener("click", run);
    return control;
  }

  const buttons = [];
  function action(label, run, primary = false) {
    const control = button(label, run, primary);
    buttons.push(control);
    actions.append(control);
    return control;
  }

  function update(snapshot, state) {
    const voice = snapshot?.voice;
    enabled = !!(state.connected && !state.saving && voice?.editable);
    fields.disabled = !enabled;
    for (const button of buttons) button.disabled = !enabled;
    active = voice?.operation;
    const relevant = titles.includes(active?.label);
    const count = active?.progress ? `${active.progress[0]} of ${active.progress[1]} ${active.progress[2]}` : "";
    const progressText = count && !active.stage?.includes(count) ? ` · ${count}` : "";
    const status = relevant ? (active.stage ?? "") + progressText : "";
    if (operation.textContent !== status) operation.textContent = status;
    cancel.hidden = !(relevant && active.busy);
    cancel.disabled = !state.connected || state.saving || active?.stage?.startsWith("Stopping");
    progress.hidden = !(relevant && active.busy);
    if (!progress.hidden && active.progress?.[1] > 0) {
      progress.max = active.progress[1];
      progress.value = active.progress[0];
    } else progress.removeAttribute("value");
    notice.textContent = state.connected && voice ? "" : "Start the harness to edit voice settings.";
    return voice;
  }

  return { fields, action, send, update, error, notice, enabled: () => enabled };
}

function offerLabel(offer, labels) {
  return `${labels[offer.model] ?? offer.model} · ${devices[offer.backend] ?? offer.backend}`;
}

function routedForm(parent, title, ui, type, read, optionsFor, sendChoice, labels) {
  const details = element("details", "voice-worker");
  details.append(element("summary", "", title));
  const select = field(details, "Worker selection", "select");
  const amount = field(details, type === "sst" ? "Worker CPU threads" : "Worker temperature", "number",
    type === "sst" ? { min: 1, max: 16, step: 1 } : { min: 0, max: 1, step: "any" });
  const actions = element("div", "voice-actions");
  const reload = element("button", "quiet", "Reload worker defaults");
  const save = element("button", "quiet", "Save worker defaults");
  reload.type = save.type = "button";
  actions.append(reload, save);
  details.append(actions);
  parent.append(details);
  let route, baseline, options;
  reload.addEventListener("click", () => ui.send("read_worker_" + type, { target: route.target }));
  save.addEventListener("click", () => {
    if (!select.value || !amount.reportValidity()) return;
    ui.send("save_worker_" + type, {
      target: route.target, revision: route.defaults.revision, choice: sendChoice(select.value, amount.valueAsNumber),
    });
  });
  select.addEventListener("change", () => {
    if (type === "tts") amount.value = route.voices.find(item => json(item.choice.offer) === select.value)?.choice.temperature ?? .3;
    save.disabled = !route?.editable || !optionsFor(route, labels).some(([id]) => id === select.value);
  });
  return value => {
    route = value;
    details.hidden = !route?.defaults;
    select.disabled = amount.disabled = !route?.editable;
    reload.disabled = !route?.reachable;
    save.disabled = !route?.editable || !select.value;
    if (!route?.defaults) return;
    const choice = route.defaults.choice;
    const key = json([route.target, route.defaults]);
    const changed = key !== baseline;
    baseline = key;
    options = optionsFor(route, labels);
    const saved = json(choice.offer);
    if (!options.some(([id]) => id === saved)) options.push([saved, "Saved worker selection unavailable"]);
    choiceList(select, options, changed ? saved : select.value);
    if (changed) amount.value = read(choice);
    save.disabled = !route.editable || !optionsFor(route, labels).some(([id]) => id === select.value);
  };
}

function showSaved(control, name, changed) {
  control.textContent = "Saved for calls · " + name + (changed ? " · Unsaved changes" : "");
}

function recognitionOptions(route, labels) {
  return route.offers.map(offer => [json(offer), offerLabel(offer, labels)]);
}

export const sst = {
  title: "SST", icon: "◖", fullWidth: 285, offline: true,
  indicator: snapshot => snapshot?.voice?.operation.label === "Worker SST settings" && snapshot.voice.operation.busy ? "Active" : "",
  compact(root, snapshot) {
    const config = snapshot?.voice?.sst;
    summary(root, "SST", [["Placement", config?.route?.name ?? (config ? "This PC" : "Host offline")],
      ["Recognizer", config?.models[config.saved.model] ?? "—"]]);
  },
  mount(root, store) {
    const ui = voiceForm(root, store, ["Worker SST settings"]);
    const stateLabel = element("p", "muted");
    const model = field(ui.fields, "Recognizer", "select");
    const backend = field(ui.fields, "Recognition device", "select");
    const choice = field(ui.fields, "Routed recognizer and device", "select");
    const values = numbers(ui.fields, [
      ["threads", "CPU threads", 1, 16], ["threshold", "Speech threshold (dBFS)", -80, -5],
      ["chunk", "Pause to transcribe a chunk (s)", .1, 10, .1],
      ["paragraph", "Pause for a new paragraph (s)", .1, 10, .1],
      ["finish", "Pause to finish (s)", .1, 10, .1], ["stt_idle", "Unload after silence (s)", 1, 3600],
      ["barge_in", "Speech needed to interrupt (s)", .1, 10, .1],
    ]);
    const toggles = {
      stt_on_demand: field(ui.fields, "Load recognizer on demand and unload after silence", "checkbox"),
      interrupt: field(ui.fields, "Interrupt Kindroid replies by speaking", "checkbox"),
      strict_memory: field(ui.fields, "Wait for estimated RAM before starting speech work", "checkbox"),
    };
    const worker = routedForm(ui.fields, "Worker SST defaults", ui, "sst",
      item => item.threads, recognitionOptions, (offer, threads) => ({ offer: JSON.parse(offer), threads }));
    ui.fields.append(stateLabel);
    let config, baseline;
    const save = ui.action("Save SST settings", () => ui.send("save_sst", draft(), true), true);

    function draft() {
      const { strict_memory, ...checks } = toggles;
      const call = { ...config.saved, ...Object.fromEntries(Object.entries(values)
        .map(([key, value]) => [key, value.valueAsNumber])) };
      if (!config.route) Object.assign(call, { model: model.value, stt_backend: backend.value });
      for (const [key, input] of Object.entries(checks)) call[key] = input.checked;
      const selection = config.route && choice.value === WORKER_DEFAULT ? WORKER_DEFAULT :
        config.route && choice.value ? { offer: JSON.parse(choice.value), threads: call.threads } : null;
      return { call, strict_memory: strict_memory.checked, target: config.route?.target ?? null, choice: selection };
    }

    function presentation() {
      if (!config) return;
      const route = config.route;
      const fluid = model.value === "fluid-speech-pro";
      if (!fluid && !route) backend.value = "cpu";
      backend.disabled = !fluid;
      model.parentElement.hidden = backend.parentElement.hidden = !!route;
      choice.parentElement.hidden = !route;
      values.threads.disabled = !!route && (!choice.value || choice.value === WORKER_DEFAULT);
      values.stt_idle.disabled = !toggles.stt_on_demand.checked;
      values.barge_in.disabled = !toggles.interrupt.checked;
      const current = draft();
      const savedChoice = config.route?.saved ?? null;
      const old = config.saved;
      if (route) current.call.threads = old.threads;
      const dirty = Object.keys(old).some(key => current.call[key] !== old[key]) ||
        config.strict_memory !== current.strict_memory || (route && current.choice && json(current.choice) !== json(savedChoice));
      const savedName = route ? (savedChoice === WORKER_DEFAULT ? "Worker default" :
        offerLabel(savedChoice.offer, config.models)) + " · " + route.name :
        config.models[old.model] + " · " + devices[old.stt_backend];
      showSaved(stateLabel, savedName, dirty);
      save.disabled = !ui.enabled();
    }
    ui.fields.addEventListener("input", presentation);
    return (snapshot, state) => {
      const voice = ui.update(snapshot, state);
      if (!voice) return;
      config = voice.sst;
      const route = config.route;
      const key = json([route?.target, route?.saved, config.saved, config.strict_memory]);
      const changed = key !== baseline;
      baseline = key;
      choiceList(model, Object.entries(config.models), changed ? config.saved.model : model.value);
      choiceList(backend, [["cpu", devices.cpu], ["vulkan", devices.vulkan]],
        changed ? config.saved.stt_backend : backend.value);
      if (route) {
        const saved = route.saved === WORKER_DEFAULT ? WORKER_DEFAULT : json(route.saved.offer);
        const options = recognitionOptions(route, config.models);
        if (route.defaults && route.offers.some(offer => json(offer) === json(route.defaults.choice.offer))) {
          options.unshift([WORKER_DEFAULT, "Use worker default"]);
        }
        const selected = changed ? saved : choice.value;
        choiceList(choice, [["", "Keep saved routed recognizer"], ...options],
          options.some(([id]) => id === selected) ? selected : "");
      }
      if (changed) {
        for (const [key, input] of Object.entries(values)) input.value = config.saved[key];
        if (route?.saved?.threads) values.threads.value = route.saved.threads;
        for (const [key, input] of Object.entries(toggles)) input.checked = (key === "strict_memory" ? config : config.saved)[key];
      }
      worker(route);
      presentation();
    };
  },
};

function ttsOptions(route, labels = {}) {
  return route.voices.map(({ choice, label }) => [json(choice.offer), label + " · " + offerLabel(choice.offer, labels)]);
}

export const tts = {
  title: "TTS", icon: "♪", fullWidth: 285, offline: true,
  indicator: snapshot => snapshot?.voice?.operation.label === "Voice preview" && snapshot.voice.operation.busy ? "Active" : "",
  compact(root, snapshot) {
    const config = snapshot?.voice?.tts;
    summary(root, "TTS", [["Placement", config?.route?.name ?? (config ? "This PC" : "Host offline")],
      ["Model", config?.models[config.saved.model] ?? "—"]]);
  },
  mount(root, store) {
    const ui = voiceForm(root, store, ["Voice preview", "Worker TTS settings"]);
    const savedLabel = element("p", "muted");
    const model = field(ui.fields, "TTS model", "select");
    const backend = field(ui.fields, "Synthesis device", "select");
    const preset = field(ui.fields, "Voice preset", "select");
    const choice = field(ui.fields, "Routed voice and device", "select");
    const temperature = field(ui.fields, "Temperature", "number", { min: 0, max: 1, step: "any", required: true });
    const text = field(ui.fields, "Text to preview", "textarea",
      { rows: 3, value: "Hey, it's good to hear from you. How has your day been?" });
    const worker = routedForm(ui.fields, "Worker TTS defaults", ui, "tts", item => item.temperature,
      ttsOptions, (offer, amount) => ({ offer: JSON.parse(offer), temperature: amount }));
    ui.fields.append(savedLabel);
    let config, baseline, clone;
    const preview = ui.action("Speak preview", () => ui.send("preview_voice", { ...draft(), text: text.value }, true));
    const save = ui.action("Save TTS settings", () => ui.send("save_tts", draft(), true), true);

    function voices(preferred) {
      const list = config.voices[model.value] ?? {};
      const options = Object.entries(list).map(([id, [label]]) => [id, label]);
      if (preferred && !list[preferred]) options.push([preferred, "Previously saved preset"]);
      choiceList(preset, options, preferred || options[0]?.[0] || "");
    }
    function draft() {
      const amount = temperature.valueAsNumber;
      const result = config.route ? (choice.value === WORKER_DEFAULT ? WORKER_DEFAULT :
        choice.value && { offer: JSON.parse(choice.value), temperature: amount }) :
        { model: model.value, preset: preset.value, temperature: amount, backend: backend.value };
      return { target: config.route?.target ?? null, choice: result };
    }
    function presentation() {
      if (!config) return;
      const route = config.route;
      const value = draft().choice;
      model.parentElement.hidden = backend.parentElement.hidden = preset.parentElement.hidden = !!route;
      choice.parentElement.hidden = !route;
      temperature.disabled = value === WORKER_DEFAULT;
      preview.disabled = save.disabled = !ui.enabled() || !value || (!route && !preset.value);
      const old = route ? route.saved : config.saved;
      const selected = old === WORKER_DEFAULT ? "Worker default" : old?.offer ?
        ttsOptions(route, config.models).find(([id]) => id === json(old.offer))?.[1] ?? "Saved voice unavailable" :
        route ? "Choose a voice" : config.models[old.model] + " · " +
          (config.voices[old.model]?.[old.preset]?.[0] ?? old.preset) + " · " + devices[old.backend];
      showSaved(savedLabel, selected + (route ? " · " + route.name : ""), json(value) !== json(old));
    }
    model.addEventListener("change", () => {
      voices("");
      temperature.value = config.voices[model.value]?.[preset.value]?.[1] ?? .3;
      presentation();
    });
    preset.addEventListener("change", () => {
      temperature.value = config.voices[model.value]?.[preset.value]?.[1] ?? .3;
      presentation();
    });
    choice.addEventListener("change", () => {
      const item = config.route?.voices.find(item => json(item.choice.offer) === choice.value);
      if (item) temperature.value = item.choice.temperature;
      presentation();
    });
    ui.fields.addEventListener("input", presentation);
    return (snapshot, state) => {
      const voice = ui.update(snapshot, state);
      if (!voice) return;
      config = voice.tts;
      const route = config.route;
      const key = json([route?.target, route?.saved, config.saved]);
      const changed = key !== baseline;
      baseline = key;
      choiceList(model, Object.entries(config.models), changed ? config.saved.model : model.value);
      choiceList(backend, [["cpu", devices.cpu], ["cuda", devices.cuda]], changed ? config.saved.backend : backend.value);
      if (route) {
        const options = ttsOptions(route, config.models);
        if (route.defaults && options.some(([id]) => id === json(route.defaults.choice.offer))) {
          options.unshift([WORKER_DEFAULT, "Use worker default"]);
        }
        const old = route.saved === WORKER_DEFAULT ? WORKER_DEFAULT : route.saved ? json(route.saved.offer) : "";
        const selected = changed ? old : choice.value;
        choiceList(choice, [["", "Choose a voice"], ...options], options.some(([id]) => id === selected) ? selected : "");
      }
      voices(changed ? config.saved.preset : preset.value);
      if (changed) temperature.value = route?.saved?.temperature ?? config.saved.temperature;
      const next = voice.operation.cloned;
      if (!route && next && clone !== next && config.voices["18m"]?.[next]) {
        model.value = "18m";
        voices(next);
        temperature.value = config.voices["18m"][next][1];
        clone = next;
      }
      worker(route);
      presentation();
    };
  },
};

export const cloning = {
  title: "Voice cloning", icon: "◈", fullWidth: 285, offline: true,
  indicator: snapshot => ["Voice cloning", "Recording import"].includes(snapshot?.voice?.operation.label) &&
    snapshot.voice.operation.busy ? "Active" : "",
  compact(root, snapshot) {
    const config = snapshot?.voice?.cloning;
    summary(root, "Voice cloning", [["Recordings", config?.recordings.length ?? "—"],
      ["Presets", config ? Object.keys(config.recipes).length : "—"]]);
  },
  mount(root, store) {
    const ui = voiceForm(root, store, ["Voice cloning", "Recording import"]);
    const template = field(ui.fields, "Load clone settings", "select");
    const name = field(ui.fields, "Preset name", "text", { maxLength: 80, required: true });
    const clips = element("fieldset", "voice-fields");
    clips.append(element("legend", "", "Source recordings · choose one to eight"));
    ui.fields.append(clips);
    const values = numbers(ui.fields, [["offset", "Start within each recording (s)", 0, 3600],
      ["seconds", "Total reference duration (s)", 3, 30], ["temperature", "Default TTS temperature", 0, 1, "any"]]);
    values.offset.value = 0;
    values.seconds.value = 24;
    values.temperature.value = .3;
    const picker = element("input");
    picker.type = "file";
    picker.accept = ".wav,.mp3,.flac,.ogg";
    picker.multiple = true;
    picker.hidden = true;
    ui.fields.append(picker);
    let config, recordingKey, operationId;
    let selected = new Set();
    function onImport(event) {
      if (event.detail.error) ui.error.textContent = event.detail.error;
      else if (event.detail.token) ui.send("import_recordings", event.detail.token);
    }
    picker.addEventListener("click", () => window.addEventListener("voice-import", onImport, { once: true }));
    ui.action("Import audio files…", () => picker.click());
    ui.action("Clone and save new preset", () => {
      if (selected.size < 1 || selected.size > 8) {
        ui.error.textContent = "Select one to eight source recordings.";
        return;
      }
      ui.send("clone_voice", { name: name.value.trim(), samples: [...selected],
        ...Object.fromEntries(Object.entries(values).map(([key, input]) => [key, input.valueAsNumber])) }, true);
    }, true);
    function loadTemplate() {
      const value = config.recipes[template.value] ?? { name: "", samples: [], offset: 0, seconds: 24, temperature: .3 };
      name.value = value.name;
      selected = new Set(value.samples);
      for (const [key, input] of Object.entries(values)) input.value = value[key];
      renderClips();
    }
    template.addEventListener("change", loadTemplate);

    function renderClips() {
      const inputs = [...clips.querySelectorAll("input")];
      if (json(config.recordings) !== recordingKey) {
        recordingKey = json(config.recordings);
        for (const input of inputs) input.parentElement.remove();
        if (!config.recordings.length) clips.append(element("p", "muted", "Import recordings to build a preset."));
        else clips.querySelector("p")?.remove();
        for (const file of config.recordings) {
          const input = field(clips, file, "checkbox", { value: file, checked: selected.has(file) });
          input.addEventListener("change", () => input.checked ? selected.add(file) : selected.delete(file));
        }
      } else {
        for (const input of inputs) input.checked = selected.has(input.value);
      }
    }
    return (snapshot, state) => {
      const voice = ui.update(snapshot, state);
      if (!voice) return;
      config = voice.cloning;
      const operation = voice.operation;
      const newResult = operation.id !== operationId && (operation.imported || operation.cloned);
      if (newResult) {
        operationId = operation.id;
        if (operation.imported) selected = new Set(operation.imported);
      }
      const options = [["", "New settings"], ...Object.entries(config.recipes).map(([id, recipe]) =>
        [id, recipe.name + " · " + id.slice(0, 6)])];
      const selectedTemplate = newResult && operation.cloned && config.recipes[operation.cloned] ? operation.cloned : template.value;
      choiceList(template, options, selectedTemplate);
      if (newResult && operation.cloned && selectedTemplate === operation.cloned) loadTemplate();
      else renderClips();
    };
  },
};
