const { execFileSync, spawn } = require("node:child_process");
const { randomUUID } = require("node:crypto");
const { once } = require("node:events");
const { readFileSync } = require("node:fs");
const { request } = require("node:https");
const { json } = require("node:stream/consumers");
const manifest = require("./kin.json");

const path = "/v1/hannah-alarms";
const operations = { set_alarm: "set", edit_alarm: "edit", delete_alarm: "delete", list_alarms: "list" };
const network = manifest.grants.filter(grant => grant.startsWith("net:"));

function bridge() {
  const target = network[0]?.slice(4);
  if (network.length !== 1 || !/^[a-z0-9.-]+(?::(?:8443|10000))?$/.test(target ?? "")
      || !manifest.grants.includes(`secret:alarms-token@${target}`)) {
    throw new Error("Hannah Alarms needs one authorized HTTPS host for its token.");
  }
  if (!/:(8443|10000)$/.test(target)) return [target, "{{secret:alarms-token}}"];
  const token = execFileSync("kin", ["secret", "alarms-token"], {
    encoding: "utf8", stdio: ["ignore", "pipe", "ignore"], timeout: 5000,
  }).trim();
  if (!/^[A-Za-z0-9_-]{32,128}$/.test(token)) throw new Error("Hannah Alarms needs its bridge token.");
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
      throw new Error("Hannah Alarms could not start Kindroid's network relay.", { cause: error });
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
  const signal = AbortSignal.timeout(14000);
  if (/:(8443|10000)$/.test(target)) return requestThroughRelay(target, headers, body, signal);
  const response = await fetch(`https://${target}${path}`, {
    method: "POST", headers, body, redirect: "error", signal,
  });
  return { status: response.status, result: await response.json().catch(() => null) };
}

function display(alarm) {
  const local = alarm.displayAt || new Date(alarm.at).toISOString();
  const label = alarm.label ? " · " + alarm.label : "";
  return local + label + " · ID " + alarm.id;
}

async function run() {
  const event = JSON.parse(readFileSync(0, "utf8"));
  if (event.trigger !== "action" || event.group != null || event.input?.group != null
      || !Object.hasOwn(operations, event.action)) {
    throw new Error("Hannah Alarms is available in one-on-one chat.");
  }
  const action = operations[event.action];
  const data = { ...event.input, action, requestId: randomUUID() };
  const [target, token] = bridge();
  const { status, result } = await send(target, token, data);
  if (status === 401) throw new Error("Office PC rejected the alarm token. Check alarms-token in Kindroid.");
  if (status !== 200 || !result) {
    throw new Error(status === 409 && typeof result?.error === "string"
      ? result.error : "Office PC could not confirm the alarm request. Check the phone before trying again.");
  }
  switch (result.state) {
    case "applied":
      if (action === "list") {
        return result.alarms.length ? result.alarms.map(display).join("\n") : "The phone has no scheduled alarms.";
      }
      if (action === "delete") return "The phone confirmed deletion of alarm " + data.id + ".";
      return (action === "set" ? "Set on the phone for " : "Updated on the phone to ") + display(result.alarm);
    case "queued":
      return "Queued for the phone. The change is still unconfirmed. Request ID " + result.requestId + ".";
    case "rejected":
      throw new Error(result.error || "The phone rejected the alarm request.");
    case "expired":
      throw new Error("The alarm request expired before the phone could apply it.");
    case "unavailable":
      throw new Error("The phone did not return its alarm list. Check the connection and try the list again.");
    default:
      throw new Error("The phone outcome is uncertain. Check its alarms before trying the change again.");
  }
}

run().then(
  result => execFileSync("kin", ["end", result], { stdio: "inherit" }),
  error => {
    const message = ["TimeoutError", "AbortError"].includes(error.name) || error instanceof TypeError
        || ["ECONNRESET", "ECONNREFUSED", "EPIPE", "ETIMEDOUT"].includes(error.code)
      ? "Office PC could not confirm the alarm request. Check the phone before trying again."
      : error.message;
    execFileSync("kin", ["end", "--failed", message], { stdio: "inherit" });
  },
);
