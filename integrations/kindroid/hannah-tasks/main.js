const { execFileSync } = require("node:child_process");
const { randomUUID } = require("node:crypto");
const { readFileSync } = require("node:fs");
const manifest = require("./kin.json");

const operations = { add_task: "add", find_tasks: "find", update_task: "update" };
const network = manifest.grants.filter(grant => grant.startsWith("net:"));

function bridge() {
  const target = network[0]?.slice(4);
  if (network.length !== 1 || !/^[a-z0-9.-]+(?::10000)?$/.test(target ?? "")
      || !manifest.grants.includes(`secret:tasks-token@${target}`)) {
    throw new Error("Hannah Tasks needs one authorized HTTPS host for its token.");
  }
  if (!target.endsWith(":10000")) return [target, "{{secret:tasks-token}}"];
  const token = execFileSync("kin", ["secret", "tasks-token"], { encoding: "utf8", stdio: ["ignore", "pipe", "ignore"] }).trim();
  if (!/^[A-Za-z0-9_-]{32,128}$/.test(token)) throw new Error("Hannah Tasks needs its bridge token.");
  return [target, token];
}

function display(task) {
  const due = task.due ? ` · due ${task.due}` : "";
  const state = task.done ? "Done" : "Open";
  return `${state} · ${task.title}${due} · ID ${task.id}`;
}

async function run() {
  const event = JSON.parse(readFileSync(0, "utf8"));
  if (event.trigger !== "action" || event.group != null || event.input?.group != null
      || !Object.hasOwn(operations, event.action)) {
    throw new Error("Hannah Tasks is available in one-on-one chat.");
  }
  const action = operations[event.action];
  const data = { ...event.input, action };
  if (action === "add") data.requestId = randomUUID().replaceAll("-", "");
  const [host, token] = bridge();
  const response = await fetch(`https://${host}/v1/hannah-tasks`, {
    method: "POST",
    headers: { Authorization: `Bearer ${token}`, "Content-Type": "application/json" },
    body: JSON.stringify(data),
    redirect: "error",
    signal: AbortSignal.timeout(8000),
  });
  if (!response.ok) {
    const result = await response.json().catch(() => ({}));
    throw new Error(response.status === 409 && typeof result.error === "string"
      ? result.error : "Voice Harness did not accept the task request.");
  }
  const result = await response.json();
  if (action !== "find") return "Saved in Voice Harness. " + display(result.task);
  if (!result.tasks.length) return "No matching open tasks.";
  const tasks = result.tasks.map(display).join("\n");
  return result.more ? tasks + "\nMore matches are available. Narrow the search." : tasks;
}

run().then(
  result => execFileSync("kin", ["end", result], { stdio: "inherit" }),
  error => {
    const message = error.name === "TimeoutError" || error instanceof TypeError
      ? "Voice Harness could not confirm the request. Check Hannah Tasks before adding it again."
      : error.message;
    execFileSync("kin", ["end", "--failed", message], { stdio: "inherit" });
  },
);
