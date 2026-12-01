import { choiceList, setText } from "./view.js";
import { action, button, choice, details, field, offlineSummary, status } from "./operator_forms.js";

function profileChoices(data) {
  return [
    ...Object.entries(data.models).map(([id, profile]) =>
      ["model:" + id, profile.name + (profile.provider === "local" ? " · Local" : " · Cloud")]),
    ...Object.entries(data.prompts).map(([id, profile]) => ["prompt:" + id, profile.name + " · System prompt"]),
  ];
}

function selectedProfile(value) {
  return value.startsWith("prompt:") ? { prompt_id: value.slice(7) } : { model_id: value.slice(6) };
}

export const profile = {
  title: "Profile", icon: "≡", fullWidth: 280, offline: true,
  indicator: () => "",
  compact(root, _snapshot, state) {
    const session = state.operator?.session;
    offlineSummary(root, "Profile", state, [["Session", session?.title], ["Profile", session?.label]]);
  },
  mount(root, store) {
    const note = status(root);
    note.classList.add("feedback");
    const send = action(store, note);
    const select = field(root, "Saved session", "select");
    const currentProfile = status(root, "Start the harness to configure profiles.");

    const configuration = details(root, "Session profiles");
    configuration.parentElement.open = true;
    const mode = field(configuration, "Action", "select");
    choiceList(mode, [["apply", "Change session profile"], ["create", "New session"]], "apply");
    const title = field(configuration, "Session name", "text", { maxLength: 60 });
    title.parentElement.hidden = true;
    const selected = field(configuration, "Model or prompt profile", "select");
    const notice = status(configuration);
    const apply = button(configuration, "Apply profile", async () => {
      if (!current || !selected.value) return;
      const selection = selectedProfile(selected.value);
      if (mode.value === "create") selection.title = title.value.trim();
      else selection.ident = current.id;
      if (await send("session_configure", selection) !== undefined) {
        title.value = "";
        note.textContent = "Session profile saved.";
      }
    }, true);

    const promptEditor = details(root, "Prompt profiles");
    const savedPrompt = field(promptEditor, "Saved prompt profile", "select");
    const promptName = field(promptEditor, "Profile name", "text", { maxLength: 60 });
    const promptModel = field(promptEditor, "Model profile", "select");
    const promptText = field(promptEditor, "System prompt", "textarea", { rows: 4, maxLength: 8192 });
    const savePrompt = button(promptEditor, "Save prompt profile", async () => {
      const result = await send("save_prompt_profile", { id: savedPrompt.value || null, profile: {
        name: promptName.value.trim(), model_id: promptModel.value, prompt: promptText.value,
      } });
      if (result?.prompt_id) {
        wantedPrompt = result.prompt_id;
        note.textContent = "Saved. Use Session profiles to apply it.";
      }
    });

    let data, current, lastConfig, wantedPrompt;
    const controls = [select, mode, title, selected, apply, savedPrompt, promptName, promptModel, promptText, savePrompt];
    controls.forEach(control => { control.disabled = true; });
    select.addEventListener("change", () => send("session_select", select.value));
    function profileNotice() {
      const value = selectedProfile(selected.value);
      const model = data?.models[value.model_id || data?.prompts[value.prompt_id]?.model_id];
      setText(notice, model?.provider === "kindroid" ? "Kindroid continues the provider-side persona’s conversation." :
        model?.provider === "chat_api" ? "Sending shares recent completed session turns with the configured endpoint." :
        model?.provider === "local" ? "The model uses the saved completion route in Routing." : "");
    }
    selected.addEventListener("change", profileNotice);
    mode.addEventListener("change", () => {
      title.parentElement.hidden = mode.value !== "create";
      apply.textContent = mode.value === "create" ? "Create session" : "Apply profile";
    });
    savedPrompt.addEventListener("change", () => {
      const entry = data?.prompts[savedPrompt.value];
      promptName.value = entry?.name ?? "";
      promptText.value = entry?.prompt ?? "";
      if (entry) promptModel.value = entry.model_id;
    });

    return (_snapshot, state) => {
      data = state.operator;
      current = data?.session;
      const enabled = !!(current && !state.operatorPending && !state.saving && !current.controls.busy);
      controls.forEach(control => { control.disabled = !enabled; });
      if (!current) {
        setText(currentProfile, "Start the harness to configure profiles.");
        return;
      }
      choiceList(select, data.sessions.map(row => [row.id, row.title]), current.id);
      setText(currentProfile, current.label + (current.provider === "kindroid" ? " · Existing Kindroid conversation" : ""));
      const saved = current.prompt_id ? "prompt:" + current.prompt_id : "model:" + current.model_id;
      const options = profileChoices(data);
      const key = JSON.stringify([current.id, saved]);
      if (key !== lastConfig) choiceList(selected, options, saved);
      else choice(selected, options, saved);
      lastConfig = key;
      profileNotice();
      choice(savedPrompt, [["", "New prompt profile"], ...Object.entries(data.prompts).map(([id, row]) => [id, row.name])]);
      choice(promptModel, Object.entries(data.models).map(([id, row]) => [id, row.name]), current.model_id);
      if (wantedPrompt && data.prompts[wantedPrompt]) {
        savedPrompt.value = wantedPrompt;
        wantedPrompt = null;
      }
    };
  },
};
