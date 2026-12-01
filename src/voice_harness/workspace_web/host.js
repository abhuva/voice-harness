function show(button, { label, color, detail, action }) {
  const text = button.querySelector("span");
  if (text.textContent !== label) text.textContent = label;
  if (button.dataset.state !== color) button.dataset.state = color;
  if (button.disabled !== !action) button.disabled = !action;
  if (button.title !== detail) button.title = detail;
  const accessibleName = action ? `${label}. ${action === "start" ? "Start" : "Stop"} harness` : label;
  if (button.getAttribute("aria-label") !== accessibleName) button.setAttribute("aria-label", accessibleName);
}

export function showConnectionError(message) {
  show(document.getElementById("connection"), { label: message, color: "waiting", detail: message });
}

function presentation({ host, hostPending, connected, connectionMessage }) {
  if (host?.state === "starting" || host?.state === "stopping") {
    const label = host.state === "starting" ? "Starting…" : "Stopping…";
    return { label, color: "waiting", detail: host.message || label };
  }
  if (host?.state === "stopped" || host?.state === "failed") {
    const label = host.state === "stopped" ? "Stopped" : "Start failed";
    return { label, color: "offline", detail: host.message || "Start the harness", action: hostPending ? null : "start" };
  }
  if (connected) {
    const canStop = host?.state === "running" && host.mode === "headless" && !hostPending;
    const detail = canStop ? "Stop the harness" : host?.mode && host.mode !== "headless"
      ? "Close the old desktop to stop its harness." : "Connected to the local harness";
    return { label: "Connected", color: "online", detail, action: canStop ? "stop" : null };
  }
  return { label: "Connecting…", color: "waiting", detail: host?.message || connectionMessage };
}

export function bindHostControl(store) {
  const button = document.getElementById("connection");
  const dialog = document.getElementById("stop-harness");
  const feedback = document.getElementById("host-control-error");
  let commandError = "";
  let action;

  function render() {
    const state = store.state;
    const view = presentation(state);
    action = view.action;
    show(button, view);
    if (dialog.open && action !== "stop") dialog.close();
    const message = commandError || (state.host?.state === "failed" ? state.host.message ?? "" :
      view.label === "Connecting…" && state.snapshot ? view.detail : "");
    if (feedback.textContent !== message) feedback.textContent = message;
    feedback.hidden = !message;
  }

  async function send(command) {
    commandError = "";
    try {
      await store.hostCommand(command);
    } catch (error) {
      commandError = error.message || "Could not change the harness state.";
      render();
    }
  }

  button.addEventListener("click", () => {
    if (action === "start") send("start");
    else if (action === "stop") {
      dialog.returnValue = "";
      dialog.showModal();
    }
  });
  dialog.addEventListener("close", () => {
    if (dialog.returnValue === "yes" && action === "stop") send("stop");
  });
  store.subscribe(render);
  render();
}
