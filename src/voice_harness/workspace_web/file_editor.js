import { button, status } from "./operator_forms.js";
import { headingSlug, renderMarkdown } from "./session_markdown.js";
import { element, setHidden, setText } from "./view.js";

export const FILE_EDITOR = "fileEditor";
const AUTOSAVE_DELAY = 450;

function splitFrontmatter(text) {
  const opening = /^---[ \t]*\n/.exec(text);
  if (!opening) return { body: text, frontmatter: null };
  const contents = text.slice(opening[0].length);
  const closing = /^(?:---|\.\.\.)[ \t]*(?:\n|$)/m.exec(contents);
  if (!closing) return { body: text, frontmatter: null };
  const frontmatter = contents.slice(0, closing.index).replace(/\n$/, "");
  const firstProperty = frontmatter.split("\n").map(line => line.trim())
    .find(line => line && !line.startsWith("#"));
  if (frontmatter.trim() && !/^(?:[^:]+:(?:[ \t]|$)|\{)/.test(firstProperty ?? ""))
    return { body: text, frontmatter: null };
  return {
    body: contents.slice(closing.index + closing[0].length),
    frontmatter,
  };
}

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

  function releaseText(doc) {
    if (!doc.listeners.size && !doc.loading && !doc.saving && !changed(doc)) {
      doc.text = doc.saved = "";
      doc.loaded = false;
    }
  }

  function load(doc) {
    if (doc.loading) return doc.loading;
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
        text: "", saved: "", listeners: new Set() };
      documents.set(id, doc);
    }
    if ((!doc.listeners.size || doc.readOnly) && !changed(doc) && !doc.saving && !doc.loading) receive(doc, target);
    return doc;
  }

  function showDocument(target, origin) {
    const id = `document-${target.document}`;
    const doc = register(target);
    const existing = windows().find(view => view.id === id);
    if (target.fragment && doc.kind === "markdown") {
      doc.mode = "rendered";
      doc.anchor = target.fragment;
    }
    if (existing) {
      existing.focus(true);
      publish(doc);
    } else {
      const panel = origin.workspace.open(FILE_EDITOR, { id, title: doc.name, placement: "side" });
      if (panel) origin.workspace.navigation.frame(panel.panelId);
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
    function render() {
      const markdown = doc.kind === "markdown";
      const showingPreview = markdown && doc.mode === "rendered";
      const conflict = doc.failure?.code === "file-changed";
      setHidden(modes, !markdown);
      setHidden(editor, showingPreview || !doc.loaded);
      setHidden(preview, !showingPreview);
      setHidden(reload, doc.loading || doc.saving);
      setHidden(retry, !doc.failure || conflict || doc.loading || doc.saving);
      modeToggle.setAttribute("aria-pressed", String(showingPreview));
      modeToggle.title = showingPreview ? "Show source" : "Show rendered preview";
      editor.readOnly = !!doc.loading || doc.readOnly;
      if (editor.value !== doc.text) editor.value = doc.text;
      if (showingPreview && previewText !== doc.text) {
        previewText = doc.text;
        previewParts = splitFrontmatter(doc.text);
        setText(metadataText, previewParts.frontmatter);
        renderMarkdown(body, previewParts.body, { tables: true, links: true });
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
      const slug = headingSlug(fragment);
      const heading = [...body.querySelectorAll("[data-heading]")].find(node => node.dataset.heading === slug);
      if (!heading) {
        setText(linkFeedback, "The linked heading could not be found.");
        return;
      }
      preview.scrollTop += heading.getBoundingClientRect().top - preview.getBoundingClientRect().top;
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
      doc.listeners.delete(render);
      if (changed(doc) && !doc.failure) void save(doc);
      queueMicrotask(() => releaseText(doc));
    };
  }

  let closeAttempt, closeState;
  window.monitorEditorClose = attempt => {
    if (attempt !== closeAttempt) {
      closeAttempt = attempt;
      closeState = "saving";
      void Promise.all([...documents.values()].map(save)).then(saved => {
        if (attempt === closeAttempt) closeState = saved.every(Boolean) ? "ready" : "blocked";
      });
    }
    return closeState;
  };

  let inbox;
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
        let unmount;
        async function open() {
          retry.hidden = true;
          try {
            const target = await request("/api/tasks", { action: "open-inbox" }, false, lifetime.signal);
            if (lifetime.signal.aborted) return;
            inbox = register(target);
            panel.remove();
            unmount = mountDocument(root, view, inbox);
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
          unmount?.();
        };
      },
    },
    async flushInbox() {
      if (inbox && !await save(inbox)) throw new Error("Save inbox.md before processing it.");
    },
    async openTask(id, origin, signal) {
      const target = await request("/api/tasks", { action: "open-task", id }, false, signal);
      if (!signal.aborted) showDocument(target, origin);
    },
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
