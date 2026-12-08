import { button, field, status } from "./operator_forms.js";
import { element, setText } from "./view.js";

const endpoint = "/api/bases";

function choices(select, items, selected) {
  if (select.options.length !== items.length || items.some(([value, name], index) =>
    select.options[index].value !== String(value) || select.options[index].text !== name)) {
    select.replaceChildren(...items.map(([value, name]) => {
      const option = element("option", "", name);
      option.value = value;
      return option;
    }));
  }
  select.value = String(selected);
  select.disabled = !items.length;
}

function display(value) {
  if (value === null) return "";
  if (Array.isArray(value)) return value.map(display).join(", ");
  if (value?.$link && typeof value.label === "string") return value.label;
  return typeof value === "object" ? JSON.stringify(value) : String(value);
}

export function basesPanel(request, openNote) {
  return {
    title: "Bases", icon: "▦", minSize: { width: 390, height: 300 },
    mount(root, origin) {
      const lifetime = new AbortController();
      const { signal } = lifetime;
      const send = data => request(endpoint, data, false, signal);
      const panel = element("section", "view-body bases");
      const toolbar = element("div", "bases-controls");
      const folderPicker = field(toolbar, "Folder", "select");
      const basePicker = field(toolbar, "Base", "select");
      const viewPicker = field(toolbar, "View", "select");
      button(toolbar, "Add folder", () => window.open("/native/picker/bases-folder", "_blank"));
      const remove = button(toolbar, "Remove folder", () => changeRoot({ action: "remove-root", root: folder }));
      button(toolbar, "Refresh view", () => load(true));
      const feedback = status(panel, "Loading saved index…");
      feedback.setAttribute("aria-label", "Bases index status");
      const error = element("p", "muted");
      error.setAttribute("role", "alert");
      error.hidden = true;
      const issues = element("details", "bases-issues");
      const issueCount = element("summary");
      const issueList = element("ul");
      issues.append(issueCount, issueList);
      issues.hidden = true;
      const viewport = element("div", "bases-viewport");
      const table = element("table");
      table.setAttribute("aria-label", "Base results");
      const tiles = element("div", "bases-tiles");
      viewport.append(table, tiles);
      const pages = element("nav", "bases-controls");
      pages.setAttribute("aria-label", "Base results pages");
      const prev = button(pages, "Previous", () => move(-1));
      const count = status(pages);
      const next = button(pages, "Next", () => move(1));
      pages.hidden = true;
      panel.prepend(toolbar);
      panel.append(error, issues, viewport, pages);
      root.append(panel);

      let folder = "", base = "", view = 0, page = 0, sort = null;
      let stamp, sequence = 0, timer, mutating = false;
      let stopCovers = () => {};

      function report(message = "") {
        setText(error, message);
        error.hidden = !message;
      }

      function select({ nextFolder = folder, nextBase = base, nextView = 0 } = {}) {
        folder = nextFolder;
        base = nextBase;
        view = nextView;
        page = 0;
        sort = null;
        stamp = undefined;
        stopCovers();
        table.replaceChildren();
        tiles.replaceChildren();
        pages.hidden = true;
      }

      function move(delta) {
        page += delta;
        void load(true);
      }

      function noteButton(parent, path, text) {
        const selectedRoot = folder;
        const target = button(parent, text || path, () => {
          void openNote(selectedRoot, path, origin, signal).catch(failure => {
            if (!signal.aborted) report(failure.message);
          });
        });
        target.title = path;
      }

      function renderValue(parent, value) {
        const text = display(value);
        if (value?.$link === "note" && typeof value.target === "string") {
          noteButton(parent, value.target, text);
        } else if (value?.$link === "url" && /^https?:\/\//i.test(value.target ?? "")) {
          const anchor = element("a", "", text);
          anchor.href = value.target;
          anchor.target = "_blank";
          anchor.rel = "noopener noreferrer";
          parent.append(anchor);
        } else {
          parent.textContent = text;
        }
      }

      function groupedRows(data) {
        const summaries = new Map(data.summaries.map(item => [JSON.stringify(item.group), item.values]));
        if (!data.grouped) return [{ rows: data.rows, summary: summaries.get("null") ?? [] }];
        const groups = new Map();
        for (const row of data.rows) {
          const key = JSON.stringify(row.group);
          if (!groups.has(key)) groups.set(key, { label: display(row.group), rows: [], summary: summaries.get(key) ?? [] });
          groups.get(key).rows.push(row);
        }
        return [...groups.values()];
      }

      function summaryRow(items, width) {
        const row = element("tr", "bases-summary");
        const byColumn = new Map(items.map(item => [item.index, item]));
        for (let index = 0; index < width; index += 1) {
          const item = byColumn.get(index);
          const text = item ? `${item.label} ${display(item.value)}` : "";
          row.append(element("td", "", text));
        }
        return row;
      }

      function renderTable(data, groups) {
        const head = element("thead");
        const headers = element("tr");
        const body = element("tbody");
        const fileColumn = data.columns.findIndex(column => ["file.name", "file.path"].includes(column.property));
        data.columns.forEach(column => {
          const cell = element("th");
          cell.scope = "col";
          const direction = sort?.property === column.property ? sort.direction : "";
          if (direction) cell.setAttribute("aria-sort", direction === "ASC" ? "ascending" : "descending");
          button(cell, column.label, () => {
            sort = { property: column.property, direction: direction === "ASC" ? "DESC" : "ASC" };
            page = 0;
            void load(true);
          });
          headers.append(cell);
        });
        if (fileColumn < 0) {
          const cell = element("th", "", "Note");
          cell.scope = "col";
          headers.append(cell);
        }
        head.append(headers);
        const width = data.columns.length + Number(fileColumn < 0);
        for (const group of groups) {
          if (data.grouped) {
            const heading = element("tr", "bases-group");
            const label = element("th", "", group.label || "No value");
            label.colSpan = width;
            heading.append(label);
            body.append(heading);
            if (group.summary.length) body.append(summaryRow(group.summary, width));
          }
          for (const row of group.rows) {
            const line = element("tr");
            const cells = fileColumn < 0 ? [...row.values, row.path] : row.values;
            cells.forEach((value, index) => {
              const cell = element("td");
              if (!row.attachment && (index === fileColumn || index === data.columns.length)) {
                noteButton(cell, row.path, display(value));
              } else {
                renderValue(cell, value);
              }
              line.append(cell);
            });
            body.append(line);
          }
        }
        table.replaceChildren(head, body);
        if (!data.grouped && groups[0]?.summary.length) {
          const foot = element("tfoot");
          foot.append(summaryRow(groups[0].summary, width));
          table.append(foot);
        }
      }

      function renderTiles(data, groups) {
        const selectedRoot = folder;
        const controller = new AbortController();
        const pending = [];
        let active = 0;
        function nextCover() {
          if (controller.signal.aborted || active >= 2 || !pending.length) return;
          const img = pending.shift();
          active += 1;
          void request(endpoint, { action: "cover", root: selectedRoot, path: img.dataset.path }, false, controller.signal)
            .then(({ image }) => {
              if (!controller.signal.aborted) img.src = image;
            })
            .catch(() => img.remove())
            .finally(() => {
              active -= 1;
              nextCover();
            });
        }
        const observer = new IntersectionObserver(items => {
          for (const item of items) {
            if (!item.isIntersecting) continue;
            observer.unobserve(item.target);
            pending.push(item.target);
            nextCover();
          }
        }, { root: viewport, rootMargin: "100px" });
        stopCovers = () => {
          observer.disconnect();
          controller.abort();
        };
        tiles.className = `bases-tiles bases-${data.layout.type}`;
        tiles.style.setProperty("--base-card-size", `${data.layout.cardSize}px`);
        tiles.style.setProperty("--base-aspect", data.layout.imageAspectRatio);
        tiles.style.setProperty("--base-fit", data.layout.imageFit);
        tiles.replaceChildren();
        for (const group of groups) {
          if (data.grouped) tiles.append(element("h3", "bases-group-label", group.label || "No value"));
          if (group.summary.length) {
            tiles.append(element("p", "bases-summary", group.summary.map(item =>
              `${data.columns[item.index].label} ${item.label} ${display(item.value)}`).join(" · ")));
          }
          const list = element("ul", "bases-items");
          for (const row of group.rows) {
            const item = element("li", "bases-item");
            if (row.cover?.color) {
              const swatch = element("span", "bases-cover");
              swatch.style.backgroundColor = row.cover.color;
              item.append(swatch);
            } else if (row.cover?.path) {
              const img = element("img", "bases-cover");
              img.alt = "";
              img.dataset.path = row.cover.path;
              item.append(img);
              observer.observe(img);
            }
            const details = element("div", data.layout.indentProperties ? "bases-properties indented" : "bases-properties");
            const title = element("strong");
            const titleIndex = data.columns.findIndex((column, index) => ["file.name", "file.path"].includes(column.property)
              || (row.values[index]?.$link === "note" && row.values[index].target === row.path));
            const titleText = titleIndex < 0 ? row.path.split("/").at(-1) : display(row.values[titleIndex]);
            if (row.attachment) title.textContent = titleText;
            else noteButton(title, row.path, titleText);
            details.append(title);
            row.values.forEach((value, index) => {
              if (index === titleIndex || display(value) === "") return;
              const property = element("div", "bases-property");
              property.append(element("span", "muted", data.columns[index].label));
              const text = element("span");
              renderValue(text, value);
              property.append(text);
              details.append(property);
            });
            item.append(details);
            list.append(item);
          }
          tiles.append(list);
        }
      }

      function results(data) {
        page = data.page;
        stopCovers();
        const isTable = data.layout.type === "table";
        table.hidden = !isTable;
        tiles.hidden = isTable;
        const groups = groupedRows(data);
        if (isTable) {
          tiles.replaceChildren();
          renderTable(data, groups);
        } else {
          table.replaceChildren();
          renderTiles(data, groups);
        }
        const from = page * data.pageSize;
        setText(count, data.total ? `${from + 1}–${from + data.rows.length} of ${data.total}` : "No matching notes");
        prev.disabled = page === 0;
        next.disabled = from + data.rows.length >= data.total;
        pages.hidden = false;
      }

      async function changeRoot(command) {
        if (mutating) return;
        mutating = true;
        sequence += 1;
        remove.disabled = true;
        report();
        setText(feedback, command.action === "add-root" ? "Approving folder…" : "Removing folder from Bases…");
        try {
          const data = await send(command);
          if (signal.aborted) return;
          select({ nextFolder: data.root || "", nextBase: "" });
        } catch (failure) {
          if (!signal.aborted) report(failure.message);
        } finally {
          mutating = false;
          if (!signal.aborted) void load(true, Boolean(error.textContent));
        }
      }

      async function load(force = false, keepError = false) {
        if (mutating || signal.aborted) return;
        clearTimeout(timer);
        const ticket = ++sequence;
        const outdated = () => signal.aborted || ticket !== sequence;
        try {
          let data = await send({ action: "status", root: folder });
          if (outdated()) return;
          if (!data.roots.some(item => item.id === folder)) {
            select({ nextFolder: data.roots[0]?.id || "", nextBase: "" });
            if (folder) data = await send({ action: "status", root: folder });
          }
          if (outdated()) return;
          const index = data.roots.find(item => item.id === folder);
          choices(folderPicker, data.roots.map(item => [item.id, item.directory]), folder);
          remove.disabled = !folder;
          if (!data.bases.includes(base)) select({ nextBase: data.bases[0] || "" });
          choices(basePicker, data.bases.map(path => [path, path]), base);
          const saved = index?.checked ? ` · Last full check ${new Date(index.checked * 1000).toLocaleString()}` : "";
          const scanned = index?.examined ? ` · ${index.examined.toLocaleString()} files checked` : "";
          const unavailable = index?.unavailable ? ` · ${index.unavailable} unavailable` : "";
          const stage = data.online ? index?.stage : "Harness stopped or unavailable · showing saved index";
          setText(feedback, index ? `${stage} · ${data.indexed.toLocaleString()} indexed${scanned}${unavailable}${saved}`
            : "Add a folder to start indexing Markdown.");
          issues.hidden = !data.issueCount;
          if (data.issueCount) {
            setText(issueCount, `${data.issueCount} frontmatter issues${data.issueCount > data.issues.length ? " (first 20 shown)" : ""}`);
            issueList.replaceChildren(...data.issues.map(issue => element("li", "", `${issue.path} · ${issue.error}`)));
          }
          if (!base) {
            choices(viewPicker, [], "");
            if (!keepError) report();
            if (index?.checked)
              setText(count, "Save a .base file in this folder to open a table.");
            pages.hidden = !index?.checked;
            prev.hidden = next.hidden = true;
            return;
          }
          prev.hidden = next.hidden = false;
          const revision = `${folder}/${base}/${index.revision}`;
          if (!force && stamp === revision) return;
          const { views } = await send({ action: "views", root: folder, base });
          if (outdated()) return;
          view = Math.min(view, views.length - 1);
          choices(viewPicker, views.map((name, index) => [index, name]), view);
          const result = await send({ action: "query", root: folder, base, view, page, sort });
          if (!outdated()) {
            stamp = revision;
            if (!keepError) report();
            results(result);
          }
        } catch (failure) {
          if (!outdated()) report(failure.message);
        } finally {
          if (!outdated()) timer = setTimeout(load, 2500);
        }
      }

      folderPicker.addEventListener("change", () => {
        select({ nextFolder: folderPicker.value, nextBase: "" });
        void load();
      }, { signal });
      basePicker.addEventListener("change", () => {
        select({ nextBase: basePicker.value });
        void load();
      }, { signal });
      viewPicker.addEventListener("change", () => {
        select({ nextView: Number(viewPicker.value) });
        void load();
      }, { signal });
      window.addEventListener("bases-folder", event => {
        if (event.detail.path) void changeRoot({ action: "add-root", directory: event.detail.path });
      }, { signal });
      void load();
      return () => {
        clearTimeout(timer);
        stopCovers();
        lifetime.abort();
      };
    },
  };
}
