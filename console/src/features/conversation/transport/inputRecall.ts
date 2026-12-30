import { request } from "../../../api/request";
import type { ChatUserMessagePage } from "../../../api/types/chat";
import { InputMessageRecall } from "../../../pages/Chat/inputMessageRecall";
import { getHistoryContentFragment } from "../domain/historyFragments";
import type { ConversationRef, HistoryRecord } from "../domain/history";

/** Read complete user inputs using canonical identity and explicit agent scope. */
export function createInputRecall(
  scope: ConversationRef,
  signal: AbortSignal,
  records: readonly HistoryRecord[] = [],
) {
  const path = `/chats/${encodeURIComponent(scope.chatId)}/user-messages`;
  const options = { signal, headers: { "X-Agent-Id": scope.agentId } };
  const fallback = records
    .filter(
      (record) =>
        record.scope.agentId === scope.agentId &&
        record.scope.chatId === scope.chatId &&
        record.message.role === "user" &&
        !getHistoryContentFragment(record.message),
    )
    .map((record) => {
      const content = record.message.content;
      if (typeof content === "string") return content;
      return (Array.isArray(content) ? content : [])
        .flatMap((block) => {
          if (typeof block === "string") return [block];
          return block &&
            typeof block === "object" &&
            block.type === "text" &&
            typeof block.text === "string"
            ? [block.text]
            : [];
        })
        .join("\n");
    })
    .filter((text) => text.trim());
  return new InputMessageRecall(
    async (before) => {
      signal.throwIfAborted();
      const query = new URLSearchParams({
        limit: "50",
        include_app_owned: "false",
      });
      if (before) query.set("before", before);
      const page = await request<ChatUserMessagePage>(
        `${path}?${query}`,
        options,
      );
      signal.throwIfAborted();
      if (
        !Array.isArray(page?.items) ||
        page.items.some(
          (item) =>
            typeof item?.message_id !== "string" || !item.message_id.trim(),
        ) ||
        (page.has_more &&
          (typeof page.next_before !== "string" ||
            !page.next_before.trim() ||
            page.next_before === before))
      )
        throw new Error("Invalid input history index");
      return {
        items: page.items.map((item) => ({
          messageId: item.message_id,
          clientMessageId: item.client_message_id,
          preview: item.preview,
          createdAt: item.created_at,
          anchor: item.anchor,
        })),
        before: page.has_more ? page.next_before ?? undefined : undefined,
      };
    },
    async (id) => {
      signal.throwIfAborted();
      const result = await request<{ text: string }>(
        `${path}/${encodeURIComponent(id)}`,
        options,
      );
      signal.throwIfAborted();
      // Reject before the shared reader caches the value and moves its cursor.
      if (typeof result?.text !== "string")
        throw new Error("Invalid input history text");
      return result.text;
    },
    fallback,
  );
}
