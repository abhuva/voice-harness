import { button, status } from "./operator_forms.js";
import { headingSlug, renderMarkdown, splitFrontmatter } from "./session_markdown.js";
import { element, setHidden, setText } from "./view.js";
import { openFloatingPanel } from "./workspace_desktop.js";
import { basesPanel } from "./bases.js";

export const FILE_EDITOR = "fileEditor";
const AUTOSAVE_DELAY = 450;

function iconToggle(toolbar, label, icon, change) {
  const control = button(toolbar, "", change);
  control.classList.add("file-editor-toggle");
  control.setAttribute("aria-label", label);
  const marker = element("span", `file-editor-icon file-editor-icon-${icon}`);
  marker.setAttribute("aria-hidden", "true");
  control.append(marker);
  return control;
}

export function fileEditors(request, { windows, openDocument, openWeb }) {
  const documents = new Map();
  const send = body => request("/api/editor", body, false, AbortSignal.timeout(8000));
  const changed = doc => doc.text !== doc.saved;
  const publish = doc => doc.listeners.forEach(render => render());
  const active = doc => { if (doc.kind === "markdown" || doc.kind === "canvas")
    window.dispatchEvent(new CustomEvent("bases-active-document", { detail: { document: doc.document } })); };

  async function openBaseNote(root, path, origin, signal, fragment = "") {
    if (!/\.(?:md|markdown|mdown|mkd)$/i.test(path)) {
      const query = new URLSearchParams({ root, path }).toString().replaceAll("+", "%20");
      window.open("/native/bases/open?" + query, "_blank");
      return;
    }
    const target = await request("/api/bases", { action: "open-note", root, path, fragment }, false, signal);
    if (!signal.aborted) showDocument(target, origin);
  }

  function releaseText(doc) {
    if (!doc.listeners.size && !doc.loading && !doc.saving && !changed(doc)) {
      doc.text = doc.saved = "";
      doc.loaded = false;
    }
  }

  function load(doc) {
    if (doc.loading) return doc.loading;
    doc.generation++;
    doc.failure = null;
    doc.loadFailed = false;
    doc.loading = (async () => {
      try {
        const result = await send({ action: "read", document: doc.document });
        receive(doc, result);
      } catch (error) {
        doc.failure = error;
        doc.loadFailed = true;
      } finally {
        doc.loading = null;
        releaseText(doc);
        publish(doc);
      }
    })();
    publish(doc);
    return doc.loading;
  }

  function save(doc) {
    clearTimeout(doc.timer);
    if (doc.saving) return doc.saving;
    if (!changed(doc) || doc.loading) return true;
    if (doc.failure?.code === "file-changed") return false;
    doc.generation++;
    doc.failure = null;
    doc.saving = (async () => {
      try {
        while (changed(doc)) {
          const text = doc.text;
          const result = await send({ action: "save", document: doc.document, revision: doc.revision, text });
          doc.saved = text;
          doc.revision = result.revision;
        }
        return true;
      } catch (error) {
        doc.failure = error;
        return false;
      } finally {
        doc.saving = null;
        releaseText(doc);
        publish(doc);
      }
    })();
    publish(doc);
    return doc.saving;
  }

  function edit(doc, text) {
    doc.generation++;
    doc.text = text;
    doc.loadFailed = false;
    clearTimeout(doc.timer);
    if (doc.failure?.code !== "file-changed") {
      doc.failure = null;
      if (changed(doc) && !doc.saving) doc.timer = setTimeout(() => save(doc), AUTOSAVE_DELAY);
    }
    publish(doc);
  }

  async function close(doc) {
    if (await save(doc)) return true;
    if (!window.confirm("The file could not be saved. Close the editor and discard your unsaved changes?"))
      return false;
    doc.text = doc.saved;
    doc.failure = null;
    return true;
  }

  function receive(doc, result) {
    doc.generation++;
    doc.text = doc.saved = result.text;
    doc.revision = result.revision;
    doc.loaded = true;
    doc.failure = null;
  }

  function register(target) {
    const id = `document-${target.document}`;
    let doc = documents.get(id);
    if (!doc) {
      doc = { document: target.document, name: target.name, kind: target.kind,
        readOnly: !!target.readOnly, mode: target.readOnly ? "rendered" : "source",
        text: "", saved: "", generation: 0, listeners: new Set() };
      documents.set(id, doc);
    }
    if ((!doc.listeners.size || doc.readOnly) && !changed(doc) && !doc.saving && !doc.loading) receive(doc, target);
    return doc;
  }

  function showDocument(target, origin) {
    const id = `document-${target.document}`;
    const doc = register(target);
    active(doc);
    const existing = windows().find(view => view.id === id);
    if (target.fragment && doc.kind === "markdown") {
      doc.mode = "rendered";
      doc.anchor = target.fragment;
    }
    if (existing) {
      existing.focus();
      publish(doc);
    } else {
      openFloatingPanel(origin.workspace, FILE_EDITOR, { id, title: doc.name });
    }
  }

  function mountDocument(root, view, doc, { embedded = false } = {}) {
    if (!doc) return;
    const panel = element("section", "view-body file-editor");
    const toolbar = element("div", "file-editor-toolbar");
    const modes = element("div", "file-editor-modes");
    modes.setAttribute("role", "group");
    modes.setAttribute("aria-label", "Markdown view");
    const modeToggle = iconToggle(modes, "Rendered preview", "preview", () => {
      doc.mode = doc.mode === "source" ? "rendered" : "source";
      render();
      if (doc.mode === "source") editor.focus();
      else {
        preview.focus();
        void save(doc);
      }
    });
    const frontmatterToggle = iconToggle(modes, "Show frontmatter", "frontmatter", () => {
      doc.showFrontmatter = !doc.showFrontmatter;
      render();
    });
    toolbar.append(modes);
    const indicator = status(toolbar);
    indicator.classList.add("file-editor-status");
    const reload = button(toolbar, "Reload from disk", () => {
      if (!changed(doc) || window.confirm("Reload the file and discard your unsaved changes?")) void load(doc);
    });
    const retry = button(toolbar, "Retry", () => doc.loadFailed ? void load(doc) : void save(doc));
    const insertBase = button(toolbar, "Insert new base", async () => {
      const requested = window.prompt("Base filename in this note’s folder", "Untitled.base")?.trim();
      if (!requested) return;
      const path = /\.base$/i.test(requested) ? requested : requested + ".base";
      insertBase.disabled = true;
      try {
        await request("/api/bases", { action: "create-base", document: doc.document, path }, false, AbortSignal.timeout(8000));
        while (doc.loading) await doc.loading;
        if (doc.loadFailed) throw new Error(`Created ${path}. Reload the note before embedding it.`);
        if (panel.isConnected) {
          edit(doc, doc.text.trimEnd() + `\n\n![[./${path}]]\n`);
          await save(doc);
        }
      } catch (error) {
        if (panel.isConnected) setText(linkFeedback, error.message);
      } finally {
        insertBase.disabled = false;
      }
    });
    const editor = element("textarea", "file-editor-source");
    editor.setAttribute("aria-label", `Edit ${doc.name}`);
    editor.spellcheck = false;
    const preview = element("article", "file-editor-preview");
    preview.setAttribute("aria-label", `Rendered ${doc.name}`);
    preview.tabIndex = 0;
    const metadata = element("pre", "file-editor-frontmatter");
    metadata.setAttribute("aria-label", "Frontmatter");
    const metadataText = element("code");
    metadata.append(metadataText);
    const body = element("div", "message-markdown");
    const linkNotice = element("div", "file-editor-link-notice");
    const linkFeedback = status(linkNotice);
    linkFeedback.classList.add("file-editor-link-status");
    preview.append(linkNotice, metadata, body);
    panel.append(toolbar, editor, preview);
    root.append(panel);

    let previewText, previewParts;
    const embeds = [];
    function embedBase(options) {
      const host = element("div", "file-editor-base");
      if (embeds.length >= 12) {
        host.textContent = "This preview can display up to 12 embedded bases.";
      } else {
        embeds.push(basesPanel(request, openBaseNote, { document: doc.document, ...options }).mount(host, view));
      }
      return host;
    }
    function clearEmbeds() {
      for (const unmount of embeds.splice(0)) unmount();
    }
    function renderCanvas() {
      body.replaceChildren();
      try {
        const { nodes } = JSON.parse(doc.text);
        for (const item of nodes) {
          if (item?.type === "file" && /\.base$/i.test(item.file)) {
            body.append(embedBase({ destination: item.file + (typeof item.subpath === "string" ? item.subpath : "") }));
          } else if (item?.type === "text" && typeof item.text === "string") {
            const text = element("div", "file-editor-canvas-text");
            renderMarkdown(text, item.text, { tables: true, bases: embedBase });
            body.append(text);
          }
        }
      } catch {
        body.append(element("p", "muted", "The Canvas source contains invalid JSON or nodes."));
      }
    }
    function render() {
      const markdown = doc.kind === "markdown";
      const previewable = markdown || doc.kind === "canvas";
      const showingPreview = previewable && doc.mode === "rendered";
      const conflict = doc.failure?.code === "file-changed";
      setHidden(modes, !previewable);
      setHidden(frontmatterToggle, !markdown);
      setHidden(editor, showingPreview || !doc.loaded);
      setHidden(preview, !showingPreview);
      setHidden(reload, doc.loading || doc.saving);
      setHidden(retry, !doc.failure || conflict || doc.loading || doc.saving);
      setHidden(insertBase, !markdown || doc.readOnly || !doc.loaded || !showingPreview);
      modeToggle.setAttribute("aria-pressed", String(showingPreview));
      modeToggle.title = showingPreview ? "Show source" : "Show rendered preview";
      editor.readOnly = !!doc.loading || doc.readOnly;
      if (editor.value !== doc.text) editor.value = doc.text;
      if (showingPreview && previewText !== doc.text) {
        clearEmbeds();
        previewText = doc.text;
        previewParts = markdown ? splitFrontmatter(doc.text) : { frontmatter: null };
        if (markdown) {
          setText(metadataText, previewParts.frontmatter);
          renderMarkdown(body, previewParts.body, { tables: true, links: true, blocks: true,
            bases: options => embedBase(options) });
        } else renderCanvas();
      }
      if (showingPreview && doc.anchor) {
        const fragment = doc.anchor;
        doc.anchor = null;
        requestAnimationFrame(() => jumpToHeading(fragment));
      }
      const hasFrontmatter = showingPreview && previewParts.frontmatter !== null;
      const showFrontmatter = hasFrontmatter && doc.showFrontmatter === true;
      frontmatterToggle.disabled = !hasFrontmatter;
      frontmatterToggle.setAttribute("aria-pressed", String(showFrontmatter));
      frontmatterToggle.title = showFrontmatter ? "Hide frontmatter" : "Show frontmatter in preview";
      setHidden(metadata, !showFrontmatter);

      let label = doc.readOnly ? "Read only" : "Saved", tone = "good";
      if (doc.failure) {
        label = doc.failure.message || "Could not reach Monitor.";
        tone = "warn";
      } else if (doc.loading) {
        label = doc.document ? "Reloading…" : "Opening…";
        tone = "warn";
      } else if (doc.saving || changed(doc)) {
        label = doc.saving ? "Saving…" : "Unsaved changes";
        tone = "warn";
      }
      setText(indicator, label);
      indicator.dataset.tone = tone;
      const badgeLabel = doc.failure ? "File error" : label;
      if (!embedded && view.badge?.label !== badgeLabel) view.setBadge({ dot: true, tone, label: badgeLabel });
    }

    function jumpToHeading(fragment) {
      const block = fragment.startsWith("^");
      const slug = block ? fragment.slice(1) : headingSlug(fragment);
      const heading = [...body.querySelectorAll(block ? "[data-block]" : "[data-heading]")]
        .find(node => node.dataset[block ? "block" : "heading"] === slug);
      if (!heading) {
        setText(linkFeedback, block ? "The linked block could not be found." : "The linked heading could not be found.");
        return;
      }
      heading.scrollIntoView({ block: "start", container: "nearest" });
      heading.tabIndex = -1;
      heading.focus({ preventScroll: true });
    }

    const linkRoutes = {
      anchor: target => jumpToHeading(target.fragment),
      editor: target => showDocument(target, view),
      document: openDocument ? target => openDocument(target, view) :
        target => setText(linkFeedback, `A viewer for ${target.name} is unavailable in Monitor.`),
      web: openWeb ? target => openWeb(target, view) :
        () => setText(linkFeedback, "A web viewer is unavailable in Monitor."),
    };
    async function follow(event) {
      const link = event.target.closest("a[data-destination]");
      if (!link || (event.type === "keydown" && event.key !== "Enter")) return;
      event.preventDefault();
      event.stopPropagation();
      setText(linkFeedback, "Opening link…");
      try {
        const target = await send({ action: "follow", document: doc.document, destination: link.dataset.destination });
        if (!panel.isConnected) return;
        setText(linkFeedback, "");
        await linkRoutes[target.route](target);
      } catch (error) {
        if (panel.isConnected) setText(linkFeedback, error.message);
      }
    }
    body.addEventListener("click", follow);
    body.addEventListener("keydown", follow);
    panel.addEventListener("focusin", () => active(doc));

    editor.addEventListener("input", () => edit(doc, editor.value));
    editor.addEventListener("blur", () => {
      if (changed(doc) && !doc.failure) void save(doc);
    });
    panel.addEventListener("keydown", event => {
      if (!(event.ctrlKey || event.metaKey) || event.key.toLowerCase() !== "s") return;
      event.preventDefault();
      event.stopPropagation();
      void save(doc);
    });
    doc.listeners.add(render);
    if (!embedded) view.guardClose(() => close(doc));
    if (!doc.loaded && !doc.failure) void load(doc);
    render();
    return () => {
      clearEmbeds();
      doc.listeners.delete(render);
      if (changed(doc) && !doc.failure) void save(doc);
      queueMicrotask(() => releaseText(doc));
    };
  }

  let inbox;
  async function refreshInbox() {
    const doc = inbox;
    const idle = () => doc?.listeners.size && !doc.saving && !doc.loading && !changed(doc);
    if (!idle()) return;
    const { generation, revision } = doc;
    try {
      const current = await send({ action: "read", document: doc.document });
      if (idle() && doc.generation === generation && current.revision !== revision) {
        receive(doc, current);
        publish(doc);
      }
    } catch { /* The editor reports errors on explicit reads and saves. */ }
  }

  return {
    type: { title: "File editor", icon: "▤", minSize: { width: 290, height: 220 },
      mount: (root, view) => mountDocument(root, view, documents.get(view.id)) },
    inboxType: {
      title: "Inbox", icon: "▤", singleton: true, minSize: { width: 290, height: 220 },
      mount(root, view) {
        const lifetime = new AbortController();
        const panel = element("div", "view-body");
        const feedback = status(panel, "Opening inbox.md…");
        root.append(panel);
        let unmount, refreshTimer;
        async function poll() {
          if (view.visible && !document.hidden) await refreshInbox();
          if (!lifetime.signal.aborted) refreshTimer = setTimeout(poll, 1800);
        }
        async function open() {
          retry.hidden = true;
          try {
            const target = await request("/api/tasks", { action: "open-inbox" }, false, lifetime.signal);
            if (lifetime.signal.aborted) return;
            inbox = register(target);
            panel.remove();
            unmount = mountDocument(root, view, inbox);
            refreshTimer = setTimeout(poll, 1800);
          } catch (error) {
            if (!lifetime.signal.aborted) {
              setText(feedback, error.message);
              retry.hidden = false;
            }
          }
        }
        const retry = button(panel, "Retry", open);
        void open();
        return () => {
          lifetime.abort();
          clearTimeout(refreshTimer);
          unmount?.();
        };
      },
    },
    async flushInbox() {
      if (inbox && !await save(inbox)) throw new Error("Save inbox.md before processing it.");
    },
    refreshInbox,
    async flushDocuments() {
      const saved = await Promise.all([...documents.values()].map(save));
      return saved.every(Boolean);
    },
    async openTask(id, origin, signal) {
      const target = await request("/api/tasks", { action: "open-task", id }, false, signal);
      if (!signal.aborted) showDocument(target, origin);
    },
    openBaseNote,
    embed(root, view, target) {
      const doc = register(target);
      return {
        unmount: mountDocument(root, view, doc, { embedded: true }),
        close: () => close(doc),
        async flush() {
          if (!await save(doc)) throw new Error("Save the prompt file before activating it.");
          return doc.revision;
        },
      };
    },
    async openCodexLink(session, destination, wiki, origin, signal) {
      const target = await send({ action: "follow-codex", session, destination, wiki });
      if (!signal.aborted) showDocument(target, origin);
    },
    async open(entry, origin, signal) {
      const target = await send({ action: "open", entry });
      if (!signal.aborted) showDocument(target, origin);
    },
  };
}
