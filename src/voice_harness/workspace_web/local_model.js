import { choiceList, element } from "./view.js";
import { action, button, choice, details, field, offlineSummary, picker, status, transcript } from "./operator_forms.js";

const DEFAULT_SYSTEM = "Keep replies brief and natural for a voice conversation. Use plain text.";
const key = JSON.stringify;
const numberFields = [
  ["temperature", "Temperature", 0, 2, "any"], ["max_tokens", "Max output tokens", 1, 4096],
  ["top_p", "Top p", 0, 1, "any"], ["top_k", "Top k", 0, 512],
  ["repeat_penalty", "Repetition penalty", .5, 2, "any"], ["seed", "Seed (−1 for random)", -1, 2147483647],
  ["thinking_limit", "Thinking token limit", -1, 4096], ["prompt_limit", "Prompt limit (characters)", 1, 524288],
  ["timeout_seconds", "Generation timeout (seconds)", 1, 3600],
];

export const localModel = {
  title: "Local Model", icon: "⌘", fullWidth: 310, offline: true,
  indicator: (_snapshot, state) => {
    const run = state.operator?.completion.result;
    return run?.id && !run.complete ? "Active" : "";
  },
  compact(root, _snapshot, state) {
    const data = state.operator?.completion;
    offlineSummary(root, "Local Model", state,
      [["Destination", data?.label], ["Models", data?.models.length], ["Status", data?.result.status ?? "Ready"]]);
  },
  mount(root, store) {
    const feedback = status(root);
    feedback.classList.add("feedback");
    const run = action(store, feedback);
    const destination = status(root);
    const catalogue = field(root, "Model", "select");
    const settings = details(root, "Generation settings and profiles");
    const profiles = field(settings, "Saved profile", "select");
    const name = field(settings, "Profile name", "text", { maxLength: 60 });
    const fields = Object.fromEntries(numberFields.map(([id, label, min, max, step = 1]) =>
      [id, field(settings, label, "number", { min, max, step, required: true })]));
    const thinking = field(settings, "Thinking mode", "select");
    choiceList(thinking, [["off", "Off"], ["on", "On"], ["server", "Server default"]], "off");
    thinking.addEventListener("change", updateThinkingLimit);
    const stream = field(settings, "Stream replies", "checkbox");
    const saveSettings = button(settings, "Save settings", async () => {
      if (valid() && await run("completion_settings", selection()) !== undefined)
        feedback.textContent = "Saved for this destination and model.";
    });
    const saveModel = button(settings, "Save model profile", async () => {
      if (!valid()) return;
      const { offer, generation } = selection();
      const result = await run("save_model_profile", { id: profiles.value || null, profile: {
        name: name.value.trim(), provider: "local", settings: { offer, generation },
      } });
      if (result?.profile_id) {
        wanted = result.profile_id;
        feedback.textContent = "Model profile saved.";
      }
    });
    const prompts = details(root, "Prompts");
    prompts.parentElement.open = true;
    const system = field(prompts, "System prompt", "textarea", { rows: 4, value: DEFAULT_SYSTEM });
    const files = element("div", "voice-actions");
    system.parentElement.after(files);
    let loadedFile = false;
    async function readPrompt() {
      try {
        const { name: file, text } = await store.promptFile();
        system.value = text;
        loadedFile = true;
        reload.disabled = false;
        feedback.textContent = "Loaded " + file;
      } catch (error) {
        feedback.dataset.kind = "error";
        feedback.textContent = error.message;
      }
    }
    const chooseFile = picker(files, "completion-prompt-file", { accept: ".md,.txt" }, result => {
      if (result.selected) readPrompt();
    });
    const load = button(files, "Load file…", chooseFile);
    const reload = button(files, "Reload file", readPrompt);
    const user = field(prompts, "User prompt", "textarea", { rows: 3 });
    const context = field(prompts, "Include previous turns", "checkbox", { checked: true });
    const actions = element("div", "voice-actions");
    root.append(actions);
    const send = button(actions, "Send", () => {
      if (valid() && user.value.trim()) run("completion_start", { ...selection(), prompt: user.value,
        system: system.value, include_history: context.checked });
    }, true);
    const stop = button(actions, "Stop", () => run("completion_stop", completion?.result?.id));
    const clear = button(actions, "Clear chat", () => run("completion_clear", completion?.result?.id ?? ""));
    const reset = button(actions, "Clear prompts", () => { system.value = user.value = ""; user.focus(); });
    const generationStatus = status(root);
    const budget = status(root);
    const resultBody = element("div", "operator-transcript");
    resultBody.setAttribute("aria-label", "Local Model chat output");
    resultBody.tabIndex = 0;
    root.append(resultBody);
    const reasoning = details(root, "Thinking");
    const reasonText = element("pre", "operator-pre");
    reasoning.append(reasonText);
    let data, completion, previousTarget, wanted;
    let editable = false;
    for (const control of [catalogue, profiles, name, send, stop, clear, saveModel, saveSettings, reload])
      control.disabled = true;

    function selection() {
      const generation = { ...Object.fromEntries(Object.entries(fields).map(([id, input]) => [id, input.valueAsNumber])),
        thinking: thinking.value, stream: stream.checked };
      const offer = completion.models.find(row => key(row.offer) === catalogue.value)?.offer;
      return { target: completion.target, offer, generation };
    }
    function valid() { return catalogue.value && Object.values(fields).every(input => input.reportValidity()); }
    function updateThinkingLimit() {
      fields.thinking_limit.disabled = !editable || thinking.value !== "on";
    }
    function fill(settings) {
      if (!settings) return;
      for (const [id, input] of Object.entries(fields)) input.value = settings[id];
      thinking.value = settings.thinking;
      updateThinkingLimit();
      stream.checked = settings.stream;
    }
    function loadSettings() {
      fill(completion?.models.find(row => key(row.offer) === catalogue.value)?.generation);
    }
    catalogue.addEventListener("change", loadSettings);
    profiles.addEventListener("change", () => {
      const profile = data?.models[profiles.value];
      name.value = profile?.name ?? "";
      if (profile) {
        const selected = key(profile.settings.offer);
        catalogue.value = selected;
        fill(profile.settings.generation);
        if (!catalogue.value) feedback.textContent = "This profile’s model is unavailable on the selected route.";
      } else {
        if (!catalogue.value && catalogue.options.length) catalogue.selectedIndex = 0;
        loadSettings();
      }
    });
    root.addEventListener("keydown", event => {
      if (event.key === "Enter" && (event.ctrlKey || event.metaKey)) {
        event.preventDefault();
        send.click();
      }
    });

    return (_snapshot, state) => {
      data = state.operator;
      completion = data?.completion;
      const active = completion?.result.id && !completion.result.complete;
      editable = !!(data && !state.operatorPending && !state.saving && !data.session.controls.busy);
      for (const input of [catalogue, profiles, name, ...Object.values(fields), thinking, stream, context,
        system, user, load, reset, clear, send, saveSettings, saveModel]) input.disabled = !editable;
      stop.disabled = !active || state.operatorPending;
      clear.disabled = !completion || state.operatorPending;
      reload.disabled = !editable || !loadedFile;
      if (!data) {
        destination.textContent = "Start the harness to load available models.";
        return;
      }
      destination.textContent = completion.label + " · Set in Routing";
      const models = completion.models.map(({ offer }) =>
        [key(offer), offer.model + " · " + offer.backend.toUpperCase()]);
      const old = catalogue.value;
      const preferred = models.some(([id]) => id === key(completion.default)) ? key(completion.default) : models[0]?.[0] ?? "";
      if (previousTarget !== completion.target) choiceList(catalogue, models, preferred);
      else choice(catalogue, models, preferred);
      if (old !== catalogue.value || previousTarget !== completion.target) loadSettings();
      previousTarget = completion.target;
      const options = [["", "New local model profile"], ...Object.entries(data.models)
        .filter(([, profile]) => profile.provider === "local").map(([id, profile]) => [id, profile.name])];
      choice(profiles, options);
      if (wanted && data.models[wanted]) {
        profiles.value = wanted;
        wanted = null;
      }
      send.disabled = saveSettings.disabled = saveModel.disabled = !editable || !catalogue.value;
      updateThinkingLimit();
      const result = completion.result;
      const entries = [...(completion.recent ?? []).filter(entry => entry.id !== result.id),
        ...(result.id ? [result] : [])];
      transcript(resultBody, entries.flatMap(row => [
        { speaker: "You", body: row.prompt }, { speaker: row.model, body: row.text ?? "" },
      ]), key(entries));
      reasonText.textContent = result.thinking ?? "";
      generationStatus.textContent = [result.complete ? result.status : active ?
        (data.session.operation.stage ?? result.status) : completion.notice ?? "Ready", result.destination].filter(Boolean).join(" · ");
      budget.textContent = result.budget ?? "";
    };
  },
};
