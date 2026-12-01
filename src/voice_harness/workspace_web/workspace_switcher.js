import { element } from "./view.js";

export function workspaceSwitcher(request, state, { capture, restore }) {
  const trigger = document.getElementById("workspace-name");
  const label = trigger.querySelector("span");
  const canvas = document.getElementById("workspace");
  const feedback = document.getElementById("workspace-save-status");
  const menu = document.getElementById("saved-workspaces");
  const choices = document.getElementById("workspace-choices");
  const editor = document.getElementById("workspace-editor");
  const form = editor.querySelector("form");
  const name = document.getElementById("workspace-name-input");
  const error = document.getElementById("workspace-name-error");
  const cancel = document.getElementById("cancel-workspace-save");
  const save = document.getElementById("save-workspace");
  let latest = JSON.stringify(state?.layout);
  let pending, writing;
  let busy = false, displayed = true;

  function controls() {
    trigger.disabled = !state || busy;
    name.disabled = save.disabled = cancel.disabled = busy;
  }

  function render() {
    label.textContent = state?.active ?? "Default";
    trigger.title = label.textContent;
    choices.replaceChildren(...(state?.names ?? []).filter(choice => choice !== state.active).map(choice => {
      const option = element("button", "", choice);
      option.type = "button";
      option.addEventListener("click", async () => {
        menu.hidePopover();
        await change({ select: choice }, feedback);
        trigger.focus();
      });
      return option;
    }));
    controls();
  }

  async function saveDrafts() {
    try {
      while (pending) {
        const draft = pending;
        pending = null;
        try {
          // Chromium limits the size of outstanding keepalive request bodies.
          const keepalive = new Blob([JSON.stringify(draft)]).size < 60 * 1024;
          await request("/api/layout", draft, keepalive);
          if (!busy) feedback.textContent = "";
        } catch (failure) {
          if (!pending) latest = "";
          if (!busy) feedback.textContent = failure.message || "Could not save the working layout.";
        }
      }
    } finally {
      writing = null;
    }
  }

  function layoutChanged() {
    if (!state || busy || !displayed) return;
    const layout = capture();
    const serialized = JSON.stringify(layout);
    if (serialized === latest) return;
    latest = serialized;
    pending = { revision: state.revision, layout };
    if (!writing) writing = saveDrafts();
  }

  async function change(action, message) {
    if (!state || busy) return false;
    const switching = "select" in action;
    busy = true;
    canvas.inert = switching;
    controls();
    message.textContent = "";
    let updated = false;
    try {
      await writing;
      state = await request("/api/workspaces", { revision: state.revision, ...action });
      latest = JSON.stringify(state.layout);
      if (switching) {
        displayed = false;
        restore(state.layout);
        displayed = true;
      }
      updated = true;
      feedback.textContent = "";
      return true;
    } catch (failure) {
      message.textContent = displayed ? failure.message || "Could not update the workspace." :
        "Could not display this workspace. Choose another or reopen Monitor.";
      return false;
    } finally {
      busy = false;
      canvas.inert = false;
      render();
      if (updated) layoutChanged();
    }
  }

  document.getElementById("save-workspace-as").addEventListener("click", () => {
    menu.hidePopover();
    form.reset();
    error.textContent = "";
    editor.showModal();
  });
  cancel.addEventListener("click", () => editor.close());
  editor.addEventListener("cancel", event => { if (busy) event.preventDefault(); });
  editor.addEventListener("close", () => trigger.focus());
  form.addEventListener("submit", async event => {
    event.preventDefault();
    const value = name.value.trim();
    if (!value) {
      error.textContent = "Enter a workspace name.";
      name.focus();
      return;
    }
    if (await change({ name: value, layout: capture() }, error)) editor.close();
    else name.focus();
  });
  if (!state) feedback.textContent = "Could not load saved workspaces.";
  render();
  return layoutChanged;
}
