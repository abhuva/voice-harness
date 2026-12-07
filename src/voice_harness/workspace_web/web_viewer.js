import { actionPopover, button, field, status } from "./operator_forms.js";
import { element } from "./view.js";

const endpoint = "/api/web-viewer";
const title = "Web Viewer";
const icon = "◎";

function report(message, text, kind) {
  message.textContent = text;
  if (kind) message.dataset.kind = kind;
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
    mount(root, view, { accessory }) {
      const lifetime = new AbortController();
      const { signal } = lifetime;
      const panel = element("section", "web-viewer");
      const addressBar = element("form", "web-viewer-toolbar");
      addressBar.id = "web-viewer-address-" + view.id;
      const address = Object.assign(element("input"), {
        inputMode: "url", spellcheck: false, maxLength: 2048, placeholder: "http://127.0.0.1:4998/",
      });
      address.setAttribute("aria-label", "Local URL");
      addressBar.append(address);
      const go = button(addressBar, "Go", undefined, true);
      go.type = "submit";
      const reload = button(addressBar, "Reload", () => {
        const shortcut = shortcuts.find(item => item.id === currentShortcut?.id);
        void show(shortcut?.url ?? current, shortcut);
      });
      reload.title = "Reload the starting URL";
      const bookmarks = button(addressBar, "Bookmarks ▾");
      bookmarks.classList.add("web-viewer-bookmarks");
      bookmarks.setAttribute("aria-label", "Bookmarks");
      const bookmarkMenu = actionPopover(panel, "web-viewer-bookmarks-popover");
      bookmarkMenu.bind(bookmarks, "Bookmarks", menu => {
        if (!shortcuts.length) menu.append(element("p", "muted", readError || "No bookmarks yet."));
        for (const shortcut of shortcuts) {
          const item = button(menu, shortcut.title, () => {
            bookmarkMenu.close();
            void show(shortcut.url, shortcut);
          });
          item.title = shortcut.url;
        }
      });

      const bookmark = button(addressBar, "", () => editShortcut(bookmarkForAddress()));
      bookmark.classList.add("web-viewer-bookmark");
      bookmark.setAttribute("aria-haspopup", "dialog");
      const retry = button(addressBar, "Retry", async () => {
        retry.disabled = true;
        try {
          await requestShortcuts();
          if (!signal.aborted) report(message, "");
        } catch (error) {
          if (!signal.aborted) report(message, error.message, "error");
        } finally {
          retry.disabled = false;
        }
      });
      retry.title = "Reload bookmarks";
      retry.setAttribute("aria-label", retry.title);

      const toggle = button(accessory, "", () => view.setParams({ addressBarHidden: !addressBar.hidden }));
      toggle.classList.add("web-viewer-toolbar-toggle");
      toggle.setAttribute("aria-controls", addressBar.id);

      const dialog = element("dialog", "web-viewer-dialog");
      const heading = element("h2", "", "Save bookmark");
      heading.id = "web-shortcut-" + view.id;
      dialog.setAttribute("aria-labelledby", heading.id);
      const form = element("form", "dialog-stack");
      const name = field(form, "Bookmark name", "text", { required: true, maxLength: 80 });
      const destination = field(form, "Local URL", "text", { required: true, inputMode: "url", maxLength: 2048 });
      const actions = element("div", "dialog-actions");
      const remove = button(actions, "Remove bookmark", () => void changeShortcut("remove"));
      const cancel = button(actions, "Cancel", () => dialog.close());
      const save = button(actions, "Save bookmark", undefined, true);
      save.type = "submit";
      const dialogStatus = status(form);
      form.append(actions);
      dialog.append(heading, form);
      panel.append(addressBar);
      const message = status(panel);
      message.classList.add("web-viewer-feedback");
      const page = element("div", "web-viewer-page");
      panel.append(page, dialog);
      root.append(panel);

      let current = "", currentShortcut, editing, loadTimer, pending = false, changing = false;

      function bookmarkForAddress() {
        const url = address.value.trim();
        return shortcuts.find(item => item.url === url && item.id === currentShortcut?.id)
          ?? shortcuts.find(item => item.url === url);
      }

      function controls() {
        const saved = Boolean(bookmarkForAddress());
        bookmark.title = saved ? "Edit bookmark" : "Bookmark";
        bookmark.setAttribute("aria-label", bookmark.title);
        bookmark.toggleAttribute("data-bookmarked", saved);
        bookmark.disabled = pending;
        bookmarks.disabled = pending;
        go.disabled = pending;
        reload.disabled = pending || !current;
        retry.hidden = !readError;
      }

      function syncAddressBar() {
        const hidden = view.params.addressBarHidden === true;
        const expanded = String(!hidden);
        if (toggle.getAttribute("aria-expanded") === expanded) return;
        addressBar.hidden = hidden;
        if (hidden) bookmarkMenu.close();
        toggle.textContent = hidden ? "+" : "−";
        toggle.title = hidden ? "Show address bar" : "Hide address bar";
        toggle.setAttribute("aria-label", toggle.title);
        toggle.setAttribute("aria-expanded", expanded);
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
          const activeShortcut = shortcuts.find(item => item.id === shortcut?.id && item.url === current);
          const frame = element("iframe");
          frame.title = remember(activeShortcut);
          frame.setAttribute("sandbox", "allow-scripts allow-same-origin allow-forms");
          frame.referrerPolicy = "no-referrer";
          clearTimeout(loadTimer);
          loadTimer = setTimeout(() => {
            if (message.textContent === "Opening local site…")
              report(message, "This site is taking longer to load. You can reload it.");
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
          if (!signal.aborted) report(message, error.message, "error");
        } finally {
          pending = false;
          if (!signal.aborted) controls();
        }
      }

      function editShortcut(shortcut) {
        editing = shortcut;
        heading.textContent = editing ? "Edit bookmark" : "Save bookmark";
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
        report(dialogStatus, action === "save" ? "Saving bookmark…" : "Removing bookmark…");
        const id = editing?.id;
        try {
          const payload = id ? { action, id } : { action };
          if (action === "save") Object.assign(payload, { title: name.value, url: destination.value.trim() });
          const shortcut = await requestShortcuts(payload);
          if (signal.aborted) return;
          dialog.close();
          report(message, shortcut ? "Bookmark saved." : "Bookmark removed.", "success");
          if (shortcut) {
            if (current === shortcut.url) page.firstChild.title = remember(shortcut);
            else if (!current || (id && (currentShortcut?.id === id || editing.url === current)))
              await show(shortcut.url, shortcut);
          }
        } catch (error) {
          if (!signal.aborted) report(dialogStatus, error.message, "error");
        } finally {
          changing = cancel.disabled = remove.disabled = save.disabled = false;
          if (!signal.aborted) controls();
        }
      }

      addressBar.addEventListener("submit", event => {
        event.preventDefault();
        void show(address.value);
      });
      address.addEventListener("input", controls);
      form.addEventListener("submit", event => {
        event.preventDefault();
        void changeShortcut("save");
      });
      dialog.addEventListener("cancel", event => { if (changing) event.preventDefault(); });
      events.addEventListener("change", () => {
        bookmarkMenu.close();
        if (currentShortcut && !shortcuts.some(item => item.id === currentShortcut.id)) remember();
        controls();
      }, { signal });
      controls();
      syncAddressBar();
      if (readError) report(message, readError, "error");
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
          report(message, readError || "This bookmark is unavailable. Enter a local URL in the address bar.", "error");
        }
      }
      const unsubscribe = view.on("visibility", visible => {
        if (visible) restore();
        else bookmarkMenu.close();
      });
      const unsubscribeAddressBar = view.on("change", syncAddressBar);
      queueMicrotask(restore);
      return () => {
        lifetime.abort();
        clearTimeout(loadTimer);
        unsubscribe();
        unsubscribeAddressBar();
        toggle.remove();
      };
    },
  };
  return {
    type,
    get shortcuts() { return shortcuts; },
    onChange(listener) { events.addEventListener("change", listener); },
  };
}
