import { button, status } from "./operator_forms.js";
import { element, reconcile, setHidden, setText } from "./view.js";

const endpoint = "/api/explorer";
const native = "/native/explorer/";

export function fileExplorer(request) {
  return {
    title: "File Explorer", icon: "▱", minSize: { width: 240, height: 260 },
    mount(root) {
      const lifetime = new AbortController();
      const { signal } = lifetime;
      const panel = element("section", "view-body file-explorer");
      const toolbar = element("div", "explorer-toolbar");
      button(toolbar, "Choose folder", () => window.open(native + "choose", "_blank"));
      const refresh = button(toolbar, "Refresh", () => select(selected));
      refresh.disabled = true;
      const feedback = status(toolbar);
      const panes = element("div", "explorer-panes");
      const folders = element("section", "explorer-pane");
      const tree = element("ul", "explorer-tree");
      folders.append(element("h3", "", "Folders"), tree);
      const divider = element("div", "explorer-divider");
      divider.tabIndex = 0;
      divider.setAttribute("role", "separator");
      divider.setAttribute("aria-label", "Resize folders and files");
      divider.setAttribute("aria-valuemin", "20");
      divider.setAttribute("aria-valuemax", "80");
      divider.setAttribute("aria-valuenow", "50");
      const files = element("section", "explorer-pane");
      const location = element("p", "explorer-location");
      const empty = status(files);
      const list = element("ul", "explorer-files");
      files.prepend(element("h3", "", "Files"), location);
      files.append(list);
      panes.append(folders, divider, files);
      panel.append(toolbar, panes);
      root.append(panel);

      let context, selected, selection = 0, rootRequest = 0, split = 50;
      const fileRows = new Map(), pending = new Map();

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

      function listing(path) {
        const body = { root: context.root, path };
        const key = JSON.stringify(body);
        if (!pending.has(key))
          pending.set(key, request(endpoint, body).finally(() => pending.delete(key)));
        return pending.get(key);
      }

      function folder(name, path) {
        const node = element("li");
        const row = element("div", "explorer-folder");
        const children = element("ul");
        children.hidden = true;
        const expand = button(row, "▸", async () => {
          children.hidden = !children.hidden;
          expand.setAttribute("aria-expanded", String(!children.hidden));
          if (children.hidden || node.loading) return;
          node.loading = true;
          setText(feedback, "Loading folders…");
          try {
            const result = await listing(path);
            if (!signal.aborted && node.isConnected) {
              renderFolders(node, result.folders);
              setText(feedback, "");
            }
          } catch (error) {
            if (!signal.aborted && node.isConnected) setText(feedback, error.message);
          } finally {
            node.loading = false;
          }
        });
        expand.classList.add("explorer-expand");
        expand.setAttribute("aria-label", `Toggle folders in ${name}`);
        expand.setAttribute("aria-expanded", "false");
        const label = button(row, name, () => select(node));
        label.classList.add("explorer-name");
        label.title = name;
        node.append(row, children);
        return Object.assign(node, { childrenList: children, rows: new Map(), expand, label, path });
      }

      function renderFolders(node, names) {
        reconcile(node.childrenList, names, node.rows, name => name, name => folder(name, [...node.path, name]),
          () => {});
        setHidden(node.expand, !names.length);
      }

      function renderFiles(result, node) {
        reconcile(list, result.files, fileRows, name => name, name => {
          const item = element("li");
          const file = element("button", "quiet explorer-name", name);
          file.type = "button";
          file.title = name;
          file.addEventListener("dblclick", () => openFile(name));
          file.addEventListener("keydown", event => { if (event.key === "Enter") openFile(name); });
          item.append(file);
          return item;
        }, () => {});
        setText(empty, result.files.length ? "" : "No files in this folder.");
        if (!node.childrenList.hidden) renderFolders(node, result.folders);
      }

      function openFile(name) {
        if (list.hidden || !selected) return;
        const entry = JSON.stringify({ root: context.root, path: [...selected.path, name] });
        window.open(native + "open?entry=" + encodeURIComponent(entry), "_blank");
      }

      async function select(node, initial) {
        const ticket = ++selection;
        selected?.label.removeAttribute("aria-current");
        selected = node;
        node.label.setAttribute("aria-current", "true");
        const separator = context.location.includes("\\") ? "\\" : "/";
        const base = context.location.endsWith(separator) ? context.location : context.location + separator;
        setText(location, node.path.length ? base + node.path.join(separator) : context.location);
        location.title = location.textContent;
        refresh.disabled = true;
        list.hidden = true;
        setText(empty, "Loading files…");
        try {
          const result = initial ?? await listing(node.path);
          if (signal.aborted || ticket !== selection) return;
          renderFiles(result, node);
          list.hidden = false;
        } catch (error) {
          if (!signal.aborted && ticket === selection) setText(empty, error.message);
        } finally {
          if (!signal.aborted && ticket === selection) refresh.disabled = false;
        }
      }

      async function loadRoot() {
        const ticket = ++rootRequest;
        setText(feedback, "Loading folder…");
        try {
          const result = await request(endpoint);
          if (signal.aborted || ticket !== rootRequest) return;
          context = result;
          const name = result.location.split(/[/\\]/).filter(Boolean).at(-1) ?? result.location;
          const node = folder(name, []);
          node.childrenList.hidden = false;
          node.expand.setAttribute("aria-expanded", "true");
          tree.replaceChildren(node);
          await select(node, result);
          if (!signal.aborted && ticket === rootRequest) setText(feedback, "");
        } catch (error) {
          if (!signal.aborted && ticket === rootRequest) setText(feedback, error.message);
        }
      }

      window.addEventListener("explorer-action", ({ detail }) => {
        if (detail.error) setText(feedback, detail.error);
        else if (detail.rootChanged) void loadRoot();
      }, { signal });
      void loadRoot();
      return () => lifetime.abort();
    },
  };
}
