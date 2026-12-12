import { button, status } from "./operator_forms.js";
import { element, localPanel, setText } from "./view.js";

const endpoint = "/api/ocr";
const formats = [["md", "Markdown"], ["json", "JSON"], ["html", "HTML"]];
const previewTags = new Set("H1 H2 H3 H4 H5 H6 P BR HR DIV SPAN STRONG B EM I U S SUP SUB BLOCKQUOTE PRE CODE OL UL LI DL DT DD TABLE CAPTION THEAD TBODY TFOOT TR TH TD FIGURE FIGCAPTION IMG".split(" "));
const discardedTags = new Set(["SCRIPT", "STYLE", "TITLE", "IFRAME", "OBJECT", "EMBED", "FORM", "TEMPLATE"]);

function documentPreview(text) {
  const parsed = element("template");
  parsed.innerHTML = text;
  const result = document.createDocumentFragment();
  function append(source, parent) {
    if (source.nodeType === Node.TEXT_NODE) {
      parent.append(document.createTextNode(source.data));
      return;
    }
    if (source.nodeType !== Node.ELEMENT_NODE || discardedTags.has(source.tagName)) return;
    if (!previewTags.has(source.tagName)) {
      for (const child of source.childNodes) append(child, parent);
      return;
    }
    const node = element(source.localName);
    if (source.tagName === "IMG") {
      const url = source.getAttribute("src") ?? "";
      if (!/^data:image\/(?:png|jpeg|gif|webp);base64,[A-Za-z0-9+/=]+$/i.test(url)) return;
      node.alt = source.getAttribute("alt") ?? "";
      node.src = url;
    }
    if (source.tagName === "TH" || source.tagName === "TD") {
      node.colSpan = source.colSpan;
      node.rowSpan = source.rowSpan;
    }
    for (const child of source.childNodes) append(child, node);
    parent.append(node);
  }
  for (const child of parsed.content.childNodes) append(child, result);
  return result;
}

export function ocrPanel(request) {
  return localPanel("OCR", "▤", (panel, signal) => {
    const toolbar = element("div", "ocr-toolbar");
    const choose = button(toolbar, "Choose file…", () => window.open("/native/picker/ocr-file", "_blank"));
    const filename = element("span", "ocr-filename", "No file selected");
    toolbar.append(filename);
    const start = button(toolbar, "Run OCR", () => command({ action: "start", selection: snapshot.selection.id }), true);
    const cancel = button(toolbar, "Cancel", () => command({ action: "cancel", job: snapshot.job.id }));
    const feedback = status(panel, "Opening OCR…");
    const results = element("section", "ocr-results");
    results.setAttribute("aria-label", "OCR outputs");
    const tabs = element("div", "ocr-toolbar");
    tabs.role = "group";
    tabs.setAttribute("aria-label", "Output format");
    const outputStatus = status(results);
    const output = element("div", "ocr-output");
    const buttons = new Map(formats.map(([id, label]) => [id, button(tabs, label, () => {
      format = id;
      showOutput();
    })]));
    results.prepend(tabs);
    results.append(output);
    panel.prepend(toolbar);
    panel.append(results);

    let snapshot, pending = false, error = "", timer, generation = 0, format = "md", displayKey, outputGeneration = 0;
    const active = () => ["running", "cancelling"].includes(snapshot?.job?.state);
    const send = (path, data) => request(path, data, false, signal);

    function render() {
      const job = snapshot?.job;
      const busy = pending || active();
      const configError = snapshot?.configurationError;
      choose.disabled = !snapshot || busy || !!configError;
      start.disabled = !snapshot?.selection || busy;
      setText(start, snapshot?.office ? "Run OCR on Office PC" : "Run OCR");
      cancel.hidden = !snapshot?.canCancel && job?.state !== "cancelling";
      cancel.disabled = pending || !snapshot?.canCancel;
      setText(filename, snapshot?.selection?.name ?? "No file selected");
      filename.title = snapshot?.selection?.name ?? "";
      const count = job?.pages ? " (" + job.pages + (job.pages === 1 ? " page)" : " pages)") : "";
      const prompt = snapshot?.office ? "Choose a PDF or image from Nextcloud." : "Select a PDF or image to run Granite Docling V2.";
      const label = job ? job.name + " · " + job.message + count : prompt;
      setText(feedback, error || configError || (snapshot ? label : "Opening OCR…"));
      if (error || configError || ["failed", "interrupted", "partial"].includes(job?.state)) feedback.dataset.kind = "error";
      else delete feedback.dataset.kind;
      showOutput();
    }

    async function showOutput() {
      const job = snapshot?.job;
      results.hidden = !["completed", "partial"].includes(job?.state);
      for (const [id, control] of buttons) control.setAttribute("aria-pressed", String(id === format));
      const key = results.hidden ? null : job.id + "/" + format;
      if (key === displayKey) return;
      displayKey = key;
      const version = ++outputGeneration;
      output.replaceChildren();
      delete outputStatus.dataset.kind;
      setText(outputStatus, key ? "Loading output…" : "");
      if (!key) return;
      const html = format === "html";
      try {
        const result = await send(endpoint + "/" + key);
        if (signal.aborted || version !== outputGeneration) return;
        const source = element("pre", "ocr-source", result.text);
        source.tabIndex = 0;
        if (html) {
          const preview = element("div", "ocr-html");
          preview.tabIndex = 0;
          preview.setAttribute("aria-label", "HTML preview");
          preview.append(documentPreview(result.text));
          const details = element("details", "ocr-html-source");
          details.append(element("summary", "", "HTML source"), source);
          output.append(preview, details);
        } else {
          output.append(source);
        }
        setText(outputStatus, result.truncated ? "Preview limited to 8 MiB. Full export saved in " + result.folder : "");
      } catch (failure) {
        if (signal.aborted || version !== outputGeneration) return;
        displayKey = undefined;
        outputStatus.dataset.kind = "error";
        setText(outputStatus, failure.message);
      }
    }

    function schedule() {
      clearTimeout(timer);
      if (signal.aborted) return;
      if (active()) timer = setTimeout(refresh, 600);
      else if (!snapshot) timer = setTimeout(refresh, 1500);
    }

    async function refresh() {
      if (pending || signal.aborted) return;
      const version = ++generation;
      try {
        const current = await send(endpoint);
        if (signal.aborted || version !== generation) return;
        snapshot = current;
        error = "";
      } catch (failure) {
        if (signal.aborted || version !== generation) return;
        error = failure.message;
      }
      render();
      schedule();
    }

    async function command(data) {
      if (pending) return;
      clearTimeout(timer);
      generation++;
      pending = true;
      error = "";
      render();
      setText(feedback, data.action === "start" ? "Starting OCR…" : "Cancelling OCR…");
      try {
        snapshot = await send(endpoint, data);
      } catch (failure) {
        if (signal.aborted) return;
        error = failure.message;
        try { snapshot = await send(endpoint); } catch { /* Keep the request error visible. */ }
      } finally {
        pending = false;
        if (!signal.aborted) {
          render();
          schedule();
        }
      }
    }

    window.addEventListener("ocr-file", ({ detail }) => {
      if (detail.error) {
        error = detail.error;
        render();
      } else if (detail.selected) refresh();
    }, { signal });
    signal.addEventListener("abort", () => clearTimeout(timer), { once: true });
    render();
    refresh();
  }, { className: "ocr-panel", minSize: { width: 330, height: 210 } });
}
