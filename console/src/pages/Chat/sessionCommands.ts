import { chatApi } from "@/api/modules/chat";
import {
  useMessageQueueStore,
  withQueueControlLock,
  type QueueItem,
} from "@/stores/messageQueueStore";
import { restoreHostQueue } from "./chatRunLifecycle";

export const sessionCommands = [
  "stop",
  "cancel",
  "queue",
  "steer",
  "sendnow",
] as const;

export function localWaitingIds(key: string) {
  return new Set(
    waitingItems(key)
      .filter((item) => !item.hostInput)
      .map((item) => item.id),
  );
}

export function waitingItems(key: string): QueueItem[] {
  return useMessageQueueStore
    .getState()
    .getDispatchQueue(key)
    .filter((item) =>
      item.hostInput
        ? item.hostInput === "pending" || item.hostInput === "paused"
        : item.status === "pending" || item.status === "failed",
    );
}

// Only an explicit list needs numbers. The host allocates them for both
// queues, while browser-only content stays in the browser.
export function listWaitingItems(
  key: string,
  chatId: string,
  agentId: string,
  restore: boolean,
  signal: AbortSignal,
) {
  return withQueueControlLock(key, async () => {
    const store = useMessageQueueStore.getState();
    store.loadFromStorage(key);
    if (restore) await restoreHostQueue(chatId, agentId, key, signal);
    const ids = waitingItems(key)
      .filter((item) => !item.queueLabel)
      .map((item) => item.clientMessageId ?? item.id);
    if (ids.length && !signal.aborted) {
      store.setQueueLabels(
        key,
        await chatApi.queueLabels(chatId, agentId, ids),
      );
    }
    return waitingItems(key).filter((item) => item.queueLabel);
  });
}
