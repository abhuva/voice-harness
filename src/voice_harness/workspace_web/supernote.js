import { button, field, status } from "./operator_forms.js";
import { choiceList, element, localPanel, localTime, setText } from "./view.js";

const endpoint = "/api/supernote";

export function supernotePanel(request) {
  return localPanel("Supernote", "▤", (panel, signal) => {
    const form = element("form", "supernote-browse");
    const address = field(form, "Browse & Access address", "text", {
      required: true, maxLength: 80, autocomplete: "off", spellcheck: false, placeholder: "192.168.1.25",
    });
    const browse = button(form, "Browse", undefined, true);
    browse.type = "submit";
    form.addEventListener("submit", event => {
      event.preventDefault();
      command({ action: "browse", address: address.value });
    });

    const device = element("section", "supernote-section");
    device.setAttribute("aria-label", "Notes on Supernote");
    const location = element("p", "muted");
    device.append(location);
    const entries = field(device, "On Supernote", "select");
    const deviceActions = element("div", "supernote-actions");
    const up = button(deviceActions, "Parent folder", () => command({ action: "up" }));
    const pull = button(deviceActions, "Pull note", () => {
      const entry = selectedEntry();
      if (entry) command({ action: entry.directory ? "folder" : "import", entry: entry.id });
    }, true);
    device.append(deviceActions);

    const progress = element("div", "supernote-progress");
    const feedback = status(progress, "Opening Supernote…");
    const cancel = button(progress, "Cancel", () => command({ action: "cancel", job: snapshot.job.id }));

    const library = element("section", "supernote-section");
    library.setAttribute("aria-label", "Imported notebooks");
    const notes = field(library, "Imported notebooks", "select");
    const open = button(library, "Open notebook", () => viewPage(selectedNote(), 0));
    const reader = element("section", "supernote-reader");
    reader.setAttribute("aria-label", "Notebook preview");
    const pager = element("div", "supernote-actions");
    const previous = button(pager, "Previous page", () => viewPage(snapshot.preview, snapshot.preview.index - 1));
    const pageNumber = element("span");
    pager.append(pageNumber);
    const next = button(pager, "Next page", () => viewPage(snapshot.preview, snapshot.preview.index + 1));
    const title = element("h3");
    const image = element("img", "supernote-page");
    image.hidden = true;
    reader.append(title, pager);
    const pageStatus = status(reader);
    const recognized = element("details", "supernote-recognition");
    recognized.append(element("summary", "", "Recognized text"));
    const text = element("p");
    recognized.append(text);
    reader.append(recognized, image);
    panel.append(form, device, progress, library, reader);

    let snapshot, pending = false, recovering = false, addressEdited = false, timer, error = "", pageKey, shownNote;
    const send = (path, data) => request(path, data, false, signal);
    const selectedEntry = () => snapshot?.entries.find(entry => entry.id === entries.value);
    const selectedNote = () => snapshot?.notes.find(note => note.id === notes.value);
    const busy = () => pending || recovering || snapshot?.job?.state === "running";

    address.addEventListener("input", () => { addressEdited = true; });
    entries.addEventListener("change", renderControls);
    notes.addEventListener("change", renderControls);
    signal.addEventListener("abort", () => clearTimeout(timer), { once: true });

    function renderControls() {
      const blocked = !snapshot || busy();
      const entry = selectedEntry();
      address.disabled = browse.disabled = blocked;
      up.disabled = blocked || !snapshot?.hasParent;
      entries.disabled = blocked || !snapshot?.entries.length;
      pull.disabled = blocked || !entry;
      setText(pull, entry?.directory ? "Open folder" : "Pull note");
      notes.disabled = blocked || !snapshot?.notes.length;
      open.disabled = blocked || !selectedNote();
      previous.disabled = blocked || !snapshot?.preview?.index;
      next.disabled = blocked || !snapshot?.preview || snapshot.preview.index + 1 >= snapshot.preview.pages;
      cancel.hidden = !snapshot?.canCancel;
      cancel.disabled = pending;
    }

    function render() {
      if (!addressEdited) address.value = snapshot?.address ?? "";
      const folder = snapshot?.folder;
      setText(location, folder === null || folder === undefined
        ? "Enable Browse & Access on the tablet, then enter the address it shows."
        : `${snapshot.address} · ${folder}`);
      const available = snapshot?.entries ?? [];
      choiceList(entries, [["", available.length ? "Choose a folder or note" : "No folders or notes listed"],
        ...available.map(entry => [entry.id, entry.directory ? entry.name + "/" : entry.name])], selectedEntry()?.id ?? "");
      const saved = snapshot?.notes ?? [];
      const currentNote = snapshot?.preview?.id;
      const selection = currentNote && currentNote !== shownNote ? currentNote : selectedNote()?.id ?? saved[0]?.id ?? "";
      shownNote = currentNote;
      choiceList(notes, saved.length ? saved.map(note => [note.id, `${note.name} · ${localTime(note.imported, true)}`])
        : [["", "No notebooks imported"]], selection);
      setText(feedback, error || snapshot?.job?.message || (snapshot ? "" : "Opening Supernote…"));
      if (error || ["failed", "interrupted"].includes(snapshot?.job?.state)) feedback.dataset.kind = "error";
      else delete feedback.dataset.kind;
      renderControls();
      showPreview(snapshot?.preview);
    }

    async function showPreview(preview) {
      reader.hidden = !preview;
      if (!preview) {
        pageKey = undefined;
        image.hidden = true;
        image.removeAttribute("src");
        setText(text, "");
        return;
      }
      const key = `${preview.id}/${preview.revision}/${preview.index}`;
      if (key === pageKey) return;
      pageKey = key;
      setText(title, preview.name);
      setText(pageNumber, `Page ${preview.index + 1} of ${preview.pages}`);
      image.alt = `Handwritten page ${preview.index + 1}`;
      image.hidden = true;
      recognized.hidden = true;
      pageStatus.hidden = false;
      delete pageStatus.dataset.kind;
      setText(pageStatus, "Loading page…");
      try {
        const page = await send(endpoint + "/page/" + key);
        if (signal.aborted || key !== pageKey) return;
        image.src = "data:image/png;base64," + page.image;
        image.hidden = false;
        pageStatus.hidden = true;
        recognized.hidden = false;
        setText(text, page.text || "No recognized text is available for this page.");
      } catch (failure) {
        if (signal.aborted || key !== pageKey) return;
        pageKey = undefined;
        pageStatus.dataset.kind = "error";
        setText(pageStatus, failure.message);
      }
    }

    function viewPage(note, index) {
      if (note) command({ action: "view", note: note.id, revision: note.revision, index });
    }

    async function command(data) {
      if (pending || (data && data.action !== "cancel" && busy())) return;
      clearTimeout(timer);
      pending = true;
      if (data) error = "";
      renderControls();
      try {
        const fresh = await send(endpoint, data);
        if (!recovering || fresh.job?.id !== snapshot?.job?.id || fresh.job?.stage !== snapshot?.job?.stage ||
            fresh.job?.state !== snapshot?.job?.state || fresh.job?.state === "running") error = "";
        snapshot = fresh;
        recovering = false;
      } catch (failure) {
        error = failure.message;
        if (data) recovering = true;
      } finally {
        pending = false;
        if (!signal.aborted) {
          render();
          if (recovering || !snapshot || snapshot.job?.state === "running")
            timer = setTimeout(command, error ? 1000 : 225);
        }
      }
    }

    render();
    command();
  }, { minSize: { width: 285, height: 255 }, className: "supernote-panel" });
}
