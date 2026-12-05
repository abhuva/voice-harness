import { imageInput } from "./workspace_images.js";

export function openFloatingPanel(workspace, type, options) {
  const stage = [...workspace.getLayoutRects().values()].find(({ node }) => node.kind === "stage")?.rect;
  const { clientWidth, clientHeight } = workspace.element;
  const width = Math.max(1, clientWidth * (stage?.w ?? 1));
  const height = Math.max(1, clientHeight * (stage?.h ?? 1));
  const w = Math.min(640 / width, 0.86);
  const h = Math.min(460 / height, 0.86);
  const step = workspace.getSnapshot().document.floating.length % 5 - 2;
  const x = (1 - w) / 2 + step * Math.min(20 / width, (1 - w) / 6);
  const y = (1 - h) / 2 + step * Math.min(20 / height, (1 - h) / 6);
  return workspace.open(type, { ...options, placement: { float: { x, y, w, h } } });
}

export function workspaceWallpaper(workspace, images, changed) {
  const presentation = workspace.closest(".workspace-body");
  const choose = document.getElementById("choose-workspace-wallpaper");
  const remove = document.getElementById("remove-workspace-wallpaper");
  const message = document.getElementById("workspace-wallpaper-status");
  const input = imageInput();
  message.after(input);
  let reference, generation = 0, importing = false;

  function report(text, failed = false) {
    message.textContent = text;
    if (failed) message.dataset.kind = "error";
    else delete message.dataset.kind;
  }

  function controls() {
    choose.disabled = importing;
    remove.disabled = importing || !reference;
  }

  async function display(id, ticket) {
    presentation.style.removeProperty("--workspace-wallpaper");
    delete workspace.dataset.wallpaper;
    if (!id) return;
    const url = await images.read(id);
    if (ticket !== generation) return;
    presentation.style.setProperty("--workspace-wallpaper", `url("${url}")`);
    workspace.dataset.wallpaper = "";
  }

  choose.addEventListener("click", () => input.click());
  remove.addEventListener("click", () => {
    reference = undefined;
    void display(reference, ++generation);
    controls();
    report("Wallpaper removed. Save workspace to update the named layout.");
    changed();
  });
  input.addEventListener("change", async () => {
    const [file] = input.files;
    input.value = "";
    if (!file || importing) return;
    const ticket = ++generation;
    importing = true;
    controls();
    report("Importing wallpaper…");
    try {
      const id = await images.import(file, "wallpaper");
      if (ticket !== generation) return;
      await display(id, ticket);
      if (ticket !== generation) return;
      reference = id;
      report("Wallpaper ready. Save workspace to update the named layout.");
      changed();
    } catch (error) {
      if (ticket === generation) {
        report(error.message || "Could not import the wallpaper.", true);
        void display(reference, ticket).catch(() => {});
      }
    } finally {
      if (ticket === generation) {
        importing = false;
        controls();
      }
    }
  });

  return {
    get reference() { return reference; },
    restore(id) {
      if (id === reference && !importing && (!id || "wallpaper" in workspace.dataset)) return;
      reference = id;
      importing = false;
      const ticket = ++generation;
      controls();
      report("");
      void display(id, ticket).catch(error => {
        if (ticket === generation) report(error.message || "Could not load the wallpaper.", true);
      });
    },
  };
}
