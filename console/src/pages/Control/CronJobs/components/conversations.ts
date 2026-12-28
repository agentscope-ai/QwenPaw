import type {
  ChatSpec,
  CronDispatchTargetItem,
  CronJobDispatch,
} from "@/api/types";

export type Conversation = Pick<
  ChatSpec,
  "id" | "name" | "user_id" | "session_id" | "channel" | "archived"
>;

function targetKey({ channel, user_id, session_id }: CronDispatchTargetItem) {
  return JSON.stringify([channel, user_id, session_id]);
}

export function deliveryRoutes(
  items: CronDispatchTargetItem[],
  chats: Conversation[],
  saved?: CronJobDispatch,
) {
  const active = chats.filter((chat) => !chat.archived);
  const archived = new Set(
    chats.filter((chat) => chat.archived).map(targetKey),
  );
  // Multiple chat records can share one delivery route.
  for (const chat of active) archived.delete(targetKey(chat));
  const available = items.filter((item) => !archived.has(targetKey(item)));
  const original =
    saved?.channel && saved.target
      ? {
          channel: saved.channel,
          user_id: saved.target.user_id,
          session_id: saved.target.session_id,
        }
      : undefined;
  const retained =
    original && archived.has(targetKey(original)) ? original : undefined;
  return { active, available, retained };
}

// Only dispatchable routes are selectable. A chat UUID is never a session ID.
export function conversationOptions(
  items: CronDispatchTargetItem[],
  chats: Conversation[],
  channel: string | undefined,
) {
  const byRoute = new Map<string, Conversation[]>();
  for (const chat of chats) {
    if (chat.channel !== channel) continue;
    const key = targetKey(chat);
    const group = byRoute.get(key) ?? [];
    group.push(chat);
    byRoute.set(key, group);
  }
  const counts = new Map<string, number>();
  const rows = items
    .filter((item) => item.channel === channel)
    .map((item) => {
      const value = targetKey(item);
      const group = byRoute.get(value) ?? [];
      const chat = group.length === 1 ? group[0] : undefined;
      const title = chat?.name?.trim() || chat?.id || item.session_id;
      counts.set(title, (counts.get(title) ?? 0) + 1);
      return { item, value, title, chat, group };
    });
  return rows.map(({ item, value, title, chat, group }) => {
    const duplicate = (counts.get(title) ?? 0) > 1;
    const detail =
      chat?.id && chat.id !== title
        ? chat.id
        : item.session_id !== title
        ? item.session_id
        : item.user_id;
    const label = duplicate ? title + " · " + detail : title;
    const search = [
      label,
      item.session_id,
      item.user_id,
      ...group.flatMap((c) => [c.id, c.name]),
    ]
      .join(" ")
      .toLowerCase();
    return { value, label, search, item };
  });
}
