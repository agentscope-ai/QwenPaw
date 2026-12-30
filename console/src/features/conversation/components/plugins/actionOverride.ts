import {
  chatExtensions,
  type ChatListSnapshot,
} from "../../../../plugins/registry/chatExtensions";
import type { ChatActionTarget } from "../../../../plugins/registry/types";
import type { ConversationRow } from "../../domain/conversationRows";

export function actionOverride(
  lists: ChatListSnapshot,
  kind: ConversationRow["kind"],
  target: ChatActionTarget,
) {
  return [...lists["action.overrides"]]
    .reverse()
    .find(
      ({ item }) =>
        item.kind === kind &&
        ("builtin" in target
          ? "builtin" in item.target && item.target.builtin === target.builtin
          : "pluginId" in item.target &&
            item.target.pluginId === target.pluginId &&
            item.target.id === target.id),
    );
}

// Capture-phase handlers can replace an action before React updates its button.
// A failed renderer may still be the current override while showing the fallback.
export function isActionCurrent(
  lists: ChatListSnapshot,
  kind: ConversationRow["kind"],
  target: ChatActionTarget,
) {
  const live = chatExtensions.getListSnapshot();
  return (
    live === lists ||
    actionOverride(live, kind, target) === actionOverride(lists, kind, target)
  );
}
