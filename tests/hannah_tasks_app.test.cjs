const assert = require("node:assert/strict");
const { EventEmitter } = require("node:events");
const { readFileSync } = require("node:fs");
const { join } = require("node:path");
const { Readable } = require("node:stream");
const test = require("node:test");
const { runInNewContext } = require("node:vm");

const source = readFileSync(join(__dirname, "../integrations/kindroid/hannah-tasks/main.js"), "utf8");
const target = "office-pc.example.ts.net:10000";
const token = "fixture_".repeat(5);

async function addTask({ status = 200, networkError = false, relayExits = false } = {}) {
  const calls = [];
  const relay = new EventEmitter();
  relay.stdout = new EventEmitter();
  relay.kill = () => calls.push("closed relay");
  const manifest = { grants: [`net:${target}`, `secret:tasks-token@${target}`] };
  const event = { trigger: "action", action: "add_task", input: { title: "Fixture task" } };
  const modules = {
    "./kin.json": manifest,
    "node:fs": { readFileSync: () => JSON.stringify(event) },
    "node:child_process": {
      execFileSync(command, args) {
        assert.equal(command, "kin");
        calls.push(Array.from(args));
        if (args[0] === "secret") return token;
      },
      spawn(command, args) {
        assert.equal(command, "kin");
        calls.push(Array.from(args));
        queueMicrotask(() => {
          if (relayExits) relay.emit("exit", 1);
          else relay.stdout.emit("data", `127.0.0.1:10000 → ${target}\n`);
        });
        return relay;
      },
    },
    "node:https": {
      request(options, onResponse) {
        calls.push("POST");
        assert.equal(options.host, "127.0.0.1");
        assert.equal(options.port, 10000);
        assert.equal(options.servername, "office-pc.example.ts.net");
        assert.notEqual(options.rejectUnauthorized, false);
        assert.equal(options.headers.Host, target);
        assert.equal(options.method, "POST");
        assert.equal(options.path, "/v1/hannah-tasks");
        assert.equal(options.headers.Authorization, `Bearer ${token}`);
        const request = new EventEmitter();
        request.end = body => {
          assert.equal(options.headers["Content-Length"], Buffer.byteLength(body));
          const change = JSON.parse(body);
          assert.equal(change.action, "add");
          assert.equal(change.title, event.input.title);
          assert.match(change.requestId, /^[a-f0-9]{32}$/);
          if (networkError) {
            request.emit("error", Object.assign(new Error("Connection reset"), { code: "ECONNRESET" }));
            return;
          }
          const response = Readable.from([JSON.stringify({ task: { id: "fixture-id", title: change.title } })]);
          response.statusCode = status;
          onResponse(response);
        };
        return request;
      },
    },
  };
  await runInNewContext(source, { require: name => modules[name] ?? require(name), AbortSignal, Buffer });
  return calls;
}

test("posts through the granted Kindroid relay with Office PC TLS validation", async () => {
  const calls = await addTask();
  assert.deepEqual(calls, [
    ["secret", "tasks-token"], ["tcp", target], "POST", "closed relay",
    ["end", "Saved in Voice Harness. Open · Fixture task · ID fixture-id"],
  ]);
});

test("reports a bad App token and leaves a lost reply unresolved", async () => {
  const denied = await addTask({ status: 401 });
  assert.deepEqual(denied.at(-1), ["end", "--failed", "Voice Harness rejected the App token. Check tasks-token in Kindroid."]);
  const lost = await addTask({ networkError: true });
  assert.equal(lost.filter(call => call === "POST").length, 1);
  assert.deepEqual(lost.at(-1), ["end", "--failed", "Voice Harness could not confirm the request. Check Hannah Tasks before adding it again."]);
});

test("reports a relay startup failure before attempting a write", async () => {
  const calls = await addTask({ relayExits: true });
  assert.ok(!calls.includes("POST"));
  assert.deepEqual(calls.at(-1), ["end", "--failed", "Hannah Tasks could not start Kindroid's network relay."]);
});
