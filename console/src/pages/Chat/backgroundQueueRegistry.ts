import { useMessageQueueStore } from "../../stores/messageQueueStore";

/** Active background senders indexed by queue key. */
const activeSenders = new Map<string, AbortController>();

/** Stop the sender for one queue, or all senders when no key is given. */
export function stopBackgroundQueue(queueKey?: string): void {
  if (queueKey) {
    activeSenders.get(queueKey)?.abort();
    activeSenders.delete(queueKey);
    return;
  }
  for (const controller of activeSenders.values()) {
    controller.abort();
  }
  activeSenders.clear();
}

export function setBackgroundAbort(
  queueKey: string,
  controller: AbortController,
): void {
  activeSenders.set(queueKey, controller);
}

/** A finishing sender may only clear its own registration. */
export function clearBackgroundAbortIfCurrent(
  queueKey: string,
  controller: AbortController,
): void {
  if (activeSenders.get(queueKey) === controller)
    activeSenders.delete(queueKey);
}

export function hasBackgroundQueue(queueKey: string): boolean {
  return activeSenders.has(queueKey);
}

/** A deleted chat cannot retain local work that could recreate it. */
export function discardChatQueue(chatId: string) {
  stopBackgroundQueue(chatId);
  useMessageQueueStore.getState().clear(chatId);
}
