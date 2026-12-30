import type { ToolCallInfo } from "../../../api/modules/toolCalls";
import type { ConversationSession } from "./execution";

export const instanceKey = (id: string, instance: string) =>
  JSON.stringify([id, instance]);
export const taskKey = (info: ToolCallInfo) =>
  info.instance_id
    ? instanceKey(info.tool_call_id, info.instance_id)
    : info.tool_call_id;
const hintKey = (hint: Hint) => instanceKey(hint.id, hint.instance);

const TTL = 60_000;
const LIMIT = 16;
type Hint = { id: string; name: string; instance: string; expires: number };

// A hint is only a lookup key. Never restore state, output or permissions from it.
export function backgroundTaskHints(session: ConversationSession) {
  const key =
    "qwenpaw:background:" +
    JSON.stringify([
      session.agentId,
      session.chatId,
      session.runtimeSessionId,
      session.userId,
      session.channel,
    ]);

  function write(hints: Hint[]) {
    try {
      if (hints.length) sessionStorage.setItem(key, JSON.stringify(hints));
      else sessionStorage.removeItem(key);
    } catch {
      // Storage may be disabled or full. Live tracking remains available.
    }
  }

  function read(): Hint[] {
    try {
      const raw = sessionStorage.getItem(key);
      if (!raw) return [];
      const parsed: unknown = JSON.parse(raw);
      if (!Array.isArray(parsed)) return [];
      const now = Date.now();
      const hints = parsed
        .slice(-LIMIT)
        .filter(
          (h): h is Hint =>
            h &&
            typeof h.id === "string" &&
            h.id &&
            typeof h.name === "string" &&
            h.name &&
            typeof h.instance === "string" &&
            h.instance &&
            Number.isFinite(h.expires) &&
            h.expires > now &&
            h.expires <= now + TTL,
        );
      if (new Set(hints.map(hintKey)).size !== hints.length) {
        write([]);
        return [];
      }
      if (hints.length !== parsed.length) write(hints);
      return hints;
    } catch {
      return [];
    }
  }

  function forget(id: string) {
    const hints = read();
    if (hints.some((h) => hintKey(h) === id))
      write(hints.filter((h) => hintKey(h) !== id));
  }

  function remember(items: ToolCallInfo[]) {
    if (!items.length) return;
    const hints = new Map(read().map((h) => [hintKey(h), h]));
    const expires = Date.now() + TTL;
    for (const item of items) {
      const { tool_call_id: id, tool_name: name, instance_id: instance } = item;
      hints.delete(taskKey(item));
      if (instance && (item.status === "offloaded" || item.offload_reason))
        hints.set(taskKey(item), { id, name, instance, expires });
    }
    write([...hints.values()].slice(-LIMIT));
  }

  return { read, remember, forget };
}
