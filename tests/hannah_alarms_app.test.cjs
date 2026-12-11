const assert = require("node:assert/strict");
const { EventEmitter } = require("node:events");
const { readFileSync } = require("node:fs");
const { join } = require("node:path");
const { Readable } = require("node:stream");
const test = require("node:test");
const { runInNewContext } = require("node:vm");

const code = readFileSync(join(__dirname, "../integrations/kindroid/hannah-alarms/main.js"), "utf8");
const target = "office-pc.example.ts.net:8443";
const token = "alarm_fixture_token_".repeat(3);
const alarm = { id: "08897d6f-167e-46ff-a58c-30358a9bfe6d", displayAt: "07:00 CET", label: "Test" };

async function invoke(action, input, result, group = null) {
  const calls = [];
  const manifest = { grants: ["net:" + target, "secret:alarms-token@" + target] };
  const modules = {
    "./kin.json": manifest,
    "node:fs": { readFileSync: () => JSON.stringify({ trigger: "action", action, input, group }) },
    "node:child_process": {
      execFileSync(command, args) {
        assert.equal(command, "kin");
        calls.push([...args]);
        if (args[0] === "secret") return token;
      },
      spawn(command, args) {
        assert.equal(command, "kin");
        assert.deepEqual([...args], ["tcp", target]);
        const relay = new EventEmitter();
        relay.stdout = new EventEmitter();
        relay.kill = () => calls.push(["closed relay"]);
        queueMicrotask(() => relay.stdout.emit("data", "ready"));
        return relay;
      },
    },
    "node:https": {
      request(options, onResponse) {
        assert.equal(options.servername, "office-pc.example.ts.net");
        assert.notEqual(options.rejectUnauthorized, false);
        assert.equal(options.path, "/v1/hannah-alarms");
        assert.equal(options.headers.Authorization, "Bearer " + token);
        const request = new EventEmitter();
        request.end = body => {
          const payload = JSON.parse(body);
          assert.match(payload.requestId, /^[0-9a-f-]{36}$/);
          calls.push([payload.action]);
          const reply = Readable.from([JSON.stringify({ requestId: payload.requestId, ...result })]);
          reply.statusCode = 200;
          onResponse(reply);
        };
        return request;
      },
    },
  };
  await runInNewContext(code, { require: name => modules[name] ?? require(name), AbortSignal, Buffer });
  return calls;
}

test("the separate alarm App uses scoped TLS and reports phone outcomes", async () => {
  const cases = [
    ["set_alarm", { inMinutes: 5 }, "set", { state: "applied", alarm }, /^Set on the phone for 07:00/],
    ["edit_alarm", { id: alarm.id, inMinutes: 20 }, "edit", { state: "queued" }, /^Queued for the phone/],
    ["delete_alarm", { id: alarm.id }, "delete", { state: "applied" }, /^The phone confirmed deletion/],
    ["list_alarms", {}, "list", { state: "applied", alarms: [alarm] }, /^07:00 CET · Test · ID /],
  ];
  for (const [action, input, operation, outcome, expected] of cases) {
    const calls = await invoke(action, input, outcome);
    assert.deepEqual(calls.slice(0, 3), [["secret", "alarms-token"], [operation], ["closed relay"]]);
    assert.equal(calls[3][0], "end");
    assert.match(calls[3][1], expected);
  }
});

test("group chat cannot open the alarm bridge", async () => {
  const calls = await invoke("set_alarm", { inMinutes: 5 }, {}, "fixture-group");
  assert.deepEqual(calls, [["end", "--failed", "Hannah Alarms is available in one-on-one chat."]]);
});
