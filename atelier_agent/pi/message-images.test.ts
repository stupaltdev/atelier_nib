import assert from "node:assert/strict";
import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { DatabaseSync } from "node:sqlite";
import test, { after } from "node:test";

const dir = mkdtempSync(join(tmpdir(), "nib-images-"));
process.env.ATELIER_DB = join(dir, "test.sqlite");
process.env.ATELIER_GUILD_ID = "1";
delete process.env.ATELIER_CHANNEL_ID;
const db = new DatabaseSync(process.env.ATELIER_DB);
after(() => {
  db.close();
  rmSync(dir, { recursive: true, force: true });
});
// Same columns as atelier_agent/store.py.
db.exec(`
  CREATE TABLE messages (id INTEGER PRIMARY KEY, guild_id INTEGER, channel_id INTEGER, channel_name TEXT,
    author_id INTEGER, author_name TEXT, content TEXT, created_at INTEGER, is_bot INTEGER DEFAULT 0);
  CREATE TABLE message_images (message_id INTEGER, attachment_id INTEGER, guild_id INTEGER, channel_id INTEGER,
    filename TEXT, mime TEXT, data BLOB, PRIMARY KEY (message_id, attachment_id));
`);
const MSG = 1450000000000000123n;
db.prepare("INSERT INTO messages VALUES (?, 1, 100, 'general', 50, 'John', 'look at this code', 1000, 0)").run(MSG);
db.prepare("INSERT INTO message_images VALUES (?, 7, 1, 100, 'code.png', 'image/png', ?)").run(MSG, Buffer.from("pixels"));

const { default: register } = await import("./atelier-tools.ts");
const tools = new Map<string, any>();
const handlers = new Map<string, any>();
register({ on: (name: string, fn: any) => handlers.set(name, fn), registerTool: (tool: any) => tools.set(tool.name, tool) } as any);

function startTurn(slot = "999:1", channel = 100) {
  handlers.get("input")({ text: `[[atelier_ctx:${channel}:public:${slot}]]\nhi` });
  handlers.get("agent_start")();
}
const run = async (name: string, params: object, input = ["text", "image"]) =>
  (await tools.get(name).execute("id", params, undefined, undefined, { model: { input } })).content;

test("view_image returns a message's image and lists the channel's images without an id", async () => {
  startTurn();
  for (const id of [`${MSG}`, `[msg:${MSG}]`]) {
    const content = await run("view_image", { message_id: id });
    assert.deepEqual(content[1], { type: "image", data: Buffer.from("pixels").toString("base64"), mimeType: "image/png" });
  }
  assert.match((await run("view_image", {}))[0].text, new RegExp(`John \\(id:50\\) \\[msg:${MSG}\\] 1 image: look at this code`));
  assert.match((await run("view_image", { message_id: "5" }))[0].text, /no saved image/);
  assert.match((await run("view_image", { message_id: "abc" }))[0].text, /invalid message_id/);
  const blind = await run("view_image", { message_id: `${MSG}` }, ["text"]);
  assert.equal(blind.length, 1);
  startTurn("999:2", 200);
  assert.match((await run("view_image", {}))[0].text, /no saved images/);
});

test("search_messages gives the message id and image count", async () => {
  startTurn();
  assert.match((await run("search_messages", { query: "code" }))[0].text, new RegExp(`\\[msg:${MSG}\\]: look at this code \\[1 image saved\\]`));
});

test("react asks for a look at another message's image first", async () => {
  const params = { emoji: "😭", message_id: `${MSG}` };
  startTurn();
  assert.match((await run("react", params))[0].text, /view_image first/);
  await run("view_image", { message_id: `${MSG}` });
  assert.match((await run("react", params))[0].text, /queued reaction/);
  // Already attached to the prompt when it's the triggering message; no point when the model can't see.
  startTurn(`${MSG}:3`);
  assert.match((await run("react", params))[0].text, /queued reaction/);
  startTurn();
  assert.match((await run("react", params, ["text"]))[0].text, /queued reaction/);
});
