import { element, setText } from "./view.js";
import { action, button, field, offlineSummary, status } from "./operator_forms.js";

const channels = [["Microphone", "mic"], ["Output", "speaker"]];

function peakLabel(peak) {
  return `${Math.round(peak)} dBFS`;
}

export const dbMeters = {
  title: "dB Meters", icon: "▥", fullWidth: 180, fullHeight: 115, minHeight: 125, offline: true,
  indicator: () => "",
  compact(root, _snapshot, state) {
    const session = state.operator?.session;
    offlineSummary(root, "dB Meters", state, channels.map(([label, key]) => {
      const peak = session?.[key]?.[1];
      return [label, session?.controls.busy && Number.isFinite(peak) ? peakLabel(peak) : "—"];
    }));
  },
  mount(root) {
    const box = element("div", "session-meters");
    const notice = status(root);
    root.append(box);
    const meters = channels.map(([label, key]) => {
      const row = element("label", "field");
      const text = element("span", "", label);
      const meter = element("meter");
      Object.assign(meter, { min: -80, max: 0, low: -60, high: -8, optimum: -18, value: -80 });
      row.append(text, meter);
      box.append(row);
      return (session, active) => {
        const [rms, peak] = session?.[key] ?? [];
        const value = Number.isFinite(rms) && active ? rms : -80;
        if (meter.value !== value) meter.value = value;
        setText(text, Number.isFinite(peak) && active ? `${label} · peak ${peakLabel(peak)}` : label);
      };
    });
    return (_snapshot, state) => {
      const session = state.operator?.session;
      setText(notice, session ? "" : "Start the harness to see audio levels.");
      notice.hidden = !!session;
      for (const render of meters) render(session, session?.controls.busy);
    };
  },
};

export const soundControl = {
  title: "Sound Control", icon: "♫", fullWidth: 255, offline: true,
  indicator: (_snapshot, state) => state.operator?.playback.muted ? "Muted" : "",
  compact(root, _snapshot, state) {
    const playback = state.operator?.playback;
    offlineSummary(root, "Sound Control", state, [
      ["Speed", playback ? `${Math.round(playback.speed * 100)}%` : "—"],
      ["Playback", playback?.muted ? "Muted" : "On"],
    ]);
  },
  mount(root, store) {
    const note = status(root, "Start the harness to adjust playback.");
    note.classList.add("feedback");
    const send = action(store, note);
    const playback = element("div", "settings-form");
    root.append(playback);
    const speed = field(playback, "Speaking speed (%)", "range", { min: 80, max: 120, value: 100 });
    const bass = field(playback, "Bass (dB)", "range", { min: -12, max: 12, value: 0 });
    const mid = field(playback, "Mid (dB)", "range", { min: -12, max: 12, value: 0 });
    const treble = field(playback, "Treble (dB)", "range", { min: -12, max: 12, value: 0 });
    const mute = field(playback, "Mute playback", "checkbox");
    const sliders = { speed, bass, mid, treble };
    let tuning, lastOutput;
    const save = button(playback, "Save playback settings", async () => {
      clearTimeout(tuning);
      tuning = null;
      if (await send("save_playback", output()) !== undefined) note.textContent = "Playback settings saved.";
    }, true);
    for (const control of [...Object.values(sliders), mute, save]) control.disabled = true;

    function output() {
      return { speed: speed.valueAsNumber / 100, bass: bass.valueAsNumber,
        mid: mid.valueAsNumber, treble: treble.valueAsNumber, muted: mute.checked };
    }
    function values() {
      for (const [key, input] of Object.entries(sliders)) {
        const unit = key === "speed" ? "%" : " dB";
        const text = input.value + unit;
        input.setAttribute("aria-valuetext", text);
        let value = input.parentElement.querySelector("output");
        if (!value) {
          value = element("output");
          input.parentElement.append(value);
        }
        value.value = text;
      }
    }
    playback.addEventListener("input", () => {
      values();
      clearTimeout(tuning);
      const timer = setTimeout(async () => {
        if (root.isConnected) await send("tune_playback", output());
        if (tuning === timer) tuning = null;
      }, 130);
      tuning = timer;
    });
    values();

    return (_snapshot, state) => {
      const current = state.operator?.session;
      const saved = state.operator?.playback;
      for (const input of Object.values(sliders)) input.disabled = !current;
      mute.disabled = save.disabled = !current || current.controls.busy || state.operatorPending || state.saving;
      if (!current) {
        setText(note, "Start the harness to adjust playback.");
        lastOutput = null;
        return;
      }
      if (note.textContent === "Start the harness to adjust playback.") setText(note, "");
      const storedOutput = JSON.stringify(saved);
      if (storedOutput !== lastOutput && !tuning) {
        speed.value = Math.round(saved.speed * 100);
        for (const key of ["bass", "mid", "treble"]) sliders[key].value = saved[key];
        mute.checked = saved.muted;
        values();
      }
      lastOutput = storedOutput;
    };
  },
};
