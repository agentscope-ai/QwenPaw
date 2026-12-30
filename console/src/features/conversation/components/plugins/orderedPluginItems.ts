import { auditStore } from "../../../../plugins/registry/audit";
import type { ChatListSnapshot } from "../../../../plugins/registry/chatExtensions";

type NodeField = "header.rightHeader" | "sender.prefix";
type SlotField = `${"request" | "response"}.${"prepend" | "append"}`;

// These fields are read before the JSX error boundary. Registry updates
// replace only the changed list, so validate and audit once per snapshot.
function orderedReader<Field extends NodeField | SlotField, Value>(
  read: (item: ChatListSnapshot[Field][number]["item"]) => Value,
) {
  type Entry = ChatListSnapshot[Field][number];
  const cache = new WeakMap<
    readonly Entry[],
    { entry: Entry; order: number; value: Value }[]
  >();
  return (field: Field, entries: readonly Entry[]) => {
    const cached = cache.get(entries);
    if (cached) return cached;
    const items = entries
      .flatMap((entry) => {
        try {
          const order = entry.item.order ?? 100;
          if (!Number.isFinite(order)) throw new TypeError("Invalid order");
          return [{ entry, order, value: read(entry.item) }];
        } catch {
          auditStore.record({
            kind: "chat.error",
            field,
            pluginId: entry.pluginId,
            detail: "Invalid chat item or order",
            timestamp: Date.now(),
          });
          return [];
        }
      })
      .sort((a, b) => a.order - b.order);
    cache.set(entries, items);
    return items;
  };
}

export const orderedNodes = orderedReader<NodeField, React.ReactNode>(
  (item) => item.node,
);
export const orderedSlots = orderedReader<
  SlotField,
  ChatListSnapshot[SlotField][number]["item"]["render"]
>((item) => {
  const render = item.render;
  if (typeof render !== "function") throw new TypeError("Invalid slot");
  return render;
});
