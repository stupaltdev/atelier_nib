# Nib (formerly Atelier Bot)

Nib is a bring-your-own-key chatbot for the Atelier friend group, added to the existing py-cord bot.
The Discord side is Python; each channel gets a private `pi --mode rpc` child process from
[punch-bot/core](https://github.com/punch-bot/core) (`@punch-bot/cli` 1.5.3, `--thinking` defaults to `minimal`; models that don't support minimal clamp to `low`). The model only has
`web_search`, `web_fetch`, `load_skill`, `react`, server memory (`remember`, `forget`, `recall_memory`, `search_messages`), `view_image`, `send_file`, `render_screenshot`, `run_shell`, `codemode` (sandboxed QuickJS tool batching), `start_coding_task` and `start_website_task` (background jobs, below), and the website tools below.
No general filesystem or code execution access. It can read images, sees reactions and the message being replied to, and can react to messages.

## Setup

1. Node >= 22.13, Python >= 3.11.
2. Python deps: `python3 -m venv .venv && .venv/bin/pip install -r requirements.txt`.
3. Pi runtime: `cd atelier_agent/pi && npm install --ignore-scripts`.
4. In the Discord developer portal, enable the **Message Content** and **Server Members** privileged
   intents for the bot.
5. Copy `.env.example` to `.env` and fill it in:
   - `DISCORD_TOKEN`, `ATELIER_GUILD_ID` (required), `ATELIER_OWNER_ID` (optional), `ATELIER_ADMIN_IDS` (optional comma-separated user IDs)
   - `ATELIER_DATA_DIR` (optional, default `./data`)
   - `ATELIER_PROVIDER` / `ATELIER_MODEL` / `ATELIER_API_KEY` / `EXA_API_KEY` (optional fallbacks)
6. Run: `set -a && . ./.env && set +a && .venv/bin/python bot.py` (nothing loads `.env` automatically).

## Using it

- `/ask prompt:... [image:...]`, or mention the bot (including replies with reply-ping enabled), or use one of your personal summon words. Silent replies to the bot (reply-ping off) do not trigger it unless a summon word is present. Messages that ping @everyone, @here or a role are ignored (summon words too) unless they also mention the bot directly or reply-ping it. Pinging the bot's own role (the one Discord creates for it, often with the same name) counts as mentioning the bot.
- Images: attach up to 4 (png/jpeg/gif/webp, 10 MB each) to the message, or mention the bot in a reply to a message
  with images. The model needs image input (e.g. DeepSeek V4.1 Flash); core resizes large images.
- Earlier images: Nib can look at images on recent messages too ("@nib what's up with john's code?"). It finds the message in
  the chat and opens its images with `view_image`. It also looks at a message's images before reacting to it. The newest 30
  images per channel are kept in `atelier.sqlite` (`ATELIER_SAVED_IMAGES` changes this, 0 turns it off), up to 4 per message,
  shrunk if large. Only opted-in members' (and Nib's own) images in public channels are saved. They go away when the message is deleted or
  its author opts out.
- Replies: when you reply to a message and mention the bot (or use a summon word), it sees that message too. Messages from people who
  haven't opted in stay hidden (same for their images).
- `/agent optin`, `/agent optout`, `/agent status`, `/agent timezone`, `/agent chimein on|off`, `/agent summon add|remove|list|clear`, `/agent jobs`, `/agent canceljob`.
- **Chiming in:** Nib replies on its own to messages where it has something to add, like a question to the whole group
  or someone talking about Nib. TypeSafe's Jev picks them from small batches of opted-in members' public messages, so
  this needs `/agentadmin jev` set up. A reply comes about 8 seconds or more after the message, at most one every 3 minutes per channel.
  Raise `JEV_REPLY_CONFIDENCE` (0 to 1, default 0.75) to make Nib pickier.
  These replies don't ping, can't start jobs or send files, and are skipped while Nib is busy in that channel.
  Messages that ping @everyone, @here or a role are left alone. Nib can still decline with `[NO_REPLY]`.
- `/agent chimein mode:off` stops Nib replying or reacting to you on its own (Jev and joining in on reactions
  included). Pings, replies and summon words keep working, and nothing stored is deleted, unlike `/agent optout`.
- First use opts a member in automatically. Opted-out members are not stored and cannot use the bot.

## Admin dashboard

`/agentadmin` (ephemeral, owner + delegated Nib admins):

- `provider name:...` / `model name:...` / `thinking level:...` / `apikey` / `exakey` (optional: search works keyless via Exa's MCP endpoint, a key only raises rate limits)
- `workermodel name:...` / `workerthinking level:...` (background coding/website workers; worker model defaults to the main model and uses the same provider/key; `high` writes much better websites, at 10 to 25 minutes and roughly 7 to 23 cents each)
- `chimein [mode:on|off]` (whether Nib replies to relevant messages without being asked, on by default, needs Jev; no value shows the current state)
- `status` (provider, model, reasoning, worker model/reasoning, key tail, exa key, jev status & 24h stats, chime-in state, admin count, stats including dreams & reactions)
- `jev` (configure TypeSafe's Jev System One, which picks messages for Nib to reply or react to: API key, model, mode `on`/`shadow`/`off`, daily call limit, base URL)
- `mcp add name:... url:...` / `mcp remove name:...` / `mcp key name:...` (remote MCP servers, below)
- `skills` (installed skills)
- `dream [channel:...] [compact:...]` (run a silent memory-consolidation dream pass now, optionally compacting afterward)
- `reset channel:...` (fresh session for a channel)
- `export` (download every stored message as `atelier-messages.jsonl`)
- `admins add|remove|clear` (owner only: delegate or revoke `/agentadmin` access for contributors) and `admins list` (owner + admins)

Changing provider, model or keys stops every child process (including one mid-turn) so the next turn uses the new config.
Keys are stored in plain text in `data/atelier.sqlite` and the private `data/pi/agent/auth.json` and `mcp.json` (mode 0600).


## MCP servers

Admins can connect remote MCP servers with `/agentadmin mcp add`. Then everyone who can talk to Nib can use their tools.

- Remote only: the URL must be public and start with `https://`. Local (stdio) and old SSE servers don't work.
- `/agentadmin mcp key` opens a private form. The key is sent as `Authorization: Bearer <key>`. Servers that need an OAuth
  sign-in or a different header aren't supported.
- To change a URL, remove the server and add it again. Removing a server deletes its key.
- Nib calls MCP tools from `codemode` scripts. Background workers don't get them.
- If a server doesn't connect (bad URL or key), Nib just won't have its tools. The reason is printed in the bot's log.

## Downloadable files

Ask Nib for a download (for example, a code file, text file, SVG, or a file from a saved website).
Nib uses `send_file` to attach it to its reply in the current channel, with or without reply text.
It can attach up to 10 files per turn, with an 8 MiB limit per file and 8 MiB total.

## Restricted shell

`run_shell(command, timeout_ms?)` runs allowlisted system utilities in a workspace shared by turns in
the same Discord channel (`<data_dir>/shell/<channel_id>`), separate from bot data, sites, and jobs.
For example, use `echo hello | tr a-z A-Z` or `seq 1 5 | wc -l`. Commands accept quoted arguments
and up to six pipe stages, but run without a shell, inherited credentials, or networking. They do not
support interpreters, redirection, variables, command substitution, absolute paths, parent traversal,
or filesystem links. Only one file-modifying command is allowed per pipeline.

The workspace is capped at 100 entries and 10 MiB. Calls time out after 5 seconds by default
(100–10,000 ms configurable), and combined output is capped at 16 KiB. Background workers don't get this tool.
Execution requires 64-bit x86 or ARM Linux with Landlock ABI 3 or later and `libseccomp.so.2`
available; if the sandbox cannot be applied the command does not run. Individual utilities must
be installed in `/usr/bin`. The Docker image includes the supporting packages.

## Background jobs

When someone asks for code bigger than a quick snippet, Nib calls `start_coding_task` and replies that it's on it.
After that turn, the bot starts a separate `pi` worker process for the job, outside the channel's lock. Nib keeps
chatting in every channel while the job runs. When the worker finishes, the bot replies to the message that asked for
the job, with the worker's summary and the files attached. A flat set of up to 10 files goes as individual attachments.
Anything nested or bigger goes as one zip, within 8 MiB. Nib hears about the finished job on that channel's next turn,
so a follow-up ("add X to that") can pass `continue_job` and start from the earlier job's files.

- Workers write files only: `list_files`, `read_file`, `write_file`, `edit_file`, `delete_file`, plus `web_search`,
  `web_fetch`, `load_skill`, `render_screenshot` (browserless static HTML/CSS/SVG screenshots + layout measurements via `blitz-py`;
  linked Google/Bunny fonts are fetched and cached), `check_copy` (flags advert-style and wink-at-the-reader lines, rules in `copycheck.py`),
  and `codemode` (sandboxed QuickJS tool batching).
  They cannot run, install, or execute project code, and every path stays inside the job's workspace,
  `<data_dir>/jobs/<id>/work` (max 200 files, 1 MiB each, 20 MiB total).
- At most 5 jobs run at once, one per turn, each up to 45 minutes.
- `/agent jobs` lists running jobs. `/agent canceljob id:...` cancels one (the requester or a Nib admin).
- A bot restart can't resume a running job, so the bot replies to the requester that it was cut off.

Website builds work the same way. For a new site or a full rework, Nib calls `start_website_task` with the site name
and the request in the person's own words. The worker follows the website guide in `WEBSITE_JOB_RULES` (`prompt.py`) and starts from a copy of the saved site, if one exists. When the job succeeds, its workspace
replaces `<data_dir>/websites/<name>`, so a failed or cancelled job leaves the saved site unchanged, and if Cloudflare
Pages is configured the bot publishes it automatically right away and includes the live link in the reply (no
confirmation needed). The reply has no attachments. While a website job runs, `create_website` and
`update_website_file` refuse to touch that site. Small edits still use `update_website_file` directly (which also
publishes automatically by default).

## Website publishing

Nib can build static websites in channel with `create_website`, edit them with `update_website_file`, or build/rework them in the background with `start_website_task`. All three automatically publish to Cloudflare Pages right away when configured (no confirmation prompt); `publish_website` stays available to republish an existing saved site on demand. Workspaces live in `<data_dir>/websites/<site-name>`; every publish bundles all saved sites into one Cloudflare Pages project so existing sites stay live at `/<site-name>/`.

Configure publishing with `/agentadmin pages` (or the `.env` fallback keys in `.env.example`):

- `CLOUDFLARE_ACCOUNT_ID` and a `CLOUDFLARE_API_TOKEN` with **Pages Write**
- `ATELIER_PAGES_PROJECT` (default `atelier-nib-sites`), created automatically if missing
- optional `ATELIER_PAGES_DOMAIN`, one custom subdomain such as `sites.example.com`

The token stays server-side in the bot settings/environment and is redacted from child-process stderr. To use a domain whose DNS lives in another Cloudflare account, create a `CNAME` for the subdomain there pointing at `<project>.pages.dev`; the Pages account validates and serves it once `/agentadmin pages` saves the same hostname. A URL looks like `https://sites.example.com/my-site/`.

Run the publisher tests with `cd atelier_agent/pi && npm test`.

## Skills

Skills are folders with a `SKILL.md` (frontmatter `name:` matching the folder, and a one-line `description:`),
plus optional `.md`/`.txt` reference files. Their names and descriptions go into the system prompt; the model
loads one with the `load_skill` tool when a message matches. `load_skill` can only read `.md`/`.txt` files
inside skill folders, nothing else on disk.

- Bundled: `atelier_agent/skills/` (ships `atelier`: Atelier server lore, members, projects, culture, design references, and house slang; and `astral-design`: frontend design, implementation, and visual review workflow using `render_screenshot`).
- Your own: `data/skills/<name>/SKILL.md` (or under `ATELIER_DATA_DIR`). Same name overrides a bundled skill.
- `/agentadmin skills` lists what's installed. New skills apply on the next turn, no restart needed.

## Logs

- pi session transcripts are JSONL files: `<data_dir>/pi/sessions/<channel_id>/*.jsonl` for channel sessions and
  `<data_dir>/jobs/<job_id>/session/*.jsonl` for background jobs. `/agentadmin reset channel:...` deletes a channel's
  session directory. Render one with `atelier_agent/pi/node_modules/.bin/pi --export <file>`.
- pi stderr diagnostics are kept in memory (last 40 lines, shown on process exit errors). Set `ATELIER_PI_LOG` to a
  file path to also append them there, tagged `[channel:<id>]` or `[job:<id>]`, scrubbed of secrets and rotated once
  at 5 MiB to `<path>.1`.
- Chat turns abort with "the model got stuck in a repetition loop" on repeated output, and "the model hit its reasoning
  budget" when thinking exceeds its cap. A coding worker that hits the reasoning budget is retried once with a note to
  write files incrementally instead of drafting them in its head.

## Privacy model

- Opt-in by use. Only members who used the agent have their messages stored, and only in public channels (where `@everyone` has View Channel and Read Message History; private channels and private threads are never indexed, and any previously stored rows for channels that are non-public or become private are purged automatically). Memory saving (`remember`) and dreaming are also disabled in private channels so private context cannot leak into shared server memory.
- Opting out deletes that member's stored messages, memories, reactions, timezone, and summon words, and blocks further use.
- All data stays local in `data/atelier.sqlite` (gitignored). Nothing is sent anywhere except the
  configured model provider, Exa when `web_search` is used, any MCP server an admin adds, and the target host when `web_fetch` fetches a public URL.
- **Dreaming & compaction:** Before a channel session compacts at ~100k context tokens (or via `/agentadmin dream`), the agent runs a silent dream turn to deduplicate and consolidate durable member/server facts into SQLite `memories`, then compacts with Atelier-focused instructions. Relevant consolidated memories are automatically surfaced in background turn context so the agent doesn't rely solely on static skill files.
- **Reactions, Jev & clockboard (`⏰`):** Opted-in members' reactions are tracked and shown in turn context; the agent can react via `react` (reserving `⏰` sparingly for top-tier clockboard messages), can join in on other members' reactions without replying in chat (with per-channel cooldown, ignoring reactions on its own messages), and uses `[NO_REPLY]` to suppress reply text while still applying queued reactions and, on regular turns, delivering queued files. When TypeSafe's Jev is configured (`/agentadmin jev` or `TYPESAFE_API_KEY` / `JEV_*` env vars), Jev evaluates small truncated batches of opted-in public messages via `POST /v1/systemone` (`noul` + `choice` questions) and nominates one message per batch, to reply to (see Chiming in) or else to react to. Reaction candidates go to Nib's stateless overflow reaction lane; Nib picks an emoji reflecting its own thoughts or outputs `[NO_REPLY]` to turn down false alarms.

## Apollo Social watcher

**No spamming:** by default, in any turn Nib can message only one Apollo chat, at most 3 times (once in watcher turns).
`atelier_agent/pi/apollo-guard.ts` blocks further `apollo_send_*` calls in code, whatever anyone asks for.
The exception is opt-in Apollo DM actions, described below, which are limited by `atelier_agent/pi/apollo-actions.ts`.

By default Nib only touches Apollo Social when someone on Discord asks it to, through the Apollo MCP server
an admin connects with `/agentadmin mcp`. The optional watcher lets Nib friend back and answer DMs on Apollo by itself.

**Setup:** connect the Apollo MCP with `/agentadmin mcp add` (and `/agentadmin mcp key` if it needs one), set
`APOLLO_WATCHER_ENABLED=true`, and restart the bot. That's all. If `APOLLO_SESSION_TOKEN` is also set, the watcher
calls the Apollo API directly instead, which is preferred when a token is available.

Once started, it checks Apollo every `APOLLO_POLL_SECONDS` (default 30).

- **With a token:** it calls `GET /state` with the saved ETag. When nothing changed Apollo answers 304, and the watcher
  stops there without running the model. Incoming friend requests come from `incoming` in `/state`.
- **Without a token (MCP mode):** it uses the connected MCP server whose name contains `apollo`, or the one named by
  `APOLLO_MCP_NAME`. It calls that server's tools directly over MCP streamable HTTP, with no model: `apollo_list_chats`
  for rooms with their unread state and messages, and `apollo_list_friend_requests` for pending incoming friend requests. If the server is older and doesn't have that tool,
  it falls back to `apollo_list_notifications` (notifications of kind `request`), which may miss some requests. It hashes the result to tell whether anything
  changed, ignoring fields that change on their own like `lastSeen`. If no Apollo MCP server is connected at startup,
  the watcher stays off and says so in the log. A server added later is picked up after a restart.

- **Friend requests:** incoming requests are accepted without the model (`POST /links { user, action: "accept" }`, or
  `apollo_accept_friend` in MCP mode). Turn this off with `APOLLO_AUTO_ACCEPT_FRIENDS=false`. In the notification fallback, an old
  request notification whose request is no longer pending just fails to accept and is dropped after 3 tries.
- **DM replies:** an unread DM whose latest message isn't from nib gets one headless agent turn on a spare pi worker.
  The turn uses nib's usual persona and the Apollo MCP tools: it reads the chat with `apollo_read_chat`, sends at most one
  reply with `apollo_send_message`, and marks the chat read. The watcher then marks the chat read itself. Turn replies
  off with `APOLLO_AUTO_REPLY=false`. Group chats are skipped unless `APOLLO_REPLY_GROUPS=true`.
  Replies always need the Apollo MCP connected, in both modes.
- **Actions from Apollo DMs (opt-in):** off by default. Set `APOLLO_ALLOW_ACTIONS=true` and restart to let people who DM
  nib on Apollo ask it to add a friend, DM someone, react, post a story and do other similar Apollo actions.
  It is off by default so that updating an existing watcher doesn't change what strangers can ask nib to do.
  This applies only to DMs; group chats (when `APOLLO_REPLY_GROUPS=true`) still get replies only.
  The prompt tells nib to act only on clear new requests from that DM's sender, and to refuse spam, harassment, slurs,
  mass messages, group blasts and repeated messages. A tool-call guard in the pi worker enforces an allowlist:
  account settings, sessions, blocks, deletions and blasts can't be used, nor can Discord or other non-Apollo tools.
  `APOLLO_MAX_ACTIONS_PER_TURN` (default 3) caps actions per turn, counting each recipient separately; 0 allows no actions.
  One reply back to the sender doesn't count against it. Failed action calls count too.
  If the Apollo MCP returns `Rate limited...`, further actions are blocked and nib tells the requester to slow down.
  A failed action turn is not retried, because it may already have done something.
  Set `APOLLO_ACTIONS_FRIENDS_ONLY=true` (default `false`) to allow actions only for nib's friends; everyone else still gets
  a normal reply. In token mode this checks the exact `friends` list from `/state`. The current Apollo MCP doesn't list all
  friends, so in MCP mode nib only recognizes a friend who has an active note or a friends-only story, or whom one of nib's
  own active stories can be shared with. If none of those confirm it, the turn is reply-only. Use token mode if the
  friends-only setting needs to recognize every friend.
- **No insults:** every Apollo watcher turn, whether reply-only or with actions, tells nib never to insult or name-call
  anyone (for example calling someone a "loser"), even when asked or as a joke.
- **No double replies:** the latest message seq handled in each room is saved in `atelier.sqlite`, so a message is never
  answered twice, even after a restart. A failed reply-only turn is retried on the next polls, up to 3 attempts, then the chat is
  marked read and left alone. If no model or no MCP server is set up, the chat stays unread until that is fixed.
- **Rate cap:** at most `APOLLO_REPLY_LIMIT_PER_HOUR` reply turns per person per hour (default 10, 0 for no limit).
  Messages over the cap are marked read without a reply, so they aren't retried.
- **Log channel:** set `APOLLO_LOG_CHANNEL_ID` to post a short line to a Discord channel for each accepted request,
  handled chat, skipped reply or failure.

When the watcher is first turned on, DMs that are already unread get answered too. The session token is never passed
to the pi processes. `APOLLO_USER_ID` overrides nib's Apollo user id, and `APOLLO_API_BASE` overrides the API base URL
in token mode.
