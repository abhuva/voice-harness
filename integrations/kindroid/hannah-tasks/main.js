const { execFileSync, spawn } = require("node:child_process");
const { randomUUID } = require("node:crypto");
const { once } = require("node:events");
const { readFileSync } = require("node:fs");
const { request } = require("node:https");
const { json } = require("node:stream/consumers");
const manifest = require("./kin.json");

const path = "/v1/hannah-tasks";
const operations = { add_task: "add", find_tasks: "find", update_task: "update" };
const network = manifest.grants.filter(grant => grant.startsWith("net:"));

function bridge() {
  const target = network[0]?.slice(4);
  if (network.length !== 1 || !/^[a-z0-9.-]+(?::10000)?$/.test(target ?? "")
      || !manifest.grants.includes(`secret:tasks-token@${target}`)) {
    throw new Error("Hannah Tasks needs one authorized HTTPS host for its token.");
  }
  if (!target.endsWith(":10000")) return [target, "{{secret:tasks-token}}"];
  const token = execFileSync("kin", ["secret", "tasks-token"], {
    encoding: "utf8", stdio: ["ignore", "pipe", "ignore"], timeout: 5000,
  }).trim();
  if (!/^[A-Za-z0-9_-]{32,128}$/.test(token)) throw new Error("Hannah Tasks needs its bridge token.");
  return [target, token];
}

async function requestThroughRelay(target, headers, body, signal) {
  const [host, port] = target.split(":");
  const relay = spawn("kin", ["tcp", target], { stdio: ["ignore", "pipe", "ignore"] });
  try {
    try {
      // Kindroid's CLI writes its stdout readiness line from the server's listen callback.
      await Promise.race([
        once(relay.stdout, "data", { signal }),
        once(relay, "exit", { signal }).then(() => { throw new Error("Relay exited."); }),
      ]);
    } catch (error) {
      throw new Error("Hannah Tasks could not start Kindroid's network relay.", { cause: error });
    }
    // The local port carries TLS to Office PC, whose hostname the client verifies.
    const response = await new Promise((resolve, reject) => {
      const peer = request({
        host: "127.0.0.1", port: Number(port), servername: host, agent: false,
        method: "POST", path, signal,
        headers: { ...headers, Host: target, "Content-Length": Buffer.byteLength(body) },
      }, resolve);
      peer.once("error", reject);
      peer.end(body);
    });
    return { status: response.statusCode, result: await json(response).catch(() => null) };
  } finally {
    relay.kill();
  }
}

async function send(target, token, data) {
  const headers = { Authorization: `Bearer ${token}`, "Content-Type": "application/json" };
  const body = JSON.stringify(data);
  const signal = AbortSignal.timeout(12000);
  if (target.endsWith(":10000")) return requestThroughRelay(target, headers, body, signal);
  const response = await fetch(`https://${target}${path}`, {
    method: "POST", headers, body, redirect: "error", signal,
  });
  return { status: response.status, result: await response.json().catch(() => null) };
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
  const [target, token] = bridge();
  const { status, result } = await send(target, token, data);
  if (status === 401) throw new Error("Voice Harness rejected the App token. Check tasks-token in Kindroid.");
  if (status !== 200) {
    throw new Error(status === 409 && typeof result?.error === "string"
      ? result.error : "Voice Harness did not accept the task request.");
  }
  if (action !== "find") return "Saved in Voice Harness. " + display(result.task);
  if (!result.tasks.length) return "No matching open tasks.";
  const tasks = result.tasks.map(display).join("\n");
  return result.more ? tasks + "\nMore matches are available. Narrow the search." : tasks;
}

run().then(
  result => execFileSync("kin", ["end", result], { stdio: "inherit" }),
  error => {
    const message = ["TimeoutError", "AbortError"].includes(error.name) || error instanceof TypeError
        || ["ECONNRESET", "ECONNREFUSED", "EPIPE", "ETIMEDOUT"].includes(error.code)
      ? "Voice Harness could not confirm the request. Check Hannah Tasks before adding it again."
      : error.message;
    execFileSync("kin", ["end", "--failed", message], { stdio: "inherit" });
  },
);
