import { button, field, status } from "./operator_forms.js";
import { choiceList, element, setText } from "./view.js";
import { graphCanvas } from "./code_graph_canvas.js";

const endpoint = "/api/code-graph";
const busy = build => ["running", "cancelling", "finalizing"].includes(build?.status);

export function codeGraphPanel(request) {
  let pendingPath, openFile;
  return {
    title: "Code Graph", icon: "⌘", minSize: { width: 420, height: 330 },
    showFile(path) {
      pendingPath = path;
      openFile?.();
    },
    mount(root) {
      const lifetime = new AbortController();
      const { signal } = lifetime;
      const send = data => request(endpoint, data, false, signal);
      const panel = element("section", "view-body code-graph");
      const controls = element("form", "code-graph-controls");
      const revision = field(controls, "Git ref", "text", { value: "HEAD", maxLength: 200, required: true });
      const start = button(controls, "Index commit", () => {}, true);
      start.type = "submit";
      const cancel = button(controls, "Cancel index", () => perform(() => updateBuild("cancel")));
      cancel.hidden = true;
      const commitPicker = field(controls, "Indexed commit", "select");
      const buildStatus = status(panel);
      buildStatus.setAttribute("aria-label", "Code index status");
      panel.prepend(controls);
      const tools = element("div", "code-graph-controls");
      const overview = button(tools, "Modules", () => perform(() => loadView()));
      const fit = button(tools, "Fit", () => painter.fit());
      const smaller = button(tools, "−", () => painter.zoom(1 / 1.25));
      smaller.setAttribute("aria-label", "Zoom out of code graph");
      const larger = button(tools, "+", () => painter.zoom(1.25));
      larger.setAttribute("aria-label", "Zoom into code graph");
      const expand = button(tools, "Another hop", () => perform(() => loadView(focus, depth + 1)));
      expand.disabled = true;
      const filter = element("form", "code-graph-controls");
      const search = field(filter, "Find files or symbols", "search", { maxLength: 200 });
      const find = button(filter, "Find", () => {});
      find.type = "submit";
      const findings = button(filter, "Findings", () => perform(() => showList({ action: "findings" }, "Findings")));
      const candidates = button(filter, "Caller candidates", () => perform(() =>
        showList({ action: "candidates" }, "Private functions with no indexed callers")));
      const compareControls = element("div", "code-graph-controls");
      const base = field(compareControls, "Compare with", "select");
      const compare = button(compareControls, "Compare", () => perform(() =>
        showList({ action: "compare", base: base.value }, "Commit changes")));

      const body = element("div", "code-graph-body");
      const canvas = element("canvas", "code-graph-canvas");
      canvas.setAttribute("aria-label", "Dependency graph. Use Find and the details list for keyboard navigation.");
      const side = element("section", "code-graph-detail");
      side.setAttribute("aria-label", "Graph details");
      const title = element("h3", "", "Modules");
      const hint = element("p", "muted", "Find a module or function to inspect its relationships.");
      const summary = element("div", "code-graph-summary");
      const items = element("ul", "code-graph-items");
      const pages = element("nav", "code-graph-controls");
      pages.setAttribute("aria-label", "Graph detail pages");
      const previous = button(pages, "Previous", () => paginate(-30));
      const count = element("span", "muted");
      pages.append(count);
      const next = button(pages, "Next", () => paginate(30));
      pages.hidden = true;
      const source = element("section", "code-graph-source");
      source.setAttribute("aria-label", "Committed source");
      const sourceTitle = element("h3", "");
      const excerpt = element("pre");
      const hideSource = button(source, "Close source", () => {
        sourceRequest++;
        source.hidden = true;
      });
      source.append(sourceTitle, excerpt);
      source.hidden = true;
      side.append(title, hint, summary, items, pages, source);
      body.append(canvas, side);
      const feedback = status(panel);
      feedback.setAttribute("aria-label", "Code graph feedback");
      panel.append(tools, filter, compareControls, body);
      root.append(panel);

      let commit, focus, depth = 1, poll, viewRequest = 0, detailRequest = 0, sourceRequest = 0;
      let currentPage, statusRequest = 0, submitted = false;
      const painter = graphCanvas(canvas, target => perform(() => select(target)), signal);
      const sendQuery = data => send({ ...data, commit });

      function perform(action) {
        return Promise.resolve().then(action).catch(error => {
          if (!signal.aborted) setText(feedback, error.message);
        });
      }

      function controlsAvailable(enabled) {
        for (const control of [overview, fit, smaller, larger, search, find, findings, candidates])
          control.disabled = !enabled;
        compare.disabled = !enabled || !base.value;
      }

      function clearDetails() {
        detailRequest++;
        sourceRequest++;
        currentPage = undefined;
        items.replaceChildren();
        summary.replaceChildren();
        pages.hidden = source.hidden = true;
        setText(title, "Modules");
        setText(hint, "Find a module or function to inspect its relationships.");
      }

      async function loadView(node = null, hops = 1) {
        const sequence = ++viewRequest;
        setText(feedback, "");
        const graph = await sendQuery({ action: "view", focus: node, depth: hops });
        if (sequence !== viewRequest || signal.aborted) return false;
        focus = node;
        depth = hops;
        expand.disabled = !focus || depth >= 3 || Boolean(graph.truncated);
        painter.setGraph(graph);
        if (graph.truncated) setText(feedback, "This view reached the 90-node limit. Pick a narrower starting point.");
        if (!graph.nodes.length) setText(feedback, "No supported Python files in this commit.");
        return true;
      }

      async function selectCommit(value) {
        commit = value;
        focus = undefined;
        expand.disabled = true;
        viewRequest++;
        clearDetails();
        painter.setGraph(null);
        controlsAvailable(Boolean(value));
        if (value) {
          await loadView();
          await showPendingFile();
        }
      }

      async function showPendingFile() {
        if (!pendingPath || !commit) return;
        const path = pendingPath;
        pendingPath = undefined;
        const selected = await loadView(path);
        if (selected) await select({ node: path });
      }

      async function focusNode(node) {
        if (await loadView(node)) await select({ node });
      }

      async function select(target) {
        painter.select(target);
        const detail = await showList({ action: "detail", ...target });
        if (target.edge !== undefined && detail?.total === 1)
          await showSource(detail.items[0]);
      }

      async function showSource(location) {
        const version = ++sourceRequest;
        const result = await sendQuery({ action: "source", path: location.path, line: location.line });
        if (signal.aborted || version !== sourceRequest) return;
        setText(sourceTitle, `${result.path}:${result.line} · ${result.commit.slice(0, 12)}`);
        sourceTitle.title = result.commit;
        excerpt.replaceChildren(...result.lines.map((line, index) => {
          const number = result.first + index;
          return element(number === result.line ? "mark" : "span", "",
            `${String(number).padStart(5)}  ${line}\n`);
        }));
        source.hidden = false;
        excerpt.querySelector("mark")?.scrollIntoView({ block: "nearest" });
      }

      function renderList(result, label) {
        setText(title, result.title ?? label);
        setText(hint, result.noKnownCallers ? "No indexed callers. Dynamic calls and external consumers may be absent." :
          result.kind === "call" ? "Select a call site to read its committed source." :
          result.kind === "import" ? "Select an import site to read its committed source." :
          currentPage.data.action === "candidates" ? "Review candidates only. Dynamic and external calls may be absent." : "");
        summary.replaceChildren();
        if (result.source) {
          button(summary, "View committed source", () => perform(() => showSource(result.source)));
          if (focus !== result.source.id)
            button(summary, "Focus graph", () => perform(() => focusNode(result.source.id)));
        }
        items.replaceChildren(...result.items.map(item => {
          const row = element("li");
          const label = item.label ?? `${item.path}:${item.line}`;
          const description = [item.direction, item.kind, item.confidence,
            item.kind === "call" && item.path && !item.confidence ? "unresolved" : ""].filter(Boolean).join(" · ");
          if (item.node !== undefined) button(row, label, () => perform(() => focusNode(item.node)));
          else if (item.path && item.sourceAvailable !== false)
            button(row, label, () => perform(() => showSource(item)));
          else row.append(element("span", "", label));
          if (item.edge !== undefined)
            button(row, "Sites", () => perform(() => select({ edge: item.edge }))).title = "Show source locations";
          if (description) row.append(element("span", "muted", description));
          return row;
        }));
        if (!result.items.length) items.append(element("li", "muted", "No results."));
        pages.hidden = result.total <= 30;
        previous.disabled = result.offset === 0;
        next.disabled = result.offset + result.items.length >= result.total;
        setText(count, `${result.offset + 1}–${result.offset + result.items.length} of ${result.total}`);
      }

      async function showList(data, label, offset = 0) {
        const version = ++detailRequest;
        if (offset === 0) {
          sourceRequest++;
          source.hidden = true;
        }
        const result = await sendQuery({ ...data, offset });
        if (signal.aborted || version !== detailRequest) return;
        currentPage = { data, label, offset };
        renderList(result, label);
        return result;
      }

      function paginate(delta) {
        const { data, label, offset } = currentPage;
        void perform(() => showList(data, label, offset + delta));
      }

      function renderBuild(build) {
        start.disabled = revision.disabled = busy(build) || submitted;
        cancel.hidden = !busy(build);
        cancel.disabled = build.status !== "running";
        const countLabel = build.total == null ? "" : ` · ${build.checked ?? 0}/${build.total} blobs`;
        const completed = `Indexed ${build.files} Python files and ${build.symbols} symbols · ${build.parsed} blobs parsed.`;
        setText(buildStatus, busy(build) ? build.stage + countLabel : ({
          failed: build.error + countLabel,
          cancelled: "Index cancelled." + countLabel,
          interrupted: `Index interrupted for ${build.revision} during ${build.stage}.${countLabel}`,
          completed,
        }[build.status] ?? "Python · src/voice_harness and tests"));
      }

      async function refresh() {
        const sequence = ++statusRequest;
        clearTimeout(poll);
        try {
          const { build, snapshots } = await send();
          if (signal.aborted || sequence !== statusRequest) return;
          const options = snapshots.map(item => [item.commit,
            `${item.commit.slice(0, 12)} · ${item.files} files`]);
          const selected = build.status === "completed" && submitted ? build.commit
            : commit ?? snapshots[0]?.commit ?? "";
          if (!busy(build)) submitted = false;
          renderBuild(build);
          choiceList(commitPicker, options.length ? options : [["", "No indexed commits"]], selected);
          commitPicker.disabled = !options.length;
          choiceList(base, [["", "Choose a base commit"],
            ...options.filter(([sha]) => sha !== selected)], base.value);
          controlsAvailable(Boolean(selected));
          if (selected !== commit) await selectCommit(selected);
        } finally {
          if (!signal.aborted && sequence === statusRequest)
            poll = setTimeout(() => perform(refresh), 1200);
        }
      }

      async function updateBuild(action) {
        statusRequest++;
        try {
          renderBuild(await send({ action, revision: revision.value.trim() }));
        } catch (error) {
          if (action === "start") submitted = false;
          throw error;
        } finally {
          await refresh();
        }
      }

      controls.addEventListener("submit", event => {
        event.preventDefault();
        if (start.disabled) return;
        submitted = start.disabled = true;
        void perform(() => updateBuild("start"));
      });
      commitPicker.addEventListener("change", () => {
        const value = commitPicker.value;
        if (base.value === value) base.value = "";
        void perform(() => selectCommit(value));
      });
      base.addEventListener("change", () => { compare.disabled = !base.value || !commit; });
      filter.addEventListener("submit", event => {
        event.preventDefault();
        if (commit) void perform(() => showList({ action: "search", text: search.value }, "Search results"));
      });
      hideSource.setAttribute("aria-label", "Close committed source");
      openFile = () => perform(showPendingFile);
      controlsAvailable(false);
      void perform(refresh);
      return () => {
        openFile = undefined;
        lifetime.abort();
        clearTimeout(poll);
      };
    },
  };
}
