import { element } from "./view.js";

const RESUME_DELAY = 250;
const RESUME_ERROR = "Could not save your working layout.";
const ACTIVE_CHANGED = "The active workspace changed in another window. Choose a saved workspace to continue.";

function revisionConflict(error) {
  return error.status === 409 && error.message.includes("changed in another window");
}

export function workspaceSwitcher(request, state, { captureSaved, captureMap, restore }) {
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
  let resumePaused = false;
  let operation, checkpoint, timer;
  let lastCheckpoint = JSON.stringify(captureSaved());

  function controls() {
    mapButton.disabled = !state || busy;
    trigger.disabled = mapButton.disabled;
    saveCurrent.disabled = saveMap.disabled = !state || busy;
    name.disabled = save.disabled = cancel.disabled = busy;
  }

  function render() {
    label.textContent = state?.active ?? "Default";
    trigger.title = label.textContent;
    saveCurrent.title = `Update the saved layout for ${label.textContent}`;
    choices.replaceChildren(...(state?.names ?? []).map(choice => {
      const option = element("button", "", choice);
      option.type = "button";
      option.title = `Load the saved layout for ${choice}`;
      if (choice === state.active) option.setAttribute("aria-current", "true");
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

  async function writeWorkspace(action) {
    const write = revision => request("/api/workspaces", { revision, ...action });
    const resuming = "resume" in action;
    try {
      return await write(state.revision);
    } catch (failure) {
      if ((!resuming && !("select" in action)) || !revisionConflict(failure)) throw failure;
      const refreshed = await request("/api/workspaces");
      if (resuming) {
        if (refreshed.active !== state.active) {
          resumePaused = true;
          throw new Error(ACTIVE_CHANGED);
        }
        state = refreshed;
        render();
      }
      return write(refreshed.revision);
    }
  }

  function saveResume() {
    if (busy) return true;
    if (checkpoint) return checkpoint;
    const layout = captureSaved();
    const snapshot = JSON.stringify(layout);
    if (snapshot === lastCheckpoint) return true;
    if (!state || resumePaused) return false;
    checkpoint = writeWorkspace({ resume: layout })
      .then(() => {
        lastCheckpoint = snapshot;
        if ([RESUME_ERROR, ACTIVE_CHANGED].includes(feedback.textContent)) report(feedback, "");
        return true;
      }, failure => {
        if (!busy) report(feedback, failure.message === ACTIVE_CHANGED ? ACTIVE_CHANGED : RESUME_ERROR, true);
        return false;
      }).finally(() => { checkpoint = null; });
    return checkpoint;
  }

  function layoutChanged() {
    clearTimeout(timer);
    timer = setTimeout(async () => {
      await checkpoint;
      await saveResume();
    }, RESUME_DELAY);
  }

  async function flushResume() {
    clearTimeout(timer);
    await operation;
    clearTimeout(timer);
    await checkpoint;
    return saveResume();
  }

  function change(action, message, confirmation = "") {
    if (!state || busy) return Promise.resolve(false);
    busy = true;
    operation = applyChange(action, message, confirmation);
    return operation;
  }

  async function applyChange(action, message, confirmation) {
    const switching = "select" in action;
    canvas.inert = mapCanvas.inert = switching;
    controls();
    report(message, switching ? "Switching workspace…" : "Saving…");
    let restoring = false;
    try {
      await checkpoint;
      state = await writeWorkspace(action);
      if (switching) {
        restoring = true;
        restore(state.layout);
        lastCheckpoint = JSON.stringify(captureSaved());
        resumePaused = false;
      } else if ("layout" in action) {
        lastCheckpoint = JSON.stringify(action.layout);
        resumePaused = false;
      }
      report(feedback, confirmation);
      return true;
    } catch (failure) {
      if (!restoring && revisionConflict(failure)) {
        report(message, "Reloading saved workspaces…");
        try {
          const refreshed = await request("/api/workspaces");
          const activeChanged = refreshed.active !== state.active;
          if (activeChanged) {
            restore(refreshed.resume ?? refreshed.layout);
            lastCheckpoint = JSON.stringify(captureSaved());
            resumePaused = false;
          }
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
      layoutChanged();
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
    layoutChanged,
    flushResume,
    setMapOpen(open) {
      actions.hidden = open;
      saveMap.hidden = !open;
      controls();
    },
    get state() { return state; },
    get busy() { return busy; },
  };
}
