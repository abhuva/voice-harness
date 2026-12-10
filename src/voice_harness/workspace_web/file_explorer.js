import { button, field, status } from "./operator_forms.js";
import { element, localTime, reconcile, setHidden, setText } from "./view.js";

const endpoint = "/api/explorer";
const native = "/native/explorer/";

function icon(kind, text) {
  const node = element("span", `explorer-icon explorer-icon-${kind}`, text);
  node.setAttribute("aria-hidden", "true");
  return node;
}

function iconButton(root, name, glyph, action) {
  const control = button(root, "", action);
  control.setAttribute("aria-label", name);
  control.title = name;
  control.append(glyph);
  return control;
}

function pager(label, change) {
  const node = element("nav", "explorer-pages");
  node.setAttribute("aria-label", label);
  let page;
  const previous = iconButton(node, "Previous page", icon("page", "‹"), () => change(page.index - 1));
  const range = element("span");
  node.append(range);
  const next = iconButton(node, "Next page", icon("page", "›"), () => change(page.index + 1));
  return {
    node,
    render(value) {
      page = value;
      setHidden(node, !page || page.pages <= 1);
      if (node.hidden) return;
      previous.disabled = page.index === 0;
      next.disabled = page.index === page.pages - 1;
      setText(range, `${page.first.toLocaleString()}–${page.last.toLocaleString()} of ${page.count.toLocaleString()}`);
    },
  };
}

export function fileExplorer(request, openEditor, openGraph) {
  return {
    title: "File Explorer", icon: "▱", minSize: { width: 240, height: 260 },
    mount(root, view) {
      const lifetime = new AbortController();
      const { signal } = lifetime;
      const panel = element("section", "view-body file-explorer");
      const toolbar = element("div", "explorer-toolbar");
      iconButton(toolbar, "Choose folder", icon("folder"), () => window.open(native + "choose", "_blank"));
      const refresh = iconButton(toolbar, "Refresh", icon("refresh", "↻"), () => change("refresh"));
      refresh.disabled = true;
      const feedback = status(toolbar);
      const panes = element("div", "explorer-panes");
      const folders = element("section", "explorer-pane");
      folders.setAttribute("aria-label", "Folders");
      const tree = element("ul", "explorer-tree");
      folders.append(tree);
      const divider = element("div", "explorer-divider");
      divider.tabIndex = 0;
      divider.setAttribute("role", "separator");
      divider.setAttribute("aria-label", "Resize folders and files");
      divider.setAttribute("aria-valuemin", "20");
      divider.setAttribute("aria-valuemax", "80");
      divider.setAttribute("aria-valuenow", "50");
      const files = element("section", "explorer-pane");
      files.setAttribute("aria-label", "Files");
      const fileHeader = element("div", "explorer-file-header");
      const location = element("h3", "explorer-location", "Files");
      fileHeader.append(location);
      const create = iconButton(fileHeader, "Create file", icon("create", "+"), () => promptForFile());
      create.disabled = true;
      const createBase = button(fileHeader, "New base", () => promptForFile("Untitled.base"));
      createBase.disabled = true;
      const graph = button(fileHeader, "Show in code graph", async () => {
        if (!selectedFile || graph.disabled) return;
        const opening = "Opening Code Graph…";
        graph.disabled = true;
        setText(feedback, opening);
        try {
          await openGraph(entry(selectedFile.title), signal);
          if (!signal.aborted && feedback.textContent === opening) setText(feedback, "");
        } catch (error) {
          report(error);
        } finally {
          if (!signal.aborted) graph.disabled = false;
        }
      });
      graph.hidden = true;
      files.append(fileHeader);
      const created = status(files);
      const empty = status(files);
      const list = element("ul", "explorer-files");
      const filePager = pager("File pages", page => change("filePage", { page }));
      filePager.render(null);
      files.append(list, filePager.node);
      panes.append(folders, divider, files);
      panel.append(toolbar, panes);
      root.append(panel);

      const dialog = element("dialog", "explorer-create-dialog");
      dialog.setAttribute("aria-label", "Create file");
      const form = element("form", "dialog-stack");
      const heading = element("header", "dialog-header");
      heading.append(element("h2", "", "Create file"));
      const destination = element("p", "muted");
      form.append(heading, destination);
      const filename = field(form, "Filename", "text", { required: true, autocomplete: "off", autofocus: true });
      const createStatus = status(form);
      createStatus.classList.add("feedback");
      const controls = element("footer", "dialog-actions");
      const cancel = button(controls, "Cancel", () => dialog.close());
      const submit = button(controls, "Create file", undefined, true);
      submit.type = "submit";
      form.append(controls);
      dialog.append(form);
      document.body.append(dialog);

      let context, selectedFile, createTarget, split = 50;
      let actions = Promise.resolve();
      const fileRows = new Map(), treeRows = new Map();
      const send = body => request(endpoint, { ...body, view: view.id }, false, signal);

      function promptForFile(name = "") {
        createTarget = context;
        filename.value = name;
        delete createStatus.dataset.kind;
        setText(createStatus, "");
        setText(created, "");
        setText(destination, createTarget.location);
        dialog.showModal();
      }

      dialog.addEventListener("cancel", event => {
        if (submit.disabled) event.preventDefault();
      });
      form.addEventListener("submit", async event => {
        event.preventDefault();
        if (submit.disabled) return;
        const { root, path } = createTarget;
        filename.disabled = cancel.disabled = submit.disabled = true;
        delete createStatus.dataset.kind;
        setText(createStatus, "Creating file…");
        try {
          const result = await dispatch({ action: "createFile", root, path, name: filename.value });
          if (signal.aborted) return;
          if (context.root === root && context.location === createTarget.location)
            setText(created, `Created ${result.created}.`);
          dialog.close();
        } catch (error) {
          if (signal.aborted) return;
          createStatus.dataset.kind = "error";
          setText(createStatus, error.message);
        } finally {
          filename.disabled = cancel.disabled = submit.disabled = false;
          if (dialog.open) filename.focus();
        }
      });

      function resize(value) {
        split = Math.max(20, Math.min(80, Math.round(value)));
        panes.style.setProperty("--folder-share", `${split}%`);
        divider.setAttribute("aria-valuenow", split);
      }

      divider.addEventListener("pointerdown", event => {
        if (event.button !== 0) return;
        divider.setPointerCapture(event.pointerId);
      });
      divider.addEventListener("pointermove", event => {
        if (!divider.hasPointerCapture(event.pointerId)) return;
        const bounds = panes.getBoundingClientRect();
        resize(100 * (event.clientY - bounds.top) / bounds.height);
      });
      divider.addEventListener("keydown", event => {
        if (event.key !== "ArrowUp" && event.key !== "ArrowDown") return;
        event.preventDefault();
        resize(split + (event.key === "ArrowUp" ? -5 : 5));
      });

      function folder({ name, path }) {
        const node = element("li");
        const row = element("div", "explorer-folder");
        const children = element("ul");
        const pages = pager(`Folder pages in ${name}`, page => change("folderPage", { path, page }));
        const expand = iconButton(row, `Toggle folders in ${name}`, icon("folder"),
          () => change("toggle", { path }));
        expand.classList.add("explorer-expand");
        const label = button(row, name, () => change("select", { path }));
        label.classList.add("explorer-name");
        label.title = name;
        const count = element("span", "explorer-count");
        count.hidden = true;
        count.setAttribute("aria-hidden", "true");
        row.append(count);
        node.append(row, children, pages.node);
        const branchStatus = status(node);
        branchStatus.classList.add("explorer-branch-status");
        return Object.assign(node, { childrenList: children, rows: new Map(), expand, label, count, pages, branchStatus });
      }

      function renderFolder(node, result) {
        const { fileCount, checked } = result;
        const details = [];
        if (fileCount !== null)
          details.push(`${fileCount.toLocaleString()} ${result.countCached ? "saved " : ""}${fileCount === 1 ? "file" : "files"}`);
        if (result.failed) details.push("Folder check failed");
        else if (result.checking) details.push("Checking folder");
        if (result.childrenState === "unknown") details.push("Subfolders unchecked");
        else if (result.childrenState === "leaf") details.push("No subfolders");
        if (checked !== null)
          details.push(`${result.cached ? "Saved check" : "Checked"} ${localTime(checked, true)}`);
        const description = details.join(" · ");
        node.label.title = `${result.name} · ${description}`;
        node.label.setAttribute("aria-description", description);
        node.label.setAttribute("aria-current", String(result.selected));
        setText(node.count, fileCount?.toLocaleString());
        node.count.dataset.cached = String(result.countCached);
        setHidden(node.count, !fileCount);
        node.expand.dataset.children = result.childrenState;
        node.expand.dataset.cached = String(result.cached);
        node.expand.title = description;
        node.expand.setAttribute("aria-description", description);
        node.expand.setAttribute("aria-expanded", String(result.expanded));
        node.expand.disabled = !result.expandable;
        reconcile(node.childrenList, result.children, node.rows, child => child.name, folder, renderFolder);
        node.pages.render(result.page);
        setText(node.branchStatus, result.status);
      }

      function renderFiles(result) {
        reconcile(list, result.files, fileRows, name => name, name => {
          const item = element("li");
          const file = element("button", "explorer-file");
          file.type = "button";
          file.title = name;
          file.setAttribute("aria-label", name);
          const dot = name.lastIndexOf(".");
          const hasExtension = dot > 0 && dot < name.length - 1;
          const base = element("span", "explorer-name", hasExtension ? name.slice(0, dot) : name);
          const extension = element("span", "explorer-extension", hasExtension ? name.slice(dot + 1).toUpperCase() : "");
          file.append(icon("file"), base, extension);
          const highlight = () => {
            if (selectedFile === file) return;
            selectedFile?.removeAttribute("aria-current");
            selectedFile = file;
            file.setAttribute("aria-current", "true");
            graph.hidden = !name.endsWith(".py");
          };
          file.addEventListener("focus", highlight);
          file.addEventListener("click", () => {
            highlight();
            if (!context.editable.includes(name)) return;
            setText(feedback, "Opening file…");
            void openEditor(entry(name), view, signal).then(() => setText(feedback, ""), report);
          });
          file.addEventListener("dblclick", () => {
            if (!context.editable.includes(name)) openFile(name);
          });
          file.addEventListener("keydown", event => {
            if (event.key !== "Enter" || context.editable.includes(name)) return;
            event.preventDefault();
            openFile(name);
          });
          item.append(file);
          return item;
        }, () => {});
        if (selectedFile && !list.contains(selectedFile)) {
          selectedFile = undefined;
          graph.hidden = true;
        }
        filePager.render(result.page);
        setText(empty, result.status);
      }

      function entry(name) {
        return { root: context.root, path: [...context.path, name] };
      }

      function openFile(name) {
        window.open(native + "open?entry=" + encodeURIComponent(JSON.stringify(entry(name))), "_blank");
      }

      function render(result) {
        if (signal.aborted || !result.tree || result.revision <= (context?.revision ?? -1)) return;
        if (!context || result.root !== context.root || result.location !== context.location) {
          selectedFile?.removeAttribute("aria-current");
          selectedFile = undefined;
          graph.hidden = true;
          setText(created, "");
        }
        context = result;
        setText(location, result.name);
        location.title = result.location;
        reconcile(tree, [result.tree], treeRows, () => result.root, folder, renderFolder);
        renderFiles(result);
        refresh.disabled = result.checking;
        create.disabled = createBase.disabled = false;
        setText(feedback, result.notice);
      }

      function report(error) {
        if (!signal.aborted) setText(feedback, error.message);
      }

      function dispatch(body) {
        const operation = actions.then(() => send(body));
        actions = operation.catch(() => {});
        return operation;
      }

      function change(action, data = {}) {
        if (context) void dispatch({ ...data, action, root: context.root }).then(render, report);
      }

      async function watch() {
        let watchError;
        while (!signal.aborted) {
          try {
            render(await send(context ? { action: "wait", revision: context.revision } : { action: "open" }));
            if (!signal.aborted && watchError !== undefined && feedback.textContent === watchError)
              setText(feedback, context?.notice);
            watchError = undefined;
          } catch (error) {
            if (signal.aborted) return;
            watchError = error.message;
            report(error);
            await new Promise(resolve => setTimeout(resolve, 500));
          }
        }
      }

      window.addEventListener("explorer-action", ({ detail }) => {
        if (detail.error) setText(feedback, detail.error);
        else if (detail.rootChanged) void send({ action: "open" }).then(render, report);
      }, { signal });
      void watch().catch(report);
      return () => {
        lifetime.abort();
        dialog.remove();
      };
    },
  };
}
