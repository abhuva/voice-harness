import { choiceList, element } from "./view.js";
import { action, button, choice, field, offlineSummary, status } from "./operator_forms.js";

const DEFAULT_KINDROID = { key: "KINDROID_API_KEY", ai_id: "KINDROID_AI_ID" };

export const cloudModel = {
  title: "Cloud Model", icon: "☁", fullWidth: 290, offline: true,
  indicator: () => "",
  compact(root, _snapshot, state) {
    offlineSummary(root, "Cloud Model", state, [["Profiles", Object.values(state.operator?.models ?? {})
      .filter(profile => profile.provider !== "local").length]]);
  },
  mount(root, store) {
    const feedback = status(root);
    feedback.classList.add("feedback");
    const send = action(store, feedback);
    const form = element("fieldset", "voice-fields");
    form.disabled = true;
    const saved = field(form, "Saved cloud profile", "select");
    const name = field(form, "Profile name", "text", { maxLength: 60 });
    const provider = field(form, "Provider", "select");
    choiceList(provider, [["chat_api", "OpenRouter / compatible API"], ["kindroid", "Kindroid"]], "chat_api");
    const api = element("div", "settings-form");
    const fields = {
      endpoint: field(api, "Chat completions URL", "url"), model: field(api, "Model ID"),
      credential: field(api, "API key variable"), stream: field(api, "Stream replies", "checkbox"),
      temperature: field(api, "Temperature", "number", { min: 0, max: 2, step: "any" }),
      max_tokens: field(api, "Reply token limit", "number", { min: 1, max: 8192 }),
    };
    const kindroid = element("div", "settings-form");
    const key = field(kindroid, "API key variable");
    const ai = field(kindroid, "AI ID variable");
    status(kindroid, "Calls use the conversation and persona associated with this Kindroid AI ID.");
    form.append(api, kindroid);
    root.append(form);
    const actions = element("div", "voice-actions");
    root.append(actions);
    const save = button(actions, "Save cloud profile", async () => {
      let settings;
      if (provider.value === "kindroid") settings = { key: key.value.trim(), ai_id: ai.value.trim() };
      else settings = { endpoint: fields.endpoint.value.trim(), model: fields.model.value.trim(),
        credential: fields.credential.value.trim(), stream: fields.stream.checked,
        temperature: fields.temperature.valueAsNumber, max_tokens: fields.max_tokens.valueAsNumber };
      const result = await send("save_model_profile", { id: saved.value || null,
        profile: { name: name.value.trim(), provider: provider.value, settings } });
      if (result?.profile_id) {
        wanted = result.profile_id;
        feedback.textContent = "Cloud profile saved.";
      }
    }, true);
    const test = button(actions, "Test in a new session", async () => {
      if (await send("session_configure", { title: "Cloud model test", model_id: saved.value }) !== undefined)
        store.openPanel("sessions");
    });
    save.disabled = test.disabled = true;
    status(root, "Enter variable names from the host’s .env file.");
    let data, wanted, applied, enabled;
    function sections() {
      const isKindroid = provider.value === "kindroid";
      api.hidden = isKindroid;
      kindroid.hidden = !isKindroid;
      provider.disabled = !!saved.value || !enabled;
      test.disabled = !saved.value || !enabled;
    }
    function load() {
      const profile = data?.models[saved.value];
      name.value = profile?.name ?? "";
      provider.value = profile?.provider ?? "chat_api";
      const config = provider.value === "chat_api" && profile ? profile.settings : data.cloud_defaults;
      for (const [id, input] of Object.entries(fields)) {
        if (input.type === "checkbox") input.checked = config[id];
        else input.value = config[id];
      }
      const kin = provider.value === "kindroid" && profile ? profile.settings : DEFAULT_KINDROID;
      key.value = kin.key;
      ai.value = kin.ai_id;
      sections();
    }
    provider.addEventListener("change", sections);
    saved.addEventListener("change", load);

    return (_snapshot, state) => {
      data = state.operator;
      enabled = !!(data && !data.session.controls.busy && !state.operatorPending && !state.saving);
      form.disabled = !enabled;
      save.disabled = !enabled;
      if (!data) {
        test.disabled = true;
        return;
      }
      const options = [["", "New cloud profile"], ...Object.entries(data.models)
        .filter(([, profile]) => profile.provider !== "local").map(([id, profile]) => [id, profile.name])];
      choice(saved, options);
      if (wanted && data.models[wanted]) {
        saved.value = wanted;
        wanted = null;
      }
      if (applied !== saved.value) {
        applied = saved.value;
        load();
      } else sections();
    };
  },
};
