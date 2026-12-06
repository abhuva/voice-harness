import { button, choice, field, status } from "./operator_forms.js";
import { choiceList, element, localTime, reconcile, setText } from "./view.js";

const api = "/api/codex";
const local = `${api}/local/manager`;
const sessionFilters = [["all", "Current sessions"], ["active", "Running or waiting"],
  ["done", "Done"], ["favorites", "Favorites"], ["archived", "Archived"]];
const worktreeFilters = [["all", "All worktrees"], ["ready", "Eligible for removal"],
  ["review", "Needs attention"], ["removed", "Removed"]];
const sortChoices = [["updated", "Last activity"], ["created", "Creation date"],
  ["name", "Name"], ["size", "Largest first"]];

function bytes(value) {
  if (!Number.isFinite(value)) return "Size unavailable";
  const units = ["B", "KiB", "MiB", "GiB", "TiB"];
  const unit = Math.min(units.length - 1, Math.floor(Math.log2(Math.max(1, value)) / 10));
  return `${(value / 1024 ** unit).toLocaleString(undefined, { maximumFractionDigits: 1 })} ${units[unit]}`;
}

function sessionStatus(session) {
  if (session.deleted) return "Conversation deleted";
  if (session.maintaining) return "Maintenance in progress";
  if (session.deletionPending) return "Deletion pending";
  if (session.waiting) return "Waiting for approval";
  if (session.active) return "Running";
  if (session.worktree?.removed) return "Worktree removed";
  if (session.worktree?.removalPending) return "Removal pending";
  if (session.worktree?.pending) return "Worktree setup pending";
  if (session.archived) return "Archived";
  return session.done ? "Done" : "Idle";
}

export function codexManager(request, openCodex) {
  return {
    title: "Session Manager", icon: "▤", singleton: true, minSize: { width: 365, height: 330 },
    mount(root, view) {
      const lifetime = new AbortController();
      const { signal } = lifetime;
      const panel = element("section", "view-body codex-manager");
      root.classList.add("monitor-view");
      root.append(panel);
      const toolbar = element("div", "codex-manager-toolbar");
      const machine = field(toolbar, "Machine", "select");
      let machines = new Map([["local", "This machine"]]);
      choiceList(machine, [...machines], "local");
      const actions = element("div", "codex-manager-actions");
      toolbar.append(actions);
      const sessionsTab = button(actions, "Sessions", () => selectMode("sessions"));
      const worktreesTab = button(actions, "Worktrees", () => selectMode("worktrees"));
      const refresh = button(actions, "Refresh", () => void load(true));
      button(actions, "New session", () => openCodex({ host: machine.value }), true);
      panel.append(toolbar);

      const filters = element("div", "codex-manager-toolbar");
      const search = field(filters, "Search", "search", { placeholder: "Name, folder, or branch" });
      const project = field(filters, "Project", "select");
      const filter = field(filters, "Status", "select");
      const sort = field(filters, "Sort by", "select");
      panel.append(filters);
      const maintenance = element("div", "codex-manager-actions");
      const review = button(maintenance, "Review cleanup", () => preview(visible().filter(eligible)));
      const cancel = button(maintenance, "Cancel remaining", () => { cancelBatch = true; cancel.disabled = true; });
      panel.append(maintenance);
      const message = status(panel, "Loading saved Codex sessions…");
      const folderStatus = status(panel);
      const count = status(panel);
      const rows = element("ul", "codex-manager-list");
      const unmatched = element("section", "codex-manager-unmatched");
      panel.append(rows, unmatched);
      const dialog = element("dialog", "codex-manager-dialog");
      const dialogBody = element("div", "dialog-stack");
      const heading = element("h2");
      heading.id = `codex-manager-confirm-${view.id}`;
      dialog.setAttribute("aria-labelledby", heading.id);
      const copy = element("p");
      const previewList = element("ul");
      const dialogActions = element("div", "dialog-actions");
      button(dialogActions, "Cancel", () => dialog.close());
      const confirm = button(dialogActions, "", () => {
        dialog.close();
        confirmation();
      }, true);
      dialogBody.append(heading, copy, previewList, dialogActions);
      dialog.append(dialogBody);
      document.body.append(dialog);

      let sessions = [], unknown = [], mode = "sessions", loaded = false, loading = false;
      let busy = false, batch = false, cancelBatch = false, scanning, checked = 0, toCheck = 0, confirmation;
      let generation = 0;
      let openingFolder;
      const observations = new Map(), nodes = new Map();
      const call = (path, data, abort = signal) => request(path, data, false, abort);
      const route = (session, action) => `${local}/${encodeURIComponent(session.id)}/${action}`;
      const currentProject = session => session.worktree?.source ?? session.root;
      const isLocal = () => machine.value === "local";
      const eligible = session => !session.active && !session.maintaining && !session.deletionPending
        && !session.worktree?.removed && observations.get(session.id)?.state === "ready";

      function selectMode(value) {
        mode = value;
        search.value = "";
        choiceList(filter, mode === "sessions" ? sessionFilters : worktreeFilters, "all");
        choiceList(sort, mode === "sessions" ? sortChoices.slice(0, 3) : sortChoices, "updated");
        if (mode === "worktrees" && loaded) void scan();
        else stopScan();
        render();
      }

      function visible() {
        const query = search.value.trim().toLocaleLowerCase();
        const selected = filter.value;
        const worktrees = mode === "worktrees";
        const matches = sessions.filter(session => {
          if (project.value && project.value !== currentProject(session)) return false;
          if (query && ![session.name, session.root, currentProject(session), session.branch]
            .some(value => value.toLocaleLowerCase().includes(query))) return false;
          if (worktrees) {
            if (!session.worktree) return false;
            const state = observations.get(session.id)?.state;
            if (selected === "ready") return eligible(session);
            if (selected === "removed") return Boolean(session.worktree.removed);
            if (selected === "review") return state && state !== "removed" && state !== "ready";
            return true;
          }
          if (session.deleted) return false;
          if (selected === "archived") return session.archived;
          if (session.archived) return false;
          if (selected === "active") return session.active;
          if (selected === "done") return session.done;
          if (selected === "favorites") return session.favorite;
          return true;
        });
        const space = session => observations.get(session.id)?.bytes ?? -1;
        return matches.sort((a, b) => (!worktrees && Number(Boolean(b.favorite)) - Number(Boolean(a.favorite)))
          || (sort.value === "size" ? space(b) - space(a)
            : sort.value === "name" ? a.name.localeCompare(b.name)
              : (b[sort.value] ?? b.created).localeCompare(a[sort.value] ?? a.created))
          || a.name.localeCompare(b.name) || a.id.localeCompare(b.id));
      }

      function render() {
        const worktrees = mode === "worktrees";
        sessionsTab.setAttribute("aria-pressed", String(!worktrees));
        worktreesTab.setAttribute("aria-pressed", String(worktrees));
        worktreesTab.hidden = !isLocal();
        refresh.disabled = loading || busy;
        machine.disabled = busy || machines.size <= 1;
        sessionsTab.disabled = worktreesTab.disabled = busy;
        choice(project, [["", "All projects"], ...[...new Set(sessions.filter(session =>
          worktrees ? session.worktree : !session.deleted).map(currentProject))]
          .sort((a, b) => a.localeCompare(b)).map(path => [path, path])]);
        const items = visible();
        maintenance.hidden = !worktrees;
        cancel.hidden = !batch;
        review.disabled = busy || Boolean(scanning) || !items.some(eligible);
        const suffix = worktrees ? "worktrees" : "sessions";
        const sizes = worktrees ? items.map(session => observations.get(session.id)?.bytes).filter(Number.isFinite) : [];
        setText(count, !loaded ? "" : `${items.length} ${suffix}`
          + (worktrees && scanning ? ` · Checked ${checked} of ${toCheck}` : "")
          + (sizes.length ? ` · ${bytes(sizes.reduce((total, size) => total + size, 0))} estimated across ${sizes.length}` : "")
          + (worktrees && unknown.length ? ` · ${unknown.length} unmatched` : ""));
        reconcile(rows, items, nodes, session => session.id, makeRow, updateRow);
        unmatched.hidden = !worktrees || !unknown.length;
        if (!unmatched.hidden) {
          const paths = element("ul");
          paths.append(...unknown.map(path => element("li", "", path)));
          unmatched.replaceChildren(element("h3", "", "Unmatched entries"),
            element("p", "muted", "Review these paths in Windows Explorer."), paths);
        }
      }

      function makeRow() {
        const row = element("li", "codex-manager-row");
        const header = element("div", "codex-manager-row-header");
        row.name = element("strong");
        row.state = element("span", "muted");
        header.append(row.name, row.state);
        row.project = element("p", "codex-manager-path muted");
        row.source = element("p", "codex-manager-path muted");
        row.detail = element("p", "muted");
        const controls = element("div", "codex-manager-actions");
        row.append(header, row.project, row.source, row.detail, controls);
        row.open = button(controls, "Open", () => void open(row.session));
        row.favorite = button(controls, "☆", () => void edit(row.session, { favorite: !row.session.favorite }));
        row.done = button(controls, "Mark done", () => void edit(row.session, { done: !row.session.done }));
        row.archive = button(controls, "Archive", () => void edit(row.session, { archived: !row.session.archived }));
        row.delete = button(controls, "Delete conversation", () => confirmDelete(row.session));
        row.folder = button(controls, "Open folder", () => {
          openingFolder = row.session.id;
          setText(folderStatus, "Opening folder…");
          render();
          window.open(`/native/codex/open-folder?session=${encodeURIComponent(openingFolder)}`, "_blank");
        });
        row.removeWorktree = button(controls, "Remove worktree", () => preview([row.session]));
        return row;
      }

      function updateRow(row, session) {
        row.session = session;
        const worktrees = mode === "worktrees";
        const state = observations.get(session.id);
        setText(row.name, session.name);
        setText(row.state, sessionStatus(session));
        setText(row.project, [worktrees ? session.root : currentProject(session), session.branch].filter(Boolean).join(" · "));
        row.source.hidden = !worktrees;
        if (worktrees) setText(row.source, `Source project · ${currentProject(session)}`);
        setText(row.detail, worktrees
          ? [state?.reason ?? (session.worktree?.removed ? "Worktree removed" : "Waiting for inspection"),
            Number.isFinite(state?.bytes) ? bytes(state.bytes) : "", localTime(session.updated ?? session.created, true)]
            .filter(Boolean).join(" · ")
          : localTime(session.updated ?? session.created, true));
        setText(row.open, session.worktree?.pending && !session.readOnly ? "Complete worktree setup"
          : session.readOnly ? "Open history" : "Open");
        row.open.hidden = Boolean(session.deleted);
        row.open.disabled = busy || session.maintaining || session.deletionPending;
        const star = session.favorite ? "Remove favorite" : "Add favorite";
        setText(row.favorite, session.favorite ? "★" : "☆");
        row.favorite.title = star;
        row.favorite.setAttribute("aria-label", `${star} for ${session.name}`);
        row.favorite.setAttribute("aria-pressed", String(Boolean(session.favorite)));
        row.favorite.hidden = row.done.hidden = row.archive.hidden = row.delete.hidden = !isLocal() || worktrees;
        row.favorite.disabled = busy || session.maintaining || session.deletionPending;
        row.done.disabled = row.archive.disabled = row.favorite.disabled || session.active;
        setText(row.done, session.done ? "Mark open" : "Mark done");
        setText(row.archive, session.archived ? "Restore" : "Archive");
        setText(row.delete, session.deletionPending ? "Resolve deletion" : "Delete conversation");
        row.delete.disabled = busy || session.active || session.maintaining || Boolean(session.worktree?.removalPending);
        row.folder.hidden = !worktrees;
        row.folder.disabled = Boolean(openingFolder || session.maintaining || session.worktree?.removed || state?.state === "missing");
        row.removeWorktree.hidden = !worktrees;
        row.removeWorktree.disabled = busy || !eligible(session);
      }

      function setBusy(value) {
        if (value) {
          generation++;
          loading = false;
        }
        busy = value;
        render();
      }

      async function load(manual = false, background = false) {
        if (busy || (loading && background)) return;
        const ticket = ++generation;
        const selected = machine.value;
        loading = true;
        if (manual) stopScan();
        if (!background) setText(message, selected === "local" ? "Checking the local Codex service…" : "Loading saved sessions…");
        render();
        try {
          if (manual && selected === "local") await call(`${api}/local/start`, {});
          const result = await call(selected === "local" ? local : `${api}/${encodeURIComponent(selected)}/sessions`);
          if (signal.aborted || ticket !== generation) return;
          sessions = result.sessions;
          unknown = result.unmatched ?? [];
          loaded = true;
          if (!background) setText(message, "");
          if (manual && mode === "worktrees") void scan();
        } catch (error) {
          if (!signal.aborted && ticket === generation && !background) {
            setText(message, selected === "local" && error.status === 404
              ? "Restart the local Codex service when idle to load Session Manager." : error.message);
          }
        } finally {
          if (!signal.aborted && ticket === generation) {
            loading = false;
            render();
          }
        }
      }

      function stopScan() {
        scanning?.abort();
        scanning = undefined;
      }

      async function scan() {
        stopScan();
        observations.clear();
        const work = sessions.filter(session => session.worktree);
        const controller = new AbortController();
        scanning = controller;
        checked = 0;
        toCheck = work.length;
        render();
        async function next() {
          for (let session; !controller.signal.aborted && (session = work.shift());) {
            let result;
            try {
              result = await call(route(session, "worktree"), undefined, controller.signal);
            } catch (error) {
              result = { state: "review", reason: error.message };
            }
            if (controller.signal.aborted) return;
            observations.set(session.id, result);
            checked++;
            render();
          }
        }
        await Promise.all([next(), next(), next()]);
        if (scanning === controller) {
          scanning = undefined;
          render();
        }
      }

      function apply(session) {
        sessions = sessions.map(previous => previous.id === session.id ? session : previous);
      }

      async function open(session) {
        if (busy) return;
        const host = machine.value;
        if (session.worktree?.pending && !session.readOnly) {
          setBusy(true);
          setText(message, `Preparing the worktree for ${session.name}…`);
          try {
            ({ session } = await call(`${api}/${encodeURIComponent(host)}/sessions`, { id: session.id }));
            apply(session);
            setText(message, "");
          } catch (error) {
            if (!signal.aborted) setText(message, error.message);
            return;
          } finally {
            if (!signal.aborted) setBusy(false);
          }
        }
        if (!signal.aborted) openCodex({ host, session: session.id, machine: machines.get(host) });
      }

      async function edit(session, change) {
        if (busy) return;
        setBusy(true);
        setText(message, `Updating ${session.name}…`);
        try {
          apply((await call(route(session, "settings"), change)).session);
          setText(message, `Updated ${session.name}.`);
        } catch (error) {
          if (!signal.aborted) setText(message, error.message);
        } finally {
          if (!signal.aborted) setBusy(false);
        }
      }

      function ask(title, text, items, action, callback) {
        setText(heading, title);
        setText(copy, text);
        previewList.replaceChildren(...items.map(item => element("li", "", item)));
        previewList.hidden = !items.length;
        setText(confirm, action);
        confirmation = callback;
        dialog.showModal();
      }

      function preview(items) {
        if (busy || !items.length) return;
        const measured = items.map(session => observations.get(session.id)?.bytes).filter(Number.isFinite);
        const space = measured.length
          ? ` Estimated space ${bytes(measured.reduce((total, size) => total + size, 0))}`
              + (measured.length < items.length ? ` across ${measured.length} measured checkouts.` : ".")
          : "";
        ask("Remove eligible worktrees", `Git will recheck each checkout before removal.${space} Conversations open as read-only history.`,
          items.map(session => `${session.name} · ${session.branch} · ${session.root}`),
          `Remove ${items.length} ${items.length === 1 ? "worktree" : "worktrees"}`, () => void remove(items));
      }

      async function remove(items) {
        if (busy) return;
        stopScan();
        batch = true;
        cancelBatch = cancel.disabled = false;
        setBusy(true);
        let removed = 0, processed = 0;
        const failures = [];
        for (const session of items) {
          if (signal.aborted || cancelBatch) break;
          setText(message, `Checking and removing ${session.name} (${processed + 1} of ${items.length})…`);
          try {
            const result = await call(route(session, "remove"), { confirm: true });
            apply(result.session);
            observations.set(session.id, { state: "removed", reason: "Worktree removed" });
            removed++;
          } catch (error) {
            if (signal.aborted) return;
            failures.push(`${session.name}: ${error.message}`);
            observations.set(session.id, { state: "review", reason: error.message });
          }
          processed++;
          render();
        }
        if (signal.aborted) return;
        batch = false;
        setText(message, [`Removed ${removed} of ${items.length} worktrees.`,
          cancelBatch ? `Cancelled with ${items.length - processed} remaining.` : "", ...failures].filter(Boolean).join(" "));
        setBusy(false);
        void load(false, true);
      }

      function confirmDelete(session) {
        if (busy) return;
        ask("Delete conversation", `Permanently delete the Codex transcript for ${session.name} and its spawned threads?`,
          [], "Delete conversation", () => void deleteConversation(session));
      }

      async function deleteConversation(session) {
        setBusy(true);
        setText(message, `Deleting ${session.name}…`);
        try {
          apply((await call(route(session, "delete"), { confirm: true })).session);
          setText(message, `Deleted ${session.name}.`);
        } catch (error) {
          if (!signal.aborted) setText(message, error.message);
        } finally {
          if (!signal.aborted) {
            setBusy(false);
            void load(false, true);
          }
        }
      }

      machine.addEventListener("change", () => {
        stopScan();
        sessions = [];
        unknown = [];
        loaded = false;
        selectMode("sessions");
        void load(true);
      });
      for (const control of [search, project, filter, sort]) control.addEventListener("input", render);
      window.addEventListener("codex-folder", event => {
        if (event.detail.session !== openingFolder) return;
        openingFolder = undefined;
        setText(folderStatus, event.detail.error);
        render();
      }, { signal });
      selectMode("sessions");
      void load(true);
      void call(`${api}/hosts`).then(result => {
        if (signal.aborted) return;
        machines = new Map(result.hosts.map(host => [host.id, host.name]));
        choiceList(machine, [...machines], machine.value || "local");
        render();
      }).catch(() => {});
      const timer = setInterval(() => {
        if (view.visible && !document.hidden && loaded) void load(false, true);
      }, 8000);
      return () => {
        lifetime.abort();
        stopScan();
        clearInterval(timer);
        dialog.remove();
      };
    },
  };
}
