import { element } from "./view.js";

export function workspaceSwitcher(request, state, { capture, captureSaved, captureMap, restore }) {
  const trigger = document.getElementById("workspace-name");
  const label = trigger.querySelector("span");
  const canvas = document.getElementById("workspace");
  const mapCanvas = document.getElementById("workspace-map");
  const mapButton = document.getElementById("workspace-map-button");
  const feedback = document.getElementById("workspace-save-status");
  const menu = document.getElementById("saved-workspaces");
  const choices = document.getElementById("workspace-choices");
  const actions = document.querySelector(".workspace-save-action");
  const saveCurrent = document.getElementById("save-current-workspace");
  const saveMap = document.getElementById("save-map");
  const editor = document.getElementById("workspace-editor");
  const form = editor.querySelector("form");
  const name = document.getElementById("workspace-name-input");
  const error = document.getElementById("workspace-name-error");
  const cancel = document.getElementById("cancel-workspace-save");
  const save = document.getElementById("save-workspace");
  let busy = false;

  function controls() {
    mapButton.disabled = !state || busy;
    trigger.disabled = mapButton.disabled || (actions.hidden && state.names.length < 2);
    saveCurrent.disabled = saveMap.disabled = !state || busy;
    name.disabled = save.disabled = cancel.disabled = busy;
  }

  function render() {
    label.textContent = state?.active ?? "Default";
    trigger.title = label.textContent;
    saveCurrent.title = `Update the saved layout for ${label.textContent}`;
    choices.replaceChildren(...(state?.names ?? []).filter(choice => choice !== state.active).map(choice => {
      const option = element("button", "", choice);
      option.type = "button";
      option.addEventListener("click", async () => {
        menu.hidePopover();
        await select(choice);
        if (document.activeElement === document.body) trigger.focus();
      });
      return option;
    }));
    controls();
  }

  function report(message, text, failed = false) {
    message.textContent = text;
    if (failed) message.dataset.kind = "error";
    else delete message.dataset.kind;
  }

  async function change(action, message, confirmation = "") {
    if (!state || busy) return false;
    const switching = "select" in action;
    const same = switching && action.select === state.active;
    busy = true;
    canvas.inert = mapCanvas.inert = switching;
    controls();
    report(message, switching ? "Switching workspace…" : "Saving…");
    let restoring = false;
    try {
      if (!same) state = await request("/api/workspaces", { revision: state.revision, ...action });
      if (switching) {
        restoring = true;
        restore(same ? capture() : state.layout);
      }
      report(feedback, confirmation);
      return true;
    } catch (failure) {
      if (!restoring && failure.status === 409 && failure.message.includes("changed in another window")) {
        report(message, "Reloading saved workspaces…");
        try {
          const refreshed = await request("/api/workspaces");
          const activeChanged = refreshed.active !== state.active;
          if (activeChanged) restore(refreshed.layout);
          state = refreshed;
          report(message, activeChanged ? `Switched to ${state.active}. Review the layout before retrying.` :
            "Saved workspaces reloaded. You can try again.", true);
          return false;
        } catch {
          // Keep the original conflict message if the saved state could not be restored.
        }
      }
      report(message, restoring ? "Could not display this workspace. Choose another or reopen Monitor." :
        failure.message || "Could not update the workspace.", true);
      return false;
    } finally {
      busy = false;
      canvas.inert = mapCanvas.inert = false;
      render();
    }
  }

  const select = choice => change({ select: choice }, feedback);

  saveCurrent.addEventListener("click", () => {
    menu.hidePopover();
    void change({ layout: captureSaved() }, feedback, "Workspace saved.");
  });
  saveMap.addEventListener("click", () => {
    void change({ save_map: captureMap() }, feedback, "Map saved.");
  });
  document.getElementById("save-workspace-as").addEventListener("click", () => {
    menu.hidePopover();
    form.reset();
    report(error, "");
    editor.showModal();
  });
  cancel.addEventListener("click", () => editor.close());
  editor.addEventListener("cancel", event => { if (busy) event.preventDefault(); });
  editor.addEventListener("close", () => trigger.focus());
  form.addEventListener("submit", async event => {
    event.preventDefault();
    const value = name.value.trim();
    if (!value) {
      report(error, "Enter a workspace name.", true);
      name.focus();
      return;
    }
    if (await change({ name: value, layout: captureSaved() }, error, "Workspace saved.")) editor.close();
    else name.focus();
  });
  if (!state) report(feedback, "Could not load saved workspaces.", true);
  render();
  return {
    select,
    setMapOpen(open) {
      actions.hidden = open;
      saveMap.hidden = !open;
      controls();
    },
    get state() { return state; },
    get busy() { return busy; },
  };
}
