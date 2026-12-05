import { button, field, status } from "./operator_forms.js";
import { choiceList, element, setText } from "./view.js";

const endpoint = "/api/tasks";
const modelKey = model => model ? JSON.stringify(model) : "";
const modelLabel = offer => `${offer.model} (${offer.backend})`;

function pathField(root, title, action, browse, signal) {
  const row = element("div", "task-settings-path");
  const input = field(row, title);
  button(row, browse, () => {
    window.open(`/native/tasks/${action}?path=${encodeURIComponent(input.value)}`, "_blank");
  });
  window.addEventListener(`task-settings-${action}`, ({ detail }) => {
    if (detail.path) input.value = detail.path;
  }, { signal });
  root.append(row);
  return input;
}

function planningPrompt(root, view, send, editors, signal) {
  const row = element("div", "task-prompt-actions");
  const picker = field(row, "Planning prompt", "select");
  const refresh = button(row, "Refresh prompt files", () => void run("Checking prompt files…", load));
  const activate = button(row, "Use this prompt", () => void run("Activating prompt…", async () => {
    const revision = await editor.flush();
    showActive(await send({ action: "activate-prompt", name: opened, revision }));
    return "Prompt activated for future planning jobs.";
  }), true);
  const active = status(root);
  const feedback = status(root);
  const host = element("div", "task-prompt-editor");
  root.prepend(row);
  root.append(host);
  const help = element("p", "muted", "Edits save to the file. Use this prompt activates the saved version for planning.");
  root.append(help);
  let editor, opened, busy = false;

  function showActive(info) {
    setText(active, `Active prompt · ${info.active} · ${info.revision.slice(0, 12)}`);
  }

  async function run(pending, action) {
    if (busy) return;
    picker.disabled = refresh.disabled = activate.disabled = busy = true;
    setText(feedback, pending);
    try {
      const message = await action();
      if (!signal.aborted) setText(feedback, message ?? "");
    } catch (error) {
      if (!signal.aborted) setText(feedback, error.message);
    } finally {
      picker.disabled = refresh.disabled = busy = false;
      activate.disabled = !editor;
    }
  }

  async function open(name) {
    if (!name || name === opened) return;
    try {
      if (editor && !await editor.close()) return;
      const target = await send({ action: "open-prompt", name });
      if (signal.aborted) return;
      editor?.unmount();
      host.replaceChildren();
      editor = editors.embed(host, view, target);
      opened = name;
    } finally {
      picker.value = opened ?? name;
    }
  }

  async function load() {
    const info = await send({ action: "prompt-list" });
    if (signal.aborted) return;
    showActive(info);
    const name = info.files.includes(picker.value) ? picker.value : info.active;
    const options = info.files.map(file => [file, file]);
    if (!info.files.includes(info.active)) options.unshift([info.active, `${info.active} · File unavailable`]);
    choiceList(picker, options, name);
    await open(name);
  }

  picker.addEventListener("change", () => void run("Opening prompt file…", () => open(picker.value)));
  const removeGuard = view.guardClose(() => editor?.close() ?? true);
  void run("Loading planning prompts…", load);
  return () => {
    removeGuard();
    editor?.unmount();
  };
}

export function taskSettings(request, store, editors) {
  return {
    title: "Task Settings", icon: "⚙", singleton: true, minSize: { width: 310, height: 280 },
    mount(root, view) {
      const lifetime = new AbortController();
      const { signal } = lifetime;
      const form = element("form", "view-body task-settings");
      const fields = element("fieldset", "task-form");
      const model = field(fields, "Planning model", "select");
      const discovery = status(fields);
      model.setAttribute("aria-describedby", discovery.id = "task-model-discovery");
      fields.append(element("p", "muted",
        "The harness routes planning to an approved node that offers this model. That node receives the original inbox note and the active prompt."));
      const prompts = element("section", "task-prompt-settings");
      prompts.setAttribute("aria-label", "Planning prompt");
      fields.append(prompts);
      const project = field(fields, "Project name");
      const repository = pathField(fields, "Approved repository folder", "choose-repository", "Browse folders…", signal);
      const officeConfig = pathField(fields, "Office review configuration file", "choose-office-config", "Browse files…", signal);
      const reportPaths = field(fields, "Approved committed report files, one path per line", "textarea", { rows: 4 });
      const autoReports = field(fields, "Run ready reports on the approved Office worker", "checkbox");
      const autoFixes = field(fields, "Send ready fixes to Codex in isolated worktrees", "checkbox");
      fields.append(element("p", "muted",
        "Codex receives the task brief and accepted prerequisite results under your signed-in account. Reports use only the selected committed files."));
      const save = element("button", "primary", "Save settings");
      save.type = "submit";
      const actions = element("div", "task-actions");
      actions.append(save);
      fields.append(actions);
      form.append(fields);
      const feedback = status(form);
      const retry = button(form, "Retry loading settings", () => void load());
      root.append(form);

      function showModels(selected = model.value) {
        const offers = store.state.operator?.completion?.network_models;
        const options = (offers ?? []).map(({ offer, locations }) =>
          [modelKey(offer), `${modelLabel(offer)} · ${locations.join(", ")}`]);
        options.sort((a, b) => a[1].localeCompare(b[1]));
        if (selected && !options.some(([key]) => key === selected)) {
          const saved = JSON.parse(selected);
          const label = typeof saved === "string" ? `${saved} · Saved local setting` :
            `${modelLabel(saved)} · Currently unavailable`;
          options.unshift([selected, label]);
        }
        choiceList(model, [["", "Off"], ...options], selected);
        const stopped = ["stopped", "failed"].includes(store.state.host?.state);
        setText(discovery, stopped ? "Start the harness to discover planning models." : offers === undefined ?
          "Waiting for model discovery…" : offers.length ? "" : "No planning models advertised yet.");
        discovery.hidden = !discovery.textContent;
      }

      async function load() {
        retry.hidden = fields.disabled = true;
        setText(feedback, "Loading task settings…");
        try {
          const { rules } = await request(endpoint, undefined, false, signal);
          showModels(modelKey(rules.model));
          project.value = rules.project;
          repository.value = rules.repository;
          officeConfig.value = rules.officeConfig;
          reportPaths.value = rules.reportPaths.join("\n");
          autoReports.checked = rules.autoReports;
          autoFixes.checked = rules.autoFixes;
          fields.disabled = false;
          setText(feedback, "");
        } catch (error) {
          if (signal.aborted) return;
          setText(feedback, error.message);
          retry.hidden = false;
        }
      }

      form.addEventListener("submit", async event => {
        event.preventDefault();
        if (fields.disabled) return;
        const rules = { model: model.value ? JSON.parse(model.value) : "", project: project.value,
          repository: repository.value, officeConfig: officeConfig.value,
          reportPaths: reportPaths.value.split("\n").map(path => path.trim()).filter(Boolean),
          autoReports: autoReports.checked, autoFixes: autoFixes.checked };
        fields.disabled = true;
        setText(feedback, "Saving task settings…");
        try {
          const result = await request(endpoint, { action: "rules", rules }, false, signal);
          setText(feedback, result.warning || "Task settings saved.");
        } catch (error) {
          if (!signal.aborted) setText(feedback, error.message);
        } finally {
          fields.disabled = false;
        }
      });

      const unsubscribe = store.subscribe(() => showModels());
      const unmountPrompt = planningPrompt(prompts, view, body => request(endpoint, body, false, signal), editors, signal);
      void load();
      return () => {
        lifetime.abort();
        unsubscribe();
        unmountPrompt();
      };
    },
  };
}
