import { element, summary } from "./view.js";

const captions = { running: "Running", starting: "Starting", stopping: "Stopping", stopped: "Stopped", failed: "Failed" };

function description(host) {
  if (!host) return "Checking the local harness";
  const caption = captions[host.state] ?? "Unknown";
  if (host.mode === "headless") return `${caption} · Headless`;
  if (host.mode) return `${caption} · Old desktop host`;
  return caption;
}

export const host = {
  title: "Harness", icon: "◉", fullWidth: 160, fullHeight: 65, offline: true,
  indicator: (_snapshot, state) => state.host?.state === "failed" ? "!" : "",
  compact(root, _snapshot, state) {
    summary(root, "Harness", [["Status", description(state.host)]]);
  },
  mount(root, store) {
    const stateLabel = element("h2");
    const detail = element("p", "muted");
    const actions = element("div", "dialog-actions");
    const error = element("p", "feedback");
    error.dataset.kind = "error";
    stateLabel.role = "status";
    error.role = "status";
    const start = control("Start harness", "start");
    const stop = control("Stop harness", "stop");
    actions.append(start, stop);
    root.append(stateLabel, detail, actions, error);
    function control(text, command) {
      const button = element("button", command === "start" ? "primary" : "quiet", text);
      button.disabled = true;
      button.addEventListener("click", async () => {
        error.textContent = "";
        try {
          await store.hostCommand(command);
        } catch (failure) {
          error.textContent = failure.message;
        }
      });
      return button;
    }
    return (_snapshot, state) => {
      const current = state.host;
      stateLabel.textContent = description(current);
      detail.textContent = current?.message ?? (current?.mode === "headless" && current.phone
        ? "Phone gateway enabled" : current?.mode && current.mode !== "headless"
          ? "Close the old desktop to use a headless host." : "");
      start.disabled = state.hostPending || !["stopped", "failed"].includes(current?.state);
      stop.disabled = state.hostPending || current?.state !== "running" || current.mode !== "headless";
    };
  },
};
