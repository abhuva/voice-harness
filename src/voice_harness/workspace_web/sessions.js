import { choiceList, element } from "./view.js";
import { setText } from "./view.js";
import { action, button, choice, details, field, offlineSummary, status, transcript } from "./operator_forms.js";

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

function meters(root) {
  const box = element("div", "session-meters");
  root.append(box);
  return ["Microphone", "Output"].map(label => {
    const row = element("label", "field");
    const text = element("span", "", label);
    const meter = element("meter");
    meter.min = -80;
    meter.max = 0;
    meter.low = -60;
    meter.high = -8;
    meter.optimum = -18;
    row.append(text, meter);
    box.append(row);
    return ([rms, peak], active) => {
      const value = Number.isFinite(rms) && active ? rms : -80;
      if (meter.value !== value) meter.value = value;
      setText(text, Number.isFinite(peak) && active ? `${label} · peak ${Math.round(peak)} dBFS` : label);
    };
  });
}

export const sessions = {
  title: "Sessions", icon: "▤", fullWidth: 315, fullHeight: 225, offline: true,
  indicator: (_snapshot, state) => state.operator?.session.controls.delivery_review ? "!" : "",
  compact(root, _snapshot, state) {
    const session = state.operator?.session;
    offlineSummary(root, "Sessions", state, [["Session", session?.title], ["Model", session?.label],
      ["Status", session?.operation.stage ?? "Idle"]]);
  },
  mount(root, store) {
    const note = status(root);
    note.classList.add("feedback");
    const send = action(store, note);
    const select = field(root, "Saved session", "select");
    const profileLabel = status(root);
    const history = element("div", "operator-transcript");
    history.setAttribute("aria-label", "Session transcript");
    history.tabIndex = 0;
    const paging = element("div", "voice-actions");
    const older = button(paging, "Older messages", async () => {
      const result = await send("session_page", { id: current.id, before: (page ?? current.page).before });
      if (result?.page?.id === current.id) {
        page = result.page;
        renderPage();
        history.scrollTop = 0;
      }
    });
    const latest = button(paging, "Latest messages", () => { page = null; renderPage(); });
    const text = field(root, "Type a message", "textarea", { rows: 2 });
    const controls = element("div", "voice-actions");
    const submit = button(controls, "Send", async () => {
      const draft = text.value;
      if (!draft.trim()) return;
      if (await send("session_send", { id: current.id, text: draft }) !== undefined) {
        if (text.value === draft) text.value = "";
        page = null;
        renderPage();
      }
    }, true);
    const start = button(controls, "Call", () => send("session_call", current.id), true);
    const stop = button(controls, "Stop", () => send("session_stop", current.operation.id));
    const replay = button(controls, "Play last reply", () => send("session_play", current.id));
    const review = button(controls, "I checked delivery", () => send("acknowledge_delivery"));
    text.parentElement.before(paging, history);
    root.append(controls);
    const operation = status(root);
    const delivery = status(root);
    const level = meters(root);
    const scores = button(root, "Jevos scores", () => store.openPanel("jevos"));

    const configuration = details(root, "Session profiles");
    const mode = field(configuration, "Action", "select");
    choiceList(mode, [["apply", "Change session profile"], ["create", "New session"]], "apply");
    const title = field(configuration, "Session name", "text", { maxLength: 60 });
    title.parentElement.hidden = true;
    const selected = field(configuration, "Model or prompt profile", "select");
    const notice = status(configuration);
    const apply = button(configuration, "Apply profile", async () => {
      if (!selected.value) return;
      const selection = selectedProfile(selected.value);
      if (mode.value === "create") selection.title = title.value.trim();
      else selection.ident = current.id;
      if (await send("session_configure", selection) !== undefined) {
        page = null;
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
        note.textContent = "Saved. Apply the profile in Sessions to use it.";
      }
    });

    const playback = details(root, "Playback");
    const speed = field(playback, "Speaking speed (%)", "range", { min: 80, max: 120, value: 100 });
    const bass = field(playback, "Bass (dB)", "range", { min: -12, max: 12, value: 0 });
    const mid = field(playback, "Mid (dB)", "range", { min: -12, max: 12, value: 0 });
    const treble = field(playback, "Treble (dB)", "range", { min: -12, max: 12, value: 0 });
    const mute = field(playback, "Mute playback", "checkbox");
    const playbackControls = { speed, bass, mid, treble };
    const savePlayback = button(playback, "Save playback settings", async () => {
      clearTimeout(tuning);
      tuning = null;
      if (await send("save_playback", output()) !== undefined) note.textContent = "Playback settings saved.";
    }, true);
    let data, current, page, lastSession, lastConfig, wantedPrompt, tuning, lastOutput;
    for (const control of [select, text, submit, start, stop, replay, review, older, latest, apply, savePrompt, savePlayback])
      control.disabled = true;
    function output() {
      return { speed: speed.valueAsNumber / 100, bass: bass.valueAsNumber,
        mid: mid.valueAsNumber, treble: treble.valueAsNumber, muted: mute.checked };
    }
    function values() {
      for (const [key, input] of Object.entries(playbackControls)) {
        const unit = key === "speed" ? "%" : " dB";
        input.setAttribute("aria-valuetext", input.value + unit);
        let value = input.parentElement.querySelector("output");
        if (!value) {
          value = element("output");
          input.parentElement.append(value);
        }
        value.value = input.value + unit;
      }
    }
    playback.addEventListener("input", () => {
      values();
      clearTimeout(tuning);
      tuning = setTimeout(async () => { await send("tune_playback", output()); tuning = null; }, 130);
    });

    function renderPage() {
      if (!current) return;
      const display = page ?? current.page;
      transcript(history, display.messages, JSON.stringify([display.id, page?.before, display.messages]));
      older.hidden = display.before === null;
      latest.hidden = !page;
    }
    select.addEventListener("change", async () => {
      if (await send("session_select", select.value) !== undefined) {
        text.value = "";
        page = null;
      }
    });
    text.addEventListener("keydown", event => {
      if (event.key === "Enter" && (event.ctrlKey || event.metaKey)) {
        event.preventDefault();
        submit.click();
      }
    });
    function profileNotice() {
      const value = selectedProfile(selected.value);
      const model = data?.models[value.model_id || data?.prompts[value.prompt_id]?.model_id];
      const provider = model?.provider;
      setText(notice, provider === "kindroid" ? "Kindroid continues the provider-side persona’s conversation." :
        provider === "chat_api" ? "Sending shares recent completed session turns with the configured endpoint." :
        provider === "local" ? "The model uses the saved completion route in Routing." : "");
    }
    selected.addEventListener("change", profileNotice);
    mode.addEventListener("change", () => {
      title.parentElement.hidden = mode.value !== "create";
      apply.textContent = mode.value === "create" ? "Create session" : "Apply profile";
    });
    savedPrompt.addEventListener("change", () => {
      const profile = data?.prompts[savedPrompt.value];
      promptName.value = profile?.name ?? "";
      promptText.value = profile?.prompt ?? "";
      if (profile) promptModel.value = profile.model_id;
    });

    return (_snapshot, state) => {
      data = state.operator;
      current = data?.session;
      const busy = current?.controls.busy;
      scores.hidden = !data?.decision.enabled;
      const enabled = !!(current && !state.operatorPending && !state.saving && !busy);
      for (const input of [select, text, submit, start, replay, review, mode, title, selected, apply,
        savedPrompt, promptName, promptModel, promptText, savePrompt, savePlayback, older, latest]) input.disabled = !enabled;
      for (const input of [speed, bass, mid, treble]) input.disabled = !current;
      mute.disabled = !enabled;
      stop.disabled = !current?.controls.can_stop || state.operatorPending;
      if (!current) {
        setText(profileLabel, "Start the harness to open sessions.");
        level.forEach(render => render([null, null], false));
        return;
      }
      if (lastSession !== current.id) {
        lastSession = current.id;
        page = null;
      }
      choiceList(select, data.sessions.map(row => [row.id, row.title]), current.id);
      setText(profileLabel, current.label + (current.provider === "kindroid" ? " · Existing Kindroid conversation" : ""));
      const saved = current.prompt_id ? "prompt:" + current.prompt_id : "model:" + current.model_id;
      const options = profileChoices(data);
      if (saved !== lastConfig) choiceList(selected, options, saved);
      else choice(selected, options, saved);
      lastConfig = saved;
      profileNotice();
      const promptChoices = [["", "New prompt profile"], ...Object.entries(data.prompts).map(([id, row]) => [id, row.name])];
      choice(savedPrompt, promptChoices);
      choice(promptModel, Object.entries(data.models).map(([id, row]) => [id, row.name]), current.model_id);
      if (wantedPrompt && data.prompts[wantedPrompt]) {
        savedPrompt.value = wantedPrompt;
        wantedPrompt = null;
      }
      start.disabled = !enabled || !current.controls.can_call;
      replay.disabled = !enabled || !current.page.has_reply;
      review.hidden = !current.controls.delivery_review;
      setText(delivery, current.controls.delivery_review || current.controls.error);
      setText(operation, [current.operation.stage || current.startup_error, current.operation.route].filter(Boolean).join(" · "));
      older.disabled = !enabled;
      latest.disabled = !current;
      renderPage();
      level[0](current.mic, busy);
      level[1](current.speaker, busy);
      const storedOutput = JSON.stringify(data.playback);
      if (storedOutput !== lastOutput && !tuning) {
        const output = data.playback;
        speed.value = Math.round(output.speed * 100);
        for (const input of ["bass", "mid", "treble"]) playbackControls[input].value = output[input];
        mute.checked = output.muted;
        values();
      }
      lastOutput = storedOutput;
    };
  },
};
