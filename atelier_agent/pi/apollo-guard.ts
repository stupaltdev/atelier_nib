// Stops Nib from mass messaging people on Apollo Social. The prompt asks nicely, this enforces it:
// one turn can only message one chat, a few times at most.
const SEND_TOOL_RE = /(?:^|__)apollo_send_/;
export const MAX_SENDS_PER_TURN = 3;
// The Apollo watcher's automatic turns (APOLLO_TURN_SLOT in cog.py) get exactly one reply.
const WATCHER_SLOT = "apollo";

export class ApolloSendGuard {
  private chat: string | null = null;
  private sends = 0;
  private limit = MAX_SENDS_PER_TURN;

  startTurn(turnSlot: string): void {
    this.chat = null;
    this.sends = 0;
    this.limit = turnSlot === WATCHER_SLOT ? 1 : MAX_SENDS_PER_TURN;
  }

  /** The reason to block this tool call, or undefined to let it through. Failed sends count too. */
  check(toolName: string, input: unknown): string | undefined {
    if (!SEND_TOOL_RE.test(toolName)) return undefined;
    const roomId = (input as { roomId?: unknown } | null | undefined)?.roomId;
    if (typeof roomId !== "string" || !roomId) return "blocked: an Apollo message needs a roomId.";
    if (this.chat !== null && this.chat !== roomId) {
      return "blocked: you can only message one Apollo chat per turn, no mass messaging. Don't try to get around this, tell them you won't spam people.";
    }
    if (this.sends >= this.limit) {
      return `blocked: you already sent ${this.limit} Apollo message${this.limit === 1 ? "" : "s"} this turn. Stop sending.`;
    }
    this.chat = roomId;
    this.sends++;
    return undefined;
  }
}
