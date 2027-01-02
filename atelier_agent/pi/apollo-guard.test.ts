import assert from "node:assert/strict";
import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test, { after } from "node:test";

const dir = mkdtempSync(join(tmpdir(), "nib-apollo-"));
process.env.ATELIER_DB = join(dir, "test.sqlite");
process.env.ATELIER_GUILD_ID = "1";
after(() => rmSync(dir, { recursive: true, force: true }));

const { default: register } = await import("./atelier-tools.ts");
const handlers = new Map<string, any>();
register({ on: (name: string, fn: any) => handlers.set(name, fn), registerTool: () => {} } as any);

const SEND = "mcp__apollo-social__apollo_send_message";
const startTurn = (slot = "999:1") => handlers.get("input")({ text: `[[atelier_ctx:100:public:${slot}]]\nhi` });
const call = (toolName: string, input: object) => handlers.get("tool_call")({ toolName, input });

test("a turn can only message one Apollo chat", () => {
  startTurn();
  assert.equal(call(SEND, { roomId: "a", text: "hi" }), undefined);
  const blocked = call(SEND, { roomId: "b", text: "hi" });
  assert.equal(blocked.block, true);
  assert.match(blocked.reason, /one Apollo chat per turn/);
  assert.equal(call(SEND, { roomId: "a", text: "again" }), undefined);
  // The next turn starts fresh.
  startTurn("999:2");
  assert.equal(call(SEND, { roomId: "b", text: "hi" }), undefined);
});

test("messages to one chat are capped per turn", () => {
  startTurn();
  for (let i = 0; i < 3; i++) assert.equal(call(SEND, { roomId: "a" }), undefined);
  assert.equal(call(SEND, { roomId: "a" }).block, true);
});

test("watcher turns get one message", () => {
  startTurn("apollo");
  assert.equal(call(SEND, { roomId: "a" }), undefined);
  assert.equal(call(SEND, { roomId: "a" }).block, true);
});

test("a send without a room is blocked and other tools are untouched", () => {
  startTurn();
  assert.equal(call(SEND, {}).block, true);
  for (const room of ["a", "b", "c", "d"]) {
    assert.equal(call("mcp__apollo-social__apollo_read_chat", { roomId: room }), undefined);
  }
  assert.equal(call("web_search", { query: "x" }), undefined);
});
