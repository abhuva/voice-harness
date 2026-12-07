import { button, field, status } from "./operator_forms.js";
import { renderMarkdown } from "./session_markdown.js";
import { choiceList, element, localTime, reconcile, setText } from "./view.js";
import { openFloatingPanel } from "./workspace_desktop.js";

const states = {
  draft: "Draft", untriaged: "Awaiting planning", ready: "Ready", blocked: "Blocked", paused: "Paused",
  running: "Running", cancelling: "Stopping", needs_you: "Needs you", needs_review: "Review result", done: "Done",
};
const kinds = Object.entries({ idea: "Idea", task: "Task", report: "Report", fix: "Fix", feature: "Feature" });
const priorities = [["3", "High"], ["2", "Normal"], ["1", "Low"]];
const filters = [["", "All tasks"], ["ready", "Ready"], ["running", "Running"], ["attention", "Needs you"],
  ["blocked", "Blocked"], ["draft", "Drafts"], ["done", "Done"]];
const active = task => ["running", "cancelling"].includes(task.state);

function select(root, label, options, value) {
  const input = field(root, label, "select");
  choiceList(input, options, value);
  return input;
}

function formDialog(panel, title) {
  const dialog = element("dialog", "operator-dialog task-dialog");
  dialog.setAttribute("aria-label", title);
  const form = element("form", "task-form");
  form.append(element("h3", "", title));
  dialog.append(form);
  panel.append(dialog);
  return { dialog, form };
}

function markdown(root, text) {
  const prose = element("div", "message-markdown task-prose");
  renderMarkdown(prose, text, { tables: true });
  root.append(prose);
}

function section(root, title) {
  const contents = element("section", "task-section");
  contents.append(element("h4", "", title));
  root.append(contents);
  return contents;
}

export function tasksPanel(request, editors, openInbox, openSettings) {
  return {
    title: "Tasks", icon: "☷", singleton: true, minSize: { width: 375, height: 300 },
    mount(root, view) {
      const lifetime = new AbortController();
      const { signal } = lifetime;
      const send = body => request("/api/tasks", body, false, signal);
      const panel = element("section", "view-body task-panel");
      const toolbar = element("div", "task-toolbar");
      const feedback = status(panel, "Loading tasks…");
      const body = element("div", "task-columns");
      const listing = element("div", "task-listing");
      const controls = element("div", "task-filters");
      const search = field(controls, "Search", "search", { placeholder: "Task title or project" });
      const filter = select(controls, "Show", filters, "");
      const project = select(controls, "Project", [["", "All projects"]], "");
      const sort = select(controls, "Sort", [["priority", "Priority"], ["updated", "Last update"],
        ["status", "Status"], ["title", "Title"]], "priority");
      const table = element("table", "task-table");
      const headings = table.createTHead().insertRow();
      for (const name of ["Task", "Status", "Priority"]) {
        const heading = element("th", "", name);
        heading.scope = "col";
        headings.append(heading);
      }
      const rows = table.createTBody();
      const empty = status(listing);
      const details = element("div", "task-details");
      details.append(element("p", "muted", "Select a task to see its brief and progress."));
      listing.prepend(controls, table);
      body.append(listing, details);
      panel.prepend(toolbar);
      panel.append(body);
      root.append(panel);
      let items = new Map(), rules = {}, selected = null, shownRevision = null, shownGraph = "";
      let selectionGeneration = 0, detailRequest = 0;
      let busy = false, refreshing = false, timer, actionError = "", refreshError = "", message = "", intake = "";
      const expanded = new Set(), rowNodes = new Map();
      const edit = formDialog(panel, "Edit task");
      const note = formDialog(panel, "Add a progress note");
      const addSubtask = formDialog(panel, "Add subtask");
      const remove = formDialog(panel, "Delete task");

      const add = button(toolbar, "Add task", () => showEdit(), true);
      button(toolbar, "Open inbox", openInbox);
      const process = button(toolbar, "Process inbox", () => perform(async () => {
        await editors.flushInbox();
        const result = await send({ action: "process-inbox" });
        await editors.refreshInbox();
        const capture = result.added ? `Captured ${result.added} ${result.added === 1 ? "note" : "notes"}.` : "No new inbox notes.";
        return { message: [capture, result.warning].filter(Boolean).join(" ") };
      }));
      button(toolbar, "Task Settings", openSettings);
      button(toolbar, "Refresh", () => void refresh());
      search.addEventListener("input", renderList);
      for (const control of [filter, project, sort]) control.addEventListener("change", renderList);

      async function perform(action) {
        if (busy) return;
        busy = true;
        add.disabled = process.disabled = true;
        actionError = "";
        showStatus("Saving…");
        try {
          const result = await action();
          message = result.message ?? "Saved.";
          await refresh(true, result.select);
        } catch (failure) {
          actionError = failure.message;
          if (failure.status === 409) await refresh(true);
        } finally {
          busy = false;
          add.disabled = process.disabled = false;
          showStatus();
        }
      }

      function showStatus(pending) {
        setText(feedback, pending ?? [actionError, refreshError, intake, message].filter(Boolean).join(" · "));
        feedback.hidden = !feedback.textContent;
      }

      async function refresh(forced = false, selectTask) {
        if (signal.aborted || refreshing && !forced) return;
        if (forced && refreshing) {
          await refreshing;
          if (signal.aborted) return;
        }
        const pending = (async () => {
          try {
            const snapshot = await send();
            if (signal.aborted) return;
            items = new Map(snapshot.tasks.map(task => [task.id, task]));
            rules = snapshot.rules;
            intake = snapshot.intake;
            if (selectTask && items.has(selectTask)) selectDetail(selectTask);
            else if (selected && !items.has(selected)) selectDetail(null);
            choiceList(project, [["", "All projects"], ...[...new Set(snapshot.tasks.map(task => task.project)
              .filter(Boolean))].sort().map(name => [name, name])], project.value);
            renderList();
            await fetchDetail();
            refreshError = "";
          } catch (failure) {
            if (!signal.aborted) refreshError = failure.message;
          } finally {
            if (!busy) showStatus();
          }
        })();
        refreshing = pending;
        await pending;
        if (refreshing === pending) refreshing = false;
      }

      function matches(item) {
        const text = search.value.trim().toLocaleLowerCase();
        if (text && !`${item.title} ${item.project} ${item.id}`.toLocaleLowerCase().includes(text)) return false;
        if (project.value && item.project !== project.value) return false;
        if (filter.value === "attention") return ["needs_you", "needs_review"].includes(item.display);
        if (filter.value === "running") return active(item);
        if (filter.value === "draft") return ["draft", "untriaged"].includes(item.display);
        return !filter.value || item.display === filter.value;
      }

      function sortItems(a, b) {
        const order = sort.value;
        if (order === "updated") return b.updated.localeCompare(a.updated) || b.revision - a.revision;
        if (order === "status") return states[a.display].localeCompare(states[b.display]);
        if (order === "title") return a.title.localeCompare(b.title);
        return b.priority - a.priority || a.created.localeCompare(b.created);
      }

      function renderList() {
        const all = [...items.values()].sort(sortItems);
        const visible = [];
        if (search.value.trim() || project.value || filter.value) {
          for (const task of all.filter(matches)) visible.push({ task, depth: 0 });
        } else {
          const stack = all.filter(task => !task.parent).reverse().map(task => ({ task, depth: 0 }));
          while (stack.length) {
            const entry = stack.pop();
            visible.push(entry);
            if (expanded.has(entry.task.id)) {
              const children = entry.task.children.map(id => items.get(id)).sort(sortItems).reverse();
              for (const task of children) stack.push({ task, depth: entry.depth + 1 });
            }
          }
        }
        reconcile(rows, visible, rowNodes, ({ task }) => task.id, ({ task }) => {
          const row = element("tr");
          const label = row.insertCell();
          const line = element("div", "task-title-cell");
          label.append(line);
          const disclosure = button(line, "▸", () => {
            if (!expanded.delete(task.id)) expanded.add(task.id);
            renderList();
          });
          disclosure.classList.add("task-disclosure");
          button(line, task.title, () => choose(task.id)).classList.add("task-title");
          row.insertCell();
          row.insertCell();
          return row;
        }, (row, { task, depth }) => {
          const line = row.cells[0].firstChild;
          const [disclosure, title] = line.children;
          line.style.paddingInlineStart = `${Math.min(depth, 12) * 0.9}rem`;
          disclosure.hidden = !task.children.length || !!(search.value.trim() || project.value || filter.value);
          disclosure.setAttribute("aria-label", `Subtasks of ${task.title}`);
          disclosure.setAttribute("aria-expanded", String(expanded.has(task.id)));
          setText(disclosure, expanded.has(task.id) ? "▾" : "▸");
          setText(title, task.title);
          title.setAttribute("aria-pressed", String(task.id === selected));
          const prior = task.waiting.map(id => items.get(id)?.title).filter(Boolean).join(", ");
          const reason = task.display === "blocked" ? `Waiting on ${prior}` : task.reason;
          setText(row.cells[1], states[task.display]);
          row.cells[1].title = reason;
          row.cells[1].dataset.state = task.display;
          setText(row.cells[2], priorities.find(([key]) => Number(key) === task.priority)?.[1]);
        });
        setText(empty, visible.length ? "" : items.size ? "No tasks match these filters." : "No tasks yet.");
        empty.hidden = !!visible.length;
        const attention = all.filter(task => ["needs_you", "needs_review"].includes(task.display)).length;
        const label = attention ? `${attention} need attention` : undefined;
        if (view.badge?.label !== label) view.setBadge(label ? { label, dot: true, tone: "warn" } : null);
      }

      function selectDetail(id) {
        selectionGeneration++;
        selected = id;
        shownRevision = null;
        details.replaceChildren(element("p", "muted", id ? "Loading task…" : "Select a task to see its brief and progress."));
      }

      function choose(id) {
        if (!items.has(id)) return;
        selectDetail(id);
        const generation = selectionGeneration;
        renderList();
        void fetchDetail().catch(failure => {
          if (!signal.aborted && selectionGeneration === generation)
            details.replaceChildren(element("p", "muted", failure.message));
        });
      }

      async function fetchDetail() {
        const key = selected;
        const generation = selectionGeneration;
        const summary = items.get(key);
        if (!summary) return;
        const graph = JSON.stringify([summary.display, summary.waiting, summary.blocks, summary.children].map(
          value => Array.isArray(value) ? value.map(id => [id, items.get(id)?.title, items.get(id)?.display]) : value));
        if (summary.revision === shownRevision && graph === shownGraph) return;
        const requestId = ++detailRequest;
        let task;
        try {
          task = await send({ action: "detail", id: key });
        } catch (failure) {
          if (selectionGeneration !== generation || detailRequest !== requestId || signal.aborted) return;
          throw failure;
        }
        if (selectionGeneration !== generation || detailRequest !== requestId || signal.aborted || task.revision < shownRevision) return;
        shownRevision = task.revision;
        shownGraph = graph;
        renderDetail({ ...summary, ...task });
      }

      function change(task, action, data = {}) {
        return perform(async () => {
          const response = await send({ action, id: task.id, revision: task.revision, ...data });
          return { message: response.warning };
        });
      }

      function links(root, label, keys, task, removable = false) {
        if (!keys.length) return;
        const area = section(root, label);
        const list = element("ul", "task-links");
        area.append(list);
        for (const id of keys) {
          const item = items.get(id);
          if (!item) continue;
          const line = element("li");
          button(line, item.title, () => choose(id));
          line.append(element("span", "muted", states[item.display]));
          if (removable && !active(task)) {
            const remove = button(line, "Remove", () => change(task, "dependency", { dependency: id, add: false }));
            remove.setAttribute("aria-label", `Remove dependency on ${item.title}`);
          }
          list.append(line);
        }
      }

      function renderDetail(task) {
        const heading = element("div", "task-detail-heading");
        heading.append(element("h3", "", task.title), element("p", "muted",
          [kinds.find(([kind]) => kind === task.kind)?.[1], task.project || "Unassigned", states[task.display]].join(" · ")));
        const actions = element("div", "task-actions");
        const unavailable = active(task);
        button(actions, "Open Markdown", () => editors.openTask(task.id, view, signal).catch(failure => {
          actionError = failure.message;
          showStatus();
        }));
        button(actions, "Add note", () => showTextForm(note, "Progress note", "textarea", task, "note", "text"));
        if (unavailable) {
          if (task.state === "running") button(actions, "Stop", () => change(task, "stop", { attempt: task.attempt.id }));
        } else {
          button(actions, "Edit", () => showEdit(task));
          if (task.state !== "done") {
            button(actions, "Add subtask", () => showTextForm(addSubtask, "Subtask title", "text", task, "subtask", "title"));
            if (task.state !== "paused") button(actions, "Pause", () => change(task, "pause"));
            if (task.state !== "ready") button(actions, "Mark ready", () => change(task, "ready"));
            if (["report", "fix", "feature"].includes(task.kind) && !task.children.length && !task.waiting.length && !task.requested)
              button(actions, task.kind === "report" ? "Run Office review" : "Run in Codex", () => change(task, "run"));
            if (!task.waiting.length) button(actions, "Accept", () => change(task, "accept"));
            if (task.source && rules.model && !task.children.length)
              button(actions, "Plan with selected model", () => change(task, "triage"));
          } else button(actions, "Reopen", () => change(task, "ready"));
          button(actions, "Delete task", () => showDelete(task));
        }
        details.replaceChildren(heading, actions);
        if (task.reason) details.append(element("p", "task-reason", task.reason));
        else if (task.display === "needs_review" && task.children.length)
          details.append(element("p", "task-reason", "The subtasks are accepted. Review the parent task."));
        if (task.requested) details.append(element("p", "task-reason", "Run requested. The headless host will pick it up."));
        if (task.waiting.length) {
          const blocked = task.waiting.map(id => items.get(id)?.title).filter(Boolean).join(", ");
          details.append(element("p", "task-reason", `Waiting on ${blocked}`));
        }
        if (task.description) markdown(section(details, "Description"), task.description);
        if (task.acceptance) markdown(section(details, "Acceptance criteria"), task.acceptance);
        links(details, "Parent", task.parent ? [task.parent] : [], task);
        links(details, "Subtasks", task.children, task);
        links(details, "Dependencies", task.dependencies, task, true);
        links(details, "Blocks", task.blocks, task);
        if (!unavailable) {
          const values = [...items.values()].filter(item => item.id !== task.id && !task.dependencies.includes(item.id));
          if (values.length) {
            const picker = element("div", "task-actions");
            const input = select(picker, "Prerequisite", [["", "Choose a task"], ...values.sort(sortItems).map(item =>
              [item.id, `${item.title} · ${item.id.slice(0, 8)}`])], "");
            button(picker, "Add dependency", () => {
              if (input.value) void change(task, "dependency", { dependency: input.value, add: true });
            });
            details.append(picker);
          }
        }
        if (task.results.length) {
          const result = section(details, "Results");
          for (const entry of [...task.results].reverse()) {
            result.append(element("p", "muted", `Git revision ${entry.revision} · Job ${entry.job}`));
            markdown(result, entry.summary);
          }
        }
        if (task.attempt?.session) {
          const openSession = id => openFloatingPanel(view.workspace, "codex", { params: { host: "local", session: id } });
          button(details, "Open Codex session", () => openSession(task.attempt.id));
          const previous = task.sessions?.filter(id => id !== task.attempt.id) ?? [];
          if (previous.length) {
            const history = element("details", "task-section");
            history.append(element("summary", "", "Earlier Codex attempts"));
            for (const id of previous.toReversed()) button(history, id.slice(0, 8), () => openSession(id));
            details.append(history);
          }
        }
        if (task.updates.length) {
          const progress = section(details, "Progress");
          for (const update of [...task.updates].reverse()) {
            progress.append(element("p", "muted", `${localTime(update.at, true)} · ${update.author}`));
            markdown(progress, update.text);
          }
        }
        if (task.source) markdown(section(details, "Original inbox note"), task.source);
      }

      function dialogActions(container, submit, { label = "Save", chooseNew = false } = {}) {
        const actions = element("div", "task-actions");
        const feedback = status(container.form);
        const save = element("button", "primary", label);
        save.type = "submit";
        actions.append(save);
        const cancel = button(actions, "Cancel", () => container.dialog.close());
        if (container === remove) cancel.autofocus = true;
        container.form.append(actions);
        container.form.onsubmit = event => {
          event.preventDefault();
          if (busy) return;
          void perform(async () => {
            save.disabled = true;
            setText(feedback, "Saving…");
            try {
              const result = await submit();
              container.dialog.close();
              return { message: result.warning, select: chooseNew ? result.id : undefined };
            } catch (failure) {
              setText(feedback, failure.message);
              throw failure;
            } finally {
              save.disabled = false;
            }
          });
        };
        container.dialog.showModal();
      }

      function showEdit(task) {
        const label = task ? "Edit task" : "Add task";
        const id = task?.id ?? crypto.randomUUID().replaceAll("-", "");
        edit.dialog.setAttribute("aria-label", label);
        edit.form.replaceChildren(element("h3", "", label));
        const title = field(edit.form, "Title", "text", { value: task?.title ?? "", required: true, maxLength: 160 });
        const kind = select(edit.form, "Type", kinds, task?.kind ?? "task");
        const priority = select(edit.form, "Priority", priorities, String(task?.priority ?? 2));
        const projectName = field(edit.form, "Project", "text", { value: task?.project ?? rules.project ?? "", maxLength: 100 });
        const description = field(edit.form, "Description", "textarea", { value: task?.description ?? "", rows: 5, maxLength: 16000 });
        const acceptance = field(edit.form, "Acceptance criteria", "textarea", { value: task?.acceptance ?? "", rows: 3, maxLength: 4000 });
        const automatic = field(edit.form, "Allow automatic work under Task Settings", "checkbox", { checked: task?.automatic ?? true });
        dialogActions(edit, () => send({ action: task ? "edit" : "add", id, revision: task?.revision, title: title.value,
          kind: kind.value, priority: Number(priority.value), project: projectName.value, description: description.value,
          acceptance: acceptance.value, automatic: automatic.checked }), { chooseNew: !task });
      }

      function showDelete(task) {
        remove.form.replaceChildren(element("h3", "", "Delete task"),
          element("p", "", `Delete “${task.title}” and its progress?`));
        if (task.children.length) remove.form.append(element("p", "", "Subtasks will move up one level."));
        if (task.blocks.length) remove.form.append(element("p", "", "This also removes its links from dependent tasks."));
        dialogActions(remove, async () => {
          const result = await send({ action: "delete", id: task.id, revision: task.revision });
          expanded.delete(task.id);
          return result;
        }, { label: "Delete task" });
      }

      function showTextForm(container, label, type, task, action, key) {
        container.form.replaceChildren(element("h3", "", label));
        const input = field(container.form, label, type, { required: true, maxLength: key === "title" ? 160 : 12000 });
        dialogActions(container, () => send({ action, id: task.id, revision: task.revision, [key]: input.value }));
      }

      async function poll() {
        await refresh();
        if (!signal.aborted) timer = setTimeout(poll, 1800);
      }
      void poll();
      return () => {
        lifetime.abort();
        clearTimeout(timer);
        for (const modal of [edit.dialog, note.dialog, addSubtask.dialog, remove.dialog]) modal.close();
      };
    },
  };
}
