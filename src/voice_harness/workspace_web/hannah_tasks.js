import { button, field, status } from "./operator_forms.js";
import { element, setText } from "./view.js";

const endpoint = "/api/hannah-tasks";
const dateLabel = new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeZone: "UTC" });
const timeLabel = new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short" });

function dueLabel(due) {
  if (!due) return "";
  const dateOnly = due.length === 10;
  return (dateOnly ? dateLabel : timeLabel).format(new Date(due));
}

function localFields(due) {
  if (due.length <= 10) return [due, ""];
  const time = new Date(due);
  const two = value => String(value).padStart(2, "0");
  return [
    [time.getFullYear(), two(time.getMonth() + 1), two(time.getDate())].join("-"),
    [two(time.getHours()), two(time.getMinutes())].join(":"),
  ];
}

export function hannahTasksPanel(request) {
  return {
    title: "Hannah Tasks", icon: "☷", singleton: true, minSize: { width: 310, height: 245 },
    mount(root) {
      const lifetime = new AbortController();
      const { signal } = lifetime;
      const send = data => request(endpoint, data, false, signal);
      const panel = element("section", "view-body hannah-tasks-panel");
      const toolbar = element("div", "task-toolbar");
      const list = element("div", "hannah-task-list");
      const dialog = element("dialog", "operator-dialog task-dialog");
      const form = element("form", "task-form");
      const heading = element("h3");
      dialog.setAttribute("aria-label", "Edit Hannah task");
      form.append(heading);
      const title = field(form, "Title", "text", { required: true, maxLength: 160 });
      const details = field(form, "Details", "textarea", { rows: 3, maxLength: 2000 });
      const date = field(form, "Due date", "date");
      const time = field(form, "Due time", "time");
      const formStatus = status(form);
      const actions = element("div", "task-actions");
      form.append(actions);
      const cancel = button(actions, "Cancel", () => dialog.close());
      const save = element("button", "primary", "Save");
      save.type = "submit";
      actions.append(save);
      dialog.append(form);
      panel.append(toolbar);
      const feedback = status(panel, "Loading tasks…");
      panel.append(list, dialog);
      root.append(panel);

      let editing, originalFields, submitted, saving = false, pendingRefresh, signature;
      const add = button(toolbar, "Add task", () => edit(), true);

      function edit(task) {
        editing = task;
        submitted = undefined;
        setText(heading, task ? "Edit task" : "Add task");
        setText(formStatus, "");
        title.value = task?.title ?? "";
        details.value = task?.details ?? "";
        originalFields = localFields(task?.due ?? "");
        [date.value, time.value] = originalFields;
        time.disabled = !date.value;
        dialog.showModal();
        title.focus();
      }

      function render(groups) {
        const next = JSON.stringify(groups);
        if (next === signature) return;
        signature = next;
        const sections = [];
        for (const [label, tasks] of Object.entries(groups)) {
          if (!tasks.length) continue;
          const section = element("section");
          const rows = element("ul");
          section.append(element("h3", "", label), rows);
          for (const task of tasks) {
            const row = element("li");
            const copy = element("div", "hannah-task-copy");
            copy.append(element("strong", "", task.title));
            if (task.due) copy.append(element("span", "muted", dueLabel(task.due)));
            if (task.details) copy.append(element("p", "", task.details));
            const controls = element("div", "task-actions");
            const editButton = button(controls, "Edit", () => edit(task));
            editButton.setAttribute("aria-label", "Edit " + task.title);
            const label = task.done ? "Reopen" : "Done";
            const toggle = button(controls, label, () => void change({
              action: "update", id: task.id, revision: task.revision, done: !task.done,
            }));
            toggle.setAttribute("aria-label", label + " " + task.title);
            row.append(copy, controls);
            rows.append(row);
          }
          sections.push(section);
        }
        list.replaceChildren(...(sections.length ? sections : [element("p", "muted", "No tasks yet.")]));
      }

      function refresh() {
        if (pendingRefresh || saving || signal.aborted) return pendingRefresh;
        pendingRefresh = send().then(({ groups }) => {
          if (signal.aborted) return;
          render(groups);
          if (feedback.textContent === "Loading tasks…" || feedback.dataset.loadError) {
            setText(feedback, "");
            delete feedback.dataset.loadError;
          }
        }).catch(error => {
          if (signal.aborted) return;
          setText(feedback, error.message);
          feedback.dataset.loadError = "true";
        }).finally(() => { pendingRefresh = undefined; });
        return pendingRefresh;
      }

      async function change(data, fromForm = false) {
        if (saving) return;
        saving = true;
        add.disabled = save.disabled = cancel.disabled = true;
        const message = fromForm ? formStatus : feedback;
        setText(message, "Saving…");
        try {
          await pendingRefresh;
          await send(data);
          if (fromForm) dialog.close();
          setText(feedback, "Saved.");
        } catch (error) {
          if (!signal.aborted) setText(message, error.message);
        } finally {
          saving = false;
          add.disabled = save.disabled = cancel.disabled = false;
          void refresh();
        }
      }

      date.addEventListener("input", () => {
        time.disabled = !date.value;
        if (!date.value) time.value = "";
      });
      dialog.addEventListener("cancel", event => { if (saving) event.preventDefault(); });
      form.addEventListener("submit", event => {
        event.preventDefault();
        const unchanged = date.value === originalFields[0] && time.value === originalFields[1];
        const due = unchanged ? editing?.due ?? "" : date.value && time.value
          ? new Date(date.value + "T" + time.value).toISOString() : date.value;
        const fields = { title: title.value, details: details.value, due };
        if (editing) {
          void change({ action: "update", id: editing.id, revision: editing.revision, ...fields }, true);
        } else {
          const key = JSON.stringify(fields);
          if (submitted?.key !== key) submitted = { key, id: crypto.randomUUID().replaceAll("-", "") };
          void change({ action: "add", requestId: submitted.id, ...fields }, true);
        }
      });

      void refresh();
      const timer = setInterval(refresh, 3000);
      return () => {
        clearInterval(timer);
        lifetime.abort();
        dialog.close();
      };
    },
  };
}
