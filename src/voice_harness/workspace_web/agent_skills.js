import { button, field, status } from "./operator_forms.js";
import { renderMarkdown, splitFrontmatter } from "./session_markdown.js";
import { choiceList, element, setText } from "./view.js";

const api = "/api/codex";
const scopes = new Map([["repo", "Repository"], ["user", "User"], ["admin", "Admin"], ["system", "System"]]);
const source = skill => skill.pluginId || scopes.get(skill.scope) || skill.scope;

function disclosure(title, content) {
  const details = element("details");
  details.append(element("summary", "", title), element("pre", "", content));
  return details;
}

function showSkill(details, skill) {
  const metadata = element("dl", "agent-skill-properties");
  const properties = [["Name", skill.name], ["Scope", scopes.get(skill.scope) || skill.scope],
    ["Status", skill.enabled ? "Enabled" : "Disabled"], ["Plugin", skill.pluginId], ["Path", skill.path]];
  for (const [label, value] of properties) {
    if (value) metadata.append(element("dt", "", label), element("dd", "", value));
  }
  details.replaceChildren(element("h3", "", skill.interface?.displayName || skill.name),
    element("p", "", skill.description), metadata);
  if (skill.notice) details.append(element("p", "muted", skill.notice));
  if (typeof skill.text === "string") {
    const { frontmatter, body } = splitFrontmatter(skill.text);
    if (frontmatter !== null) details.append(disclosure("SKILL.md metadata", frontmatter));
    const instructions = element("div", "message-markdown");
    renderMarkdown(instructions, body, { tables: true });
    details.append(element("h4", "", "Instructions"), instructions);
  }
  const codexMetadata = Object.fromEntries(["interface", "dependencies", "shortDescription"]
    .filter(key => skill[key] != null).map(key => [key, skill[key]]));
  if (Object.keys(codexMetadata).length)
    details.append(disclosure("Codex metadata", JSON.stringify(codexMetadata, null, 2)));
}

export function agentSkills(request) {
  return {
    title: "Agent Skills", icon: "◇", singleton: true, minSize: { width: 420, height: 330 },
    mount(root) {
      const lifetime = new AbortController();
      const { signal } = lifetime;
      const panel = element("section", "view-body agent-skills");
      const toolbar = element("div", "agent-skills-toolbar");
      const host = field(toolbar, "Machine", "select");
      const checkout = field(toolbar, "Checkout", "select");
      const refresh = button(toolbar, "Refresh", () => void (host.value ? loadTargets() : loadHosts()));
      const location = element("p", "muted agent-skills-location");
      const feedback = status(panel, "Loading Codex machines…");
      const diagnostics = element("details", "agent-skills-errors");
      const split = element("div", "agent-skills-split");
      const browser = element("section", "agent-skills-browser");
      browser.setAttribute("aria-label", "Discovered skills");
      const search = field(browser, "Filter skills", "search", { placeholder: "Name, description, or source" });
      const count = status(browser);
      const list = element("ul", "agent-skills-list");
      const details = element("section", "agent-skills-detail");
      details.setAttribute("aria-label", "Skill details");
      const detailStatus = status(details, "Select a skill to view its details.");
      const definition = element("div");
      details.append(definition);
      browser.append(list);
      split.append(browser, details);
      panel.prepend(toolbar, location);
      panel.append(diagnostics, split);
      root.classList.add("monitor-view");
      root.append(panel);

      let skills = [], selected, generation = 0, detailGeneration = 0, loaded = false;
      let projectSkillsOnly = false, busy = false;
      const call = (path, data) => request(path, data, false, signal);
      const endpoint = () => `${api}/${encodeURIComponent(host.value)}/skills`;
      const current = ticket => !signal.aborted && ticket === generation;

      function renderList() {
        const query = search.value.trim().toLocaleLowerCase();
        const matching = skills.filter(skill => [skill.name, skill.description, source(skill), skill.path]
          .some(value => value.toLocaleLowerCase().includes(query)));
        setText(count, !loaded ? "" : `${matching.length === skills.length ? matching.length :
          `${matching.length} of ${skills.length}`} ${skills.length === 1 ? "skill" : "skills"}`);
        list.replaceChildren();
        for (const skill of matching) {
          const row = element("li");
          const control = button(row, skill.name, () => void selectSkill(skill));
          control.dataset.skill = skill.id;
          control.setAttribute("aria-pressed", String(selected === skill.id));
          const label = element("span", "agent-skill-source", source(skill) + (skill.enabled ? "" : " · Disabled"));
          control.append(label);
          control.title = skill.path;
          list.append(row);
        }
        if (loaded && skills.length && !matching.length)
          list.append(element("li", "muted", "No skills match this filter."));
      }

      function showSelection() {
        for (const control of list.querySelectorAll("button"))
          control.setAttribute("aria-pressed", String(control.dataset.skill === selected));
      }

      function clearDetails(message) {
        definition.replaceChildren();
        details.scrollTop = 0;
        setText(detailStatus, message);
      }

      async function selectSkill(skill) {
        if (selected === skill.id || busy) return;
        selected = skill.id;
        showSelection();
        const ticket = ++detailGeneration;
        clearDetails("Loading skill details…");
        try {
          const result = await call(endpoint(), { target: checkout.value, skill: skill.id });
          if (signal.aborted || ticket !== detailGeneration) return;
          setText(detailStatus, "");
          showSkill(definition, result.skill);
        } catch (error) {
          if (signal.aborted || ticket !== detailGeneration) return;
          selected = undefined;
          showSelection();
          setText(detailStatus, error.message);
        }
      }

      function start(message) {
        busy = true;
        refresh.disabled = checkout.disabled = true;
        skills = [];
        loaded = false;
        selected = undefined;
        ++detailGeneration;
        renderList();
        setText(location, "");
        setText(feedback, message);
        diagnostics.hidden = true;
        clearDetails("Select a skill to view its details.");
        return ++generation;
      }

      function finish() {
        busy = false;
        refresh.disabled = false;
        checkout.disabled = checkout.options.length <= 1;
      }

      async function loadSkills(previous) {
        const ticket = start("Discovering skills…");
        let selection;
        try {
          if (!checkout.value) {
            setText(feedback, "No Codex checkouts are available on this machine.");
            return;
          }
          const result = await call(endpoint(), { target: checkout.value });
          if (!current(ticket)) return;
          skills = result.skills.sort((a, b) => a.name.localeCompare(b.name) || a.path.localeCompare(b.path));
          loaded = true;
          setText(feedback, skills.length ? "" : "Codex discovered no skills for this checkout.");
          setText(location, result.root + (projectSkillsOnly ? " · Project skills" : ""));
          if (result.errors.length) {
            const errors = element("ul");
            for (const error of result.errors)
              errors.append(element("li", "", `${error.path} — ${error.message}`));
            diagnostics.replaceChildren(element("summary", "", `Discovery issues (${result.errors.length})`), errors);
            diagnostics.hidden = false;
          }
          renderList();
          selection = skills.find(skill => skill.id === previous);
        } catch (error) {
          if (current(ticket)) setText(feedback, error.message);
        } finally {
          if (current(ticket)) finish();
        }
        if (current(ticket) && selection) void selectSkill(selection);
      }

      async function loadTargets(restore = true) {
        const previousCheckout = restore ? checkout.value : "";
        const previousSkill = restore ? selected : undefined;
        const ticket = start("Loading Codex checkouts…");
        choiceList(checkout, [], "");
        try {
          if (host.value === "local") await call(`${api}/local/start`, {});
          if (!current(ticket)) return;
          const result = await call(endpoint());
          if (!current(ticket)) return;
          projectSkillsOnly = result.projectSkillsOnly;
          const targets = [...result.projects.map(item => [item.id, item.label]),
            ...result.sessions.map(item => [item.id, `${item.label} · ${item.worktree ? "Worktree" : "Session"}`])];
          choiceList(checkout, targets,
            targets.some(([id]) => id === previousCheckout) ? previousCheckout : (targets[0]?.[0] ?? ""));
          await loadSkills(checkout.value === previousCheckout ? previousSkill : undefined);
        } catch (error) {
          if (current(ticket)) {
            setText(feedback, error.message);
            finish();
          }
        }
      }

      async function loadHosts() {
        host.disabled = refresh.disabled = checkout.disabled = true;
        try {
          const { hosts } = await call(`${api}/hosts`);
          if (signal.aborted) return;
          choiceList(host, hosts.map(item => [item.id, item.name]), "local");
          host.disabled = hosts.length <= 1;
          await loadTargets();
        } catch (error) {
          if (signal.aborted) return;
          setText(feedback, error.message);
          refresh.disabled = false;
        }
      }

      host.addEventListener("change", () => void loadTargets(false), { signal });
      checkout.addEventListener("change", () => void loadSkills(), { signal });
      search.addEventListener("input", renderList, { signal });
      diagnostics.hidden = true;
      void loadHosts();
      return () => lifetime.abort();
    },
  };
}
