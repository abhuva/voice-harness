import { button, field, status } from "./operator_forms.js";
import { choiceList, element } from "./view.js";

const endpoint = "/api/web-viewer";
const title = "Web Viewer";
const icon = "◎";

function report(message, text, failed = false) {
  message.textContent = text;
  if (failed) message.dataset.kind = "error";
  else delete message.dataset.kind;
}

export function webViewer(request, initial) {
  const events = new EventTarget();
  let shortcuts = initial.value?.shortcuts ?? [];
  let readError = initial.reason?.message;
  let shortcutOperations = Promise.resolve();
  const send = (payload, signal = AbortSignal.timeout(8000)) => request(endpoint, payload, false, signal);

  function update(data) {
    shortcuts = data.shortcuts;
    readError = undefined;
    events.dispatchEvent(new Event("change"));
    return data.shortcut;
  }

  function requestShortcuts(payload) {
    const operation = shortcutOperations.then(() => send(payload)).then(update);
    shortcutOperations = operation.catch(() => {});
    return operation;
  }

  const type = {
    title, icon, singleton: false, minSize: { width: 330, height: 240 },
    mount(root, view) {
      const lifetime = new AbortController();
      const { signal } = lifetime;
      const panel = element("section", "web-viewer");
      const addressBar = element("form", "web-viewer-toolbar");
      const address = field(addressBar, "Local URL", "text", {
        inputMode: "url", spellcheck: false, maxLength: 2048, placeholder: "http://127.0.0.1:4998/",
      });
      const go = button(addressBar, "Go", undefined, true);
      go.type = "submit";
      const reload = button(addressBar, "Reload", () => {
        const shortcut = shortcuts.find(item => item.id === currentShortcut?.id);
        void show(shortcut?.url ?? current, shortcut);
      });
      reload.title = "Reload the starting URL";
      const external = element("a", "button quiet", "Open in browser");
      external.target = "_blank";
      external.rel = "noopener noreferrer";
      addressBar.append(external);

      const shortcutBar = element("div", "web-viewer-toolbar");
      const saved = field(shortcutBar, "Saved sites", "select");
      const openSaved = button(shortcutBar, "Open site", () => {
        const shortcut = selected();
        if (shortcut) void show(shortcut.url, shortcut);
      });
      const add = button(shortcutBar, "Save shortcut…", () => editShortcut());
      const edit = button(shortcutBar, "Edit shortcut…", () => editShortcut(selected()));
      const retry = button(shortcutBar, "Reload shortcuts", async () => {
        retry.disabled = true;
        try {
          await requestShortcuts();
          if (!signal.aborted) report(message, current ? "" : "Enter a local URL.");
        } catch (error) {
          if (!signal.aborted) report(message, error.message, true);
        } finally {
          retry.disabled = false;
        }
      });

      const dialog = element("dialog", "web-viewer-dialog");
      const heading = element("h2", "", "Save site shortcut");
      heading.id = "web-shortcut-" + view.id;
      dialog.setAttribute("aria-labelledby", heading.id);
      const form = element("form", "dialog-stack");
      const name = field(form, "Shortcut name", "text", { required: true, maxLength: 80 });
      const destination = field(form, "Local URL", "text", { required: true, inputMode: "url", maxLength: 2048 });
      const actions = element("div", "dialog-actions");
      const remove = button(actions, "Remove shortcut", () => void changeShortcut("remove"));
      const cancel = button(actions, "Cancel", () => dialog.close());
      const save = button(actions, "Save shortcut", undefined, true);
      save.type = "submit";
      const dialogStatus = status(form);
      form.append(actions);
      dialog.append(heading, form);
      panel.append(addressBar, shortcutBar);
      const message = status(panel, readError || "Enter a local URL or choose a saved site.");
      message.classList.add("web-viewer-feedback");
      const page = element("div", "web-viewer-page");
      panel.append(page, dialog);
      root.append(panel);

      let current = "", currentShortcut, editing, loadTimer, pending = false, changing = false;
      const selected = () => shortcuts.find(item => item.id === saved.value);

      function controls() {
        choiceList(saved, [["", "Choose a site"], ...shortcuts.map(item => [item.id, item.title])],
          selected()?.id ?? "");
        go.disabled = pending;
        reload.disabled = pending || !current;
        external.hidden = !current;
        openSaved.disabled = pending || !saved.value;
        add.disabled = edit.disabled = pending;
        edit.hidden = !saved.value;
        retry.hidden = !readError;
      }

      function remember(shortcut) {
        currentShortcut = shortcut;
        view.setParams({ url: shortcut ? "" : current, shortcut: shortcut?.id ?? "" });
        const label = shortcut?.title ?? new URL(current).host;
        if (view.title !== label) view.setTitle(label);
        return label;
      }

      async function show(url, shortcut) {
        if (pending || signal.aborted) return;
        pending = true;
        controls();
        report(message, "Opening local site…");
        try {
          const result = await send({ action: "open", url: url.trim() },
            AbortSignal.any([signal, AbortSignal.timeout(8000)]));
          if (signal.aborted) return;
          current = result.url;
          address.value = current;
          external.href = current;
          const activeShortcut = shortcuts.find(item => item.id === shortcut?.id && item.url === current);
          saved.value = activeShortcut?.id ?? "";
          const frame = element("iframe");
          frame.title = remember(activeShortcut);
          frame.setAttribute("sandbox", "allow-scripts allow-same-origin allow-forms");
          frame.referrerPolicy = "no-referrer";
          clearTimeout(loadTimer);
          loadTimer = setTimeout(() => {
            if (message.textContent === "Opening local site…")
              report(message, "This site is taking longer to load. You can reload it or open it in your browser.");
          }, 12000);
          frame.addEventListener("load", () => {
            if (page.firstChild !== frame) return;
            clearTimeout(loadTimer);
            if (message.textContent === "Opening local site…" || message.textContent.startsWith("This site is taking"))
              report(message, "");
          });
          frame.src = current;
          page.replaceChildren(frame);
        } catch (error) {
          if (!signal.aborted) report(message, error.message, true);
        } finally {
          pending = false;
          if (!signal.aborted) controls();
        }
      }

      function editShortcut(shortcut) {
        editing = shortcut;
        heading.textContent = editing ? "Edit site shortcut" : "Save site shortcut";
        name.value = editing?.title ?? "";
        destination.value = editing?.url ?? address.value.trim();
        remove.hidden = !editing;
        report(dialogStatus, "");
        dialog.showModal();
        name.focus();
      }

      async function changeShortcut(action) {
        if (changing) return;
        changing = cancel.disabled = remove.disabled = save.disabled = true;
        report(dialogStatus, action === "save" ? "Saving shortcut…" : "Removing shortcut…");
        const id = editing?.id;
        try {
          const payload = id ? { action, id } : { action };
          if (action === "save") Object.assign(payload, { title: name.value, url: destination.value.trim() });
          const shortcut = await requestShortcuts(payload);
          if (signal.aborted) return;
          dialog.close();
          report(message, shortcut ? "Shortcut saved. You can pin it from Navigation." : "Shortcut removed.");
          if (shortcut) {
            saved.value = shortcut.id;
            if (current === shortcut.url) page.firstChild.title = remember(shortcut);
            else if (!current || (id && currentShortcut?.id === id)) await show(shortcut.url, shortcut);
          }
        } catch (error) {
          if (!signal.aborted) report(dialogStatus, error.message, true);
        } finally {
          changing = cancel.disabled = remove.disabled = save.disabled = false;
          if (!signal.aborted) controls();
        }
      }

      addressBar.addEventListener("submit", event => {
        event.preventDefault();
        void show(address.value);
      });
      saved.addEventListener("change", controls);
      form.addEventListener("submit", event => {
        event.preventDefault();
        void changeShortcut("save");
      });
      dialog.addEventListener("cancel", event => { if (changing) event.preventDefault(); });
      events.addEventListener("change", () => {
        if (currentShortcut && !shortcuts.some(item => item.id === currentShortcut.id)) remember();
        controls();
      }, { signal });
      controls();
      if (readError) report(message, readError, true);
      let initialized = false;
      function restore() {
        if (initialized || !view.visible || signal.aborted) return;
        initialized = true;
        const shortcut = shortcuts.find(item => item.id === view.params.shortcut);
        if (shortcut) void show(shortcut.url, shortcut);
        else if (typeof view.params.url === "string" && view.params.url) {
          address.value = view.params.url;
          void show(view.params.url);
        } else if (view.params.shortcut) {
          view.setTitle(title);
          report(message, readError || "This saved site is unavailable. Choose a site or enter a local URL.", true);
        }
      }
      const unsubscribe = view.on("visibility", restore);
      queueMicrotask(restore);
      return () => {
        lifetime.abort();
        clearTimeout(loadTimer);
        unsubscribe();
      };
    },
  };
  return {
    type,
    get shortcuts() { return shortcuts; },
    onChange(listener) { events.addEventListener("change", listener); },
  };
}
