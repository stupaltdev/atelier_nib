import assert from "node:assert/strict";
import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test, { after } from "node:test";
import { createMcpToolName } from "@punch-bot/mcp";

const dir = mkdtempSync(join(tmpdir(), "nib-apollo-actions-"));
process.env.ATELIER_DB = join(dir, "test.sqlite");
process.env.ATELIER_GUILD_ID = "1";
after(() => rmSync(dir, { recursive: true, force: true }));

const { default: register } = await import("./atelier-tools.ts");
const handlers = new Map<string, any>();
register({ on: (name: string, fn: any) => handlers.set(name, fn), registerTool: () => {} } as any);

const N = (tool: string) => createMcpToolName("apollo-social", "apollo_" + tool);
function start(overrides: Record<string, unknown> = {}, slot = "apollo", server = "apollo-social") {
  const policy = {
    server, roomId: "current", peerId: "peer", peerUsername: "pal", maxActions: 3,
    rooms: { current: "peer", a: "alice", b: "bob", group: null },
    users: { alice: "alice", bob: "bob", pal: "peer" },
    ...overrides,
  };
  const encoded = Buffer.from(JSON.stringify(policy)).toString("base64url");
  return handlers.get("input")({ text: "[[atelier_ctx:0:private:" + slot + "]]\n[[atelier_apollo:" + encoded + "]]\nhi" });
}
const call = (tool: string, input: object = {}) => handlers.get("tool_call")({ toolName: N(tool), input });
function ready(overrides: Record<string, unknown> = {}) {
  start(overrides);
  assert.equal(call("read_chat", { roomId: "current" }), undefined);
}
function result(tool: string, text: string, isError: boolean) {
  return handlers.get("tool_result")({
    toolName: N(tool), input: {}, content: [{ type: "text", text }], isError,
    structuredContent: { content: [{ type: "text", text }], isError }, details: {},
  });
}

test("action policy is removed from the model input and requires reading first", () => {
  assert.deepEqual(start(), { action: "transform", text: "hi" });
  assert.equal(call("add_friend", { username: "alice" }).block, true);
  assert.equal(call("read_chat", { roomId: "current" }), undefined);
  assert.equal(call("add_friend", { username: "alice" }), undefined);
  assert.equal(call("send_message", { username: "alice", text: "hello alice" }), undefined);
  assert.equal(call("create_story", { text: "a story" }), undefined);
  assert.equal(call("react_message", { messageSeq: 1, reaction: "x" }).block, true);
  assert.equal(call("send_message", { roomId: "current", text: "done" }), undefined);
  assert.equal(call("send_message", { username: "pal", text: "again" }).block, true);
  assert.equal(call("mark_chat_read", { roomId: "current" }), undefined);
});

test("multi-recipient actions count each recipient", () => {
  ready({ maxActions: 2 });
  assert.equal(call("invite_story_collaborators", { storyId: "s", userIds: ["a", "b", "c"] }).block, true);
  assert.equal(call("send_message", { roomId: "a", text: "one" }), undefined);
  assert.equal(call("reply_to_story", { roomId: "b", storyId: "s", text: "two" }), undefined);
  assert.equal(call("send_message", { userId: "carol", text: "three" }).block, true);
  ready({ maxActions: 0 });
  assert.equal(call("add_friend", { username: "alice" }).block, true);
  assert.equal(call("send_message", { roomId: "current", text: "hi" }), undefined);
});

test("duplicate messages and group messages are blocked", () => {
  ready();
  assert.equal(call("send_message", { roomId: "a", text: "Hello there" }), undefined);
  assert.equal(call("send_message", { username: "bob", text: "  hello   THERE " }).block, true);
  assert.equal(call("send_message", { roomId: "group", text: "hello everyone" }).block, true);
  assert.equal(call("send_story", { storyId: "s", userIds: ["a", "b"] }).block, true);
  assert.equal(call("send_message", { roomId: "b", text: "something different" }), undefined);
});

test("sensitive, unknown and non-Apollo tools are blocked", () => {
  ready();
  for (const tool of [
    "end_session", "sign_out_other_sessions", "list_sessions", "set_profile", "set_privacy",
    "block_user", "unblock_user", "remove_friend", "delete_story", "delete_note",
    "clear_chat", "unsend_message", "send_blast", "future_tool",
  ]) {
    assert.equal(call(tool).block, true, tool);
  }
  for (const toolName of ["run_shell", "recall_memory", "send_file", "mcp__other__apollo_send_message"]) {
    assert.equal(handlers.get("tool_call")({ toolName, input: {} }).block, true, toolName);
  }
  assert.equal(call("send_message", { roomId: "a", photoPath: "/etc/passwd" }).block, true);
  assert.equal(call("get_message_photo", { messageSeq: 1, outputPath: "/tmp/x" }).block, true);
  assert.equal(call("mark_chat_read", { roomId: "a" }).block, true);
  assert.equal(handlers.get("tool_call")({ toolName: "codemode", input: {} }), undefined);
});

test("rate limit stops further actions but allows a reply to the requester", () => {
  ready();
  assert.equal(result("read_chat", JSON.stringify({ room: { messages: [{ text: "Rate limited..." }] } }), false), undefined);
  assert.equal(call("add_friend", { username: "alice" }), undefined);
  const changed = result("add_friend", "Rate limited: try again in 30 seconds", true);
  assert.match(changed.content.at(-1).text, /slow down/);
  assert.match(changed.structuredContent.content.at(-1).text, /slow down/);
  assert.match(call("add_friend", { username: "alice" }).reason, /rate limited/);
  assert.equal(call("send_message", { roomId: "a", text: "hi" }).block, true);
  assert.equal(call("send_message", { roomId: "current", text: "slow down a bit" }), undefined);
  assert.equal(call("mark_chat_read", { roomId: "current" }), undefined);
  ready();
  assert.equal(call("add_friend", { username: "alice" }), undefined);
});

test("next turn resets action permissions", () => {
  ready();
  handlers.get("input")({ text: "[[atelier_ctx:0:private:apollo]]\nhi" });
  assert.equal(call("send_message", { roomId: "current", text: "hi" }), undefined);
  assert.equal(call("send_message", { roomId: "a", text: "hi" }).block, true);

  start({}, "999:1");
  assert.equal(handlers.get("tool_call")({ toolName: "web_search", input: { query: "x" } }), undefined);
  assert.equal(call("send_message", { roomId: "a" }), undefined);
  assert.equal(call("send_message", { roomId: "b" }).block, true);
});

test("long MCP server names use the same shortened tool names", () => {
  const server = "my-very-long-apollo-server-name";
  start({}, "apollo", server);
  const invoke = (tool: string, input: object) =>
    handlers.get("tool_call")({ toolName: createMcpToolName(server, "apollo_" + tool), input });
  assert.equal(invoke("read_chat", { roomId: "current" }), undefined);
  assert.equal(invoke("add_friend", { username: "alice" }), undefined);
  assert.equal(invoke("block_user", { username: "alice" }).block, true);
});
