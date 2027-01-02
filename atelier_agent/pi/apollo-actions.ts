import { createHash } from "node:crypto";

// Enforced limits for Apollo DM turns that may act on the sender's requests.
export interface ApolloActionPolicy {
  server: string;
  roomId: string;
  peerId: string;
  peerUsername: string;
  maxActions: number;
  // Known rooms: canonical user id for DMs, or null for groups.
  rooms: Record<string, string | null>;
  users: Record<string, string>;
}

const READS = new Set([
  "apollo_get_me", "apollo_list_chats", "apollo_read_chat", "apollo_list_stories",
  "apollo_get_story_viewers", "apollo_list_events", "apollo_get_profile", "apollo_find_user",
  "apollo_list_notes", "apollo_get_story_media", "apollo_get_story_collaborators",
  "apollo_get_story_share_recipients", "apollo_preview_group_invite", "apollo_get_group_photo",
  "apollo_list_friend_requests", "apollo_get_chat_activity", "apollo_get_story_detail",
  "apollo_get_voice_message", "apollo_get_video_message", "apollo_get_message_photo",
  "apollo_search_gifs", "apollo_browse_music",
]);

const MESSAGES = new Set([
  "apollo_send_message", "apollo_send_voice_message", "apollo_send_video_message",
  "apollo_reply_to_story", "apollo_reply_to_note",
]);

const DISTRIBUTE = new Set(["apollo_send_story", "apollo_invite_story_collaborators"]);

const ACTIONS = new Set([
  ...MESSAGES, ...DISTRIBUTE,
  "apollo_react_message", "apollo_create_story", "apollo_reshare_story",
  "apollo_add_friend", "apollo_accept_friend", "apollo_set_note",
  "apollo_vote_note", "apollo_vote_poll", "apollo_vote_story",
  "apollo_create_group", "apollo_add_group_member", "apollo_create_event", "apollo_rsvp_event",
]);

const DISCOVERY = new Set(["codemode", "tool_search"]);
const RATE_NOTE = "Stop all further Apollo actions for this turn and don't retry. Tell the person who DMed you to slow down and try again later.";

function normalize(value: unknown): string {
  return typeof value === "string" ? value.trim().toLowerCase() : "";
}

function normalizeText(value: unknown): string {
  return typeof value === "string" ? value.normalize("NFKC").toLowerCase().replace(/\s+/g, " ").trim() : "";
}

function hasLocalPath(value: unknown): boolean {
  if (Array.isArray(value)) return value.some(hasLocalPath);
  if (!value || typeof value !== "object") return false;
  return Object.entries(value).some(([key, child]) =>
    (/path$/i.test(key) && child !== undefined && child !== null) || hasLocalPath(child));
}

function strings(value: unknown): string[] | null {
  if (value === undefined) return [];
  if (!Array.isArray(value) || value.some((v) => typeof v !== "string" || !v.trim())) return null;
  return value as string[];
}

function exposedName(server: string, tool: string): string {
  const name = `mcp__${server}__${tool}`.replace(/[^A-Za-z0-9_]/g, "_");
  if (name.length <= 64) return name;
  const hash = createHash("sha256").update(`${server}\0${tool}`).digest("hex").slice(0, 8);
  return `${name.slice(0, 55)}_${hash}`;
}

export function parseApolloActionPolicy(text: string): { policy: ApolloActionPolicy; text: string } | null {
  const match = /^\[\[atelier_apollo:([A-Za-z0-9_-]+)\]\]\n([\s\S]*)$/.exec(text);
  if (!match) return null;
  try {
    const p = JSON.parse(Buffer.from(match[1], "base64url").toString("utf8"));
    if (!p || typeof p.server !== "string" || !p.server || typeof p.roomId !== "string" || !p.roomId ||
        !Number.isInteger(p.maxActions) || p.maxActions < 0 || !p.rooms || !p.users) return null;
    return { policy: p as ApolloActionPolicy, text: match[2] };
  } catch {
    return null;
  }
}

export class ApolloActionGuard {
  private policy: ApolloActionPolicy | null = null;
  private names = new Map<string, string>();
  private actions = 0;
  private replied = false;
  private rateLimited = false;
  private readCurrent = false;
  private sentTexts = new Map<string, string>();

  reset(policy: ApolloActionPolicy | null = null): void {
    this.policy = policy;
    this.names.clear();
    this.actions = 0;
    this.replied = false;
    this.rateLimited = false;
    this.readCurrent = false;
    this.sentTexts.clear();
    if (policy) {
      for (const tool of [...READS, ...ACTIONS, "apollo_mark_chat_read"]) {
        this.names.set(exposedName(policy.server, tool), tool);
      }
    }
  }

  get active(): boolean {
    return this.policy !== null;
  }

  private user(id: string): string {
    return `user:${normalize(id)}`;
  }

  private room(roomId: string): string {
    const p = this.policy!;
    const id = normalize(roomId);
    if (id === normalize(p.roomId)) return this.current();
    if (Object.hasOwn(p.rooms, id)) {
      const peer = p.rooms[id];
      return peer === null ? "group" : this.user(peer);
    }
    return `room:${id}`;
  }

  private current(): string {
    const p = this.policy!;
    return p.peerId ? this.user(p.peerId) : `room:${normalize(p.roomId)}`;
  }

  /** undefined means let it through; otherwise the reason to block. Allowed attempts count even if they fail. */
  check(toolName: string, input: unknown): string | undefined {
    const p = this.policy;
    if (!p) return undefined;
    if (DISCOVERY.has(toolName)) return undefined;
    const tool = this.names.get(toolName);
    if (!tool) {
      return "blocked: this Apollo DM turn can't use that tool. Account settings, sessions, blocks, deletions, mass messages and non-Apollo tools are off limits.";
    }
    const args = (input && typeof input === "object" && !Array.isArray(input) ? input : {}) as Record<string, unknown>;
    if (hasLocalPath(args)) return "blocked: Apollo DM turns can't read or write local files on the MCP server.";
    if (READS.has(tool)) {
      if (tool === "apollo_read_chat" && normalize(args.roomId) === normalize(p.roomId)) this.readCurrent = true;
      return undefined;
    }
    if (tool === "apollo_mark_chat_read") {
      return normalize(args.roomId) === normalize(p.roomId) ? undefined : "blocked: only mark the current DM read.";
    }
    if (!this.readCurrent) return "blocked: read the current DM with apollo_read_chat first.";

    let cost = 1;
    let targets: string[] = [];
    if (MESSAGES.has(tool)) {
      if (typeof args.roomId === "string" && args.roomId.trim()) {
        targets = [this.room(args.roomId)];
      } else if (tool === "apollo_send_message" && typeof args.userId === "string" && args.userId.trim()) {
        targets = [this.user(args.userId)];
      } else if (tool === "apollo_send_message" && typeof args.username === "string" && args.username.trim()) {
        const username = normalize(args.username).replace(/^@/, "");
        if (p.peerUsername && username === normalize(p.peerUsername).replace(/^@/, "")) {
          targets = [this.current()];
        } else if (Object.hasOwn(p.users, username)) {
          targets = [this.user(p.users[username])];
        } else {
          targets = [`username:${username}`];
        }
      } else {
        return "blocked: an Apollo message needs a roomId, userId or username.";
      }
      if (targets[0] === "group") return "blocked: don't send messages to Apollo groups from a DM turn.";
      if (Array.isArray(args.mentions) && args.mentions.length > p.maxActions) {
        return "blocked: too many mentions. Don't notify lots of people.";
      }
      if (targets[0] === this.current()) {
        if (this.replied) return "blocked: you already sent your one reply to this DM. Stop sending.";
        this.replied = true;
        return undefined;
      }
    } else if (DISTRIBUTE.has(tool) || tool === "apollo_create_group" || tool === "apollo_create_story" ||
               tool === "apollo_create_event" || tool === "apollo_rsvp_event") {
      const key = DISTRIBUTE.has(tool) ? "userIds" : tool === "apollo_create_group" ? "members" :
        tool === "apollo_create_story" ? "notifyTags" : "invitees";
      const list = strings(args[key]);
      if (list === null) return `blocked: ${key} must be a list of user ids.`;
      targets = list.map((id) => this.user(id));
      cost = Math.max(1, targets.length);
      if (DISTRIBUTE.has(tool) && targets.length === 0) return "blocked: choose a recipient.";
    }

    if (this.rateLimited) return `blocked: the Apollo MCP is rate limited. ${RATE_NOTE}`;
    if (this.actions + cost > p.maxActions) {
      return `blocked: this turn allows at most ${p.maxActions} Apollo actions (counting each recipient), besides one reply to the person who asked. Stop and tell them.`;
    }

    const isDelivery = MESSAGES.has(tool) || DISTRIBUTE.has(tool);
    let fingerprint = "";
    if (MESSAGES.has(tool)) {
      const content = normalizeText(args.text);
      if (content) fingerprint = `text:${content}`;
    } else if (DISTRIBUTE.has(tool)) {
      fingerprint = `story:${normalize(args.storyId)}`;
    }
    if (isDelivery && fingerprint) {
      const unique = new Set(targets);
      const previous = this.sentTexts.get(fingerprint);
      if (unique.size > 1 || (previous !== undefined && !unique.has(previous))) {
        return "blocked: don't send the same message or story to multiple people. Tell the requester you won't spam people.";
      }
    }
    if (isDelivery && fingerprint) this.sentTexts.set(fingerprint, targets[0]);
    this.actions += cost;
    return undefined;
  }

  /** Record a rate-limit error. Successful reads may quote user text, so only errors count. */
  observe(event: { toolName: string; content?: unknown; structuredContent?: unknown; isError?: boolean }): string | undefined {
    if (!this.policy || !this.names.has(event.toolName)) return undefined;
    const structured = event.structuredContent as any;
    let message = "";
    const blocks = (value: unknown): string => Array.isArray(value)
      ? value.map((b) => b && typeof b.text === "string" ? b.text : "").join("\n") : "";
    if (event.isError || structured?.isError) {
      message = blocks(event.content) + "\n" + blocks(structured?.content);
    } else {
      // Some servers return a limit as a top-level error field without isError.
      for (const block of blocks(event.content).split("\n")) {
        try {
          const data = JSON.parse(block);
          if (data && typeof data === "object") {
            if (typeof data.error === "string") message += data.error;
          }
        } catch { /* Multi-line JSON is inspected below. */ }
      }
      try {
        const data = JSON.parse(blocks(event.content));
        if (data && typeof data.error === "string") message += data.error;
      } catch { /* Not JSON. */ }
    }
    if (!/rate[\s_-]*limit/i.test(message)) return undefined;
    this.rateLimited = true;
    return RATE_NOTE;
  }
}
