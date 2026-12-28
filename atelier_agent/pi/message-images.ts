import type { DatabaseSync } from "node:sqlite";

// Images from recent public messages. The bot fills message_images and drops the oldest per channel (store.py).
interface ImageRow {
  filename: string;
  mime: string;
  data: Uint8Array;
}

interface RecentImageRow {
  message_id: string;
  author_id: string;
  author_name: string;
  content: string;
  created_at: number;
  images: number;
}

export function parseMessageId(raw: string): bigint | null {
  const match = /^\[?(?:msg:)?(\d{1,19})\]?$/.exec(raw.trim());
  return match ? BigInt(match[1]) : null;
}

export function hasImages(db: DatabaseSync, guildId: bigint, messageId: bigint): boolean {
  return db.prepare("SELECT 1 FROM message_images WHERE message_id = ? AND guild_id = ? LIMIT 1").get(messageId, guildId) !== undefined;
}

export function loadImages(db: DatabaseSync, guildId: bigint, messageId: bigint): ImageRow[] {
  return db
    .prepare("SELECT filename, mime, data FROM message_images WHERE message_id = ? AND guild_id = ? ORDER BY attachment_id")
    .all(messageId, guildId) as unknown as ImageRow[];
}

export function listRecentImages(db: DatabaseSync, guildId: bigint, channelId: bigint): string {
  const rows = db
    .prepare(
      `SELECT CAST(m.id AS TEXT) AS message_id, CAST(m.author_id AS TEXT) AS author_id,
              COALESCE(p.display_name, m.author_name) AS author_name, m.content, m.created_at, count(*) AS images
       FROM message_images i JOIN messages m ON m.id = i.message_id
       LEFT JOIN user_profiles p ON p.user_id = m.author_id
       WHERE i.channel_id = ? AND i.guild_id = ? GROUP BY m.id ORDER BY m.id DESC`,
    )
    .all(channelId, guildId) as unknown as RecentImageRow[];
  if (rows.length === 0) return "no saved images in this channel";
  const lines = rows.map((r) => {
    const when = new Date(r.created_at * 1000).toISOString().slice(0, 16).replace("T", " ");
    const count = `${r.images} image${r.images === 1 ? "" : "s"}`;
    return `[${when} UTC] ${r.author_name} (id:${r.author_id}) [msg:${r.message_id}] ${count}: ${r.content.slice(0, 200)}`;
  });
  return `saved images in this channel, newest first. call view_image again with a message_id to look:\n${lines.join("\n")}`;
}
