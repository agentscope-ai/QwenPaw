import { ApiError, request } from "../../api/request";
import { chatApi, type InputReceipt } from "../../api/modules/chat";
import {
  useMessageQueueStore,
  withQueueControlLock,
  withSendLock,
  type QueueItem,
} from "../../stores/messageQueueStore";
import {
  historyClientMessageId,
  historyTurnState,
} from "../../features/conversation/domain/history";
import { toDisplayUrl } from "./utils";
import type { ChatHistory } from "../../api/types/chat";
import type { IAgentScopeRuntimeWebUIRunHandle } from "@agentscope-ai/chat";

/** A disconnected SDK Run intentionally remains non-terminal. Queue locks
 * belong to the mounted Chat scope, so they must not await that Run forever. */
export async function awaitQueueAcceptance(
  execution: Promise<IAgentScopeRuntimeWebUIRunHandle>,
  signal: AbortSignal,
) {
  const run = await awaitInChatScope(execution, signal);
  const session = await awaitInChatScope(run.session, signal);
  if (!session.resolved) {
    throw session.error || new Error("SDK chat session is not ready");
  }
  return awaitInChatScope(run.accepted, signal);
}

/** Release a view's send lock when it leaves; the backend run stays attached
 * to its Chat and is reconciled through history when that Chat is reopened. */
export function awaitInChatScope<T>(
  promise: Promise<T>,
  signal: AbortSignal,
): Promise<T> {
  return new Promise((resolve, reject) => {
    const onAbort = () => {
      signal.removeEventListener("abort", onAbort);
      reject(new DOMException("Chat changed", "AbortError"));
    };
    signal.addEventListener("abort", onAbort, { once: true });
    if (signal.aborted) onAbort();
    promise.then(
      (value) => {
        signal.removeEventListener("abort", onAbort);
        if (signal.aborted) onAbort();
        else resolve(value);
      },
      (error) => {
        signal.removeEventListener("abort", onAbort);
        if (signal.aborted) onAbort();
        else reject(error);
      },
    );
  });
}

function waitForPoll(signal: AbortSignal): Promise<void> {
  return new Promise((resolve) => {
    const finish = () => {
      clearTimeout(timer);
      signal.removeEventListener("abort", finish);
      resolve();
    };
    const timer = setTimeout(finish, 1000);
    signal.addEventListener("abort", finish, { once: true });
    if (signal.aborted) finish();
  });
}

export function applyHostInputReceipt(
  queueKey: string,
  itemId: string,
  receipt: InputReceipt,
  errorMessage: string,
) {
  const store = useMessageQueueStore.getState();
  const item = store.getQueue(queueKey).find((entry) => entry.id === itemId);
  if (!item?.hostInput) return;
  if (["completed", "applied", "deleted"].includes(receipt.status)) {
    store.remove(queueKey, itemId);
  } else if (receipt.status === "paused") {
    if (item.hostInput !== "paused")
      store.setItemStatus(queueKey, itemId, "sending", undefined, "paused");
  } else if (receipt.status === "withdrawn") {
    store.setItemStatus(queueKey, itemId, "draft");
  } else if (receipt.status === "pending" || receipt.status === "claimed") {
    const phase =
      receipt.status === "claimed" ||
      receipt.disposition === "started" ||
      item.hostInput === "claimed"
        ? "claimed"
        : "pending";
    if (item.hostInput !== phase) {
      store.setItemStatus(queueKey, itemId, "sending", undefined, phase);
    }
  } else {
    const message = receipt.reason || errorMessage;
    const unstarted =
      receipt.status === "unconsumed" ||
      (receipt.status === "cancelled" &&
        receipt.reason === "preceding_run_stopped") ||
      (receipt.status === "failed" &&
        (receipt.reason === "previous_stop_failed" ||
          receipt.reason === "start_failed"));
    store.setItemStatus(
      queueKey,
      itemId,
      "failed",
      unstarted && item.clientMessageId
        ? { message, unstartedInputId: item.clientMessageId }
        : message,
    );
  }
}

/** Recover accepted inputs missing from local storage. Receipts continue to
 * track known rows, including those already claimed or settled. */
export async function restoreHostQueue(
  chatId: string,
  agentId: string,
  queueKey: string,
  signal?: AbortSignal,
) {
  const store = useMessageQueueStore.getState();
  const before = store.getQueue(queueKey);
  const rows = await chatApi.getChatQueue(chatId, agentId, signal);
  if (signal?.aborted || !rows.length) return rows;
  store.restoreHostInputs(
    queueKey,
    before,
    rows.map((row) => ({
      id: "mq-" + row.input_id,
      clientMessageId: row.input_id,
      queueLabel: row.queue_label,
      agentId,
      channel: "console",
      text: row.text,
      attachments: row.attachments.map((file) => ({
        url: toDisplayUrl(file.url),
        type: file.type ?? undefined,
        name: file.name ?? undefined,
      })),
      requestContext: row.approval_level
        ? { approval_level: row.approval_level }
        : undefined,
      hostInput: row.status,
      status: "sending",
      retryCount: 0,
      createdAt: Date.parse(row.received_at),
    })),
  );
  return rows;
}

export const submittingHostInputs = new Set<string>();

/** The receipt registry is transient. Only explicit turn outcomes in the
 * recent history window can settle an input when its receipt is missing. */
async function readTurnOutcomes(
  chatId: string,
  agentId: string,
  signal?: AbortSignal,
) {
  const outcomes = new Map<string, InputReceipt>();
  const chat = await chatApi.getChat(chatId, { agentId, signal });
  for (const message of chat.messages) {
    if (message.role !== "user") continue;
    const id = historyClientMessageId(message);
    const status = historyTurnState(message)?.status;
    if (
      id &&
      (status === "completed" || status === "failed" || status === "cancelled")
    )
      outcomes.set(id, { status, disposition: "started" });
  }
  return outcomes;
}

/** Share one bounded history read per agent across all send locks in a poll. */
export async function refreshHostInputs(
  chatId: string,
  signal: AbortSignal | undefined,
  agentId: string,
  queueKey: string,
  items: QueueItem[],
  errorMessage: string,
) {
  const confirmed = new Map<string, InputReceipt>();
  const groups = new Map<string, QueueItem[]>();
  const reads: Promise<unknown>[] = [];
  const store = useMessageQueueStore.getState();

  const histories = new Map<string, ReturnType<typeof readTurnOutcomes>>();
  async function read(agent: string, group: QueueItem[]) {
    const ids = group.map((item) => item.clientMessageId ?? item.id);
    let receipts: (InputReceipt | null)[];
    try {
      receipts = await chatApi.getInputReceipts(chatId, ids, agent, signal);
    } catch (error) {
      if (!(error instanceof ApiError && error.status === 404)) return;
      receipts = group.map(() => null);
    }
    if (signal?.aborted) return;
    function settle(item: QueueItem, receipt: InputReceipt) {
      const current = store
        .getQueue(queueKey)
        .find((row) => row.id === item.id);
      if (
        signal?.aborted ||
        !current ||
        current.hostInput !== item.hostInput ||
        current.clientMessageId !== item.clientMessageId ||
        current.agentId !== item.agentId
      )
        return;
      applyHostInputReceipt(queueKey, item.id, receipt, errorMessage);
      confirmed.set(item.id, receipt);
    }
    const missing: QueueItem[] = [];
    for (const [index, item] of group.entries()) {
      const receipt = receipts[index];
      if (receipt) settle(item, receipt);
      else if (receipt === null && item.clientMessageId) missing.push(item);
    }
    if (!missing.length) return;
    let history = histories.get(agent);
    if (!history) {
      history = readTurnOutcomes(chatId, agent, signal);
      histories.set(agent, history);
    }
    // A read failure is not a delivery failure. Keep polling the same ID.
    const outcomes = await history.catch(() => undefined);
    for (const item of missing) {
      const receipt = outcomes?.get(item.clientMessageId!);
      if (receipt) settle(item, receipt);
    }
  }

  for (const item of items) {
    if (!item.hostInput || submittingHostInputs.has(item.id)) continue;
    const agent = item.agentId || agentId;
    if (item.hostInput === "submitting") {
      reads.push(
        withSendLock(item.clientMessageId ?? item.id, () =>
          read(agent, [item]),
        ),
      );
    } else {
      const group = groups.get(agent);
      if (group) group.push(item);
      else groups.set(agent, [item]);
    }
  }
  for (const [agent, group] of groups) reads.push(read(agent, group));
  await Promise.all(reads);
  return confirmed;
}

/** A lost response can leave an accepted message looking locally unsent. */
export async function reconcileChatHistory(
  chatId: string,
  signal: AbortSignal,
  agentId: string,
  queueKey: string,
) {
  const chat = await request<ChatHistory>(
    `/chats/${encodeURIComponent(chatId)}`,
    { headers: { "X-Agent-Id": agentId }, signal },
  );
  if (!signal.aborted)
    useMessageQueueStore
      .getState()
      .reconcileHistory(queueKey, agentId, chat.messages || []);
  return chat;
}

/** Only an explicit backend idle state permits a subsequent queued turn. */
export async function waitForChatIdle(
  chatId: string,
  signal: AbortSignal,
  agentId: string,
  queueKey = chatId,
): Promise<boolean> {
  while (!signal.aborted) {
    try {
      const chat = await reconcileChatHistory(
        chatId,
        signal,
        agentId,
        queueKey,
      );
      if (signal.aborted) return false;
      if (chat.status === "idle") return true;
      if (chat.status !== "running") {
        throw new Error("Unable to confirm chat status");
      }
    } catch (error) {
      if (signal.aborted) return false;
      throw error;
    }
    await waitForPoll(signal);
  }
  return false;
}

/** Poll chat activity without reading conversation history. */
export async function waitForChatStatusIdle(
  chatId: string,
  signal: AbortSignal,
  agentId: string,
): Promise<boolean> {
  while (!signal.aborted) {
    try {
      const result = await request<{ status: "idle" | "running" }>(
        `/chats/${encodeURIComponent(chatId)}/status`,
        { headers: { "X-Agent-Id": agentId }, signal },
      );
      if (signal.aborted) return false;
      if (result.status === "idle") return true;
    } catch (error) {
      if (signal.aborted) return false;
      throw error;
    }
    await waitForPoll(signal);
  }
  return false;
}

/** Pause waits for submissions already in flight so the host can park them too. */
export async function pauseChatQueue(
  queueKey: string,
  chatId: string | undefined,
  agentId: string,
) {
  const store = useMessageQueueStore.getState();
  store.loadFromStorage(queueKey);
  const items = store.getDispatchQueue(queueKey);
  if (!items.length) return;
  const hostItems = items.filter((item) => item.hostInput);
  await Promise.all(
    hostItems
      .filter((item) => item.hostInput === "submitting")
      .map((item) =>
        withSendLock(item.clientMessageId ?? item.id, () => {}, {
          ifAvailable: false,
        }),
      ),
  );
  const ids =
    chatId && hostItems.length
      ? await chatApi.pauseChatQueue(chatId, agentId)
      : [];
  store.pauseQueue(queueKey, ids);
}

/** The host can release its own queue in one operation. Mixed queues use the
 * local sender to release each input in the order the user sees. */
export async function resumeChatQueue(
  queueKey: string,
  chatId: string | undefined,
  agentId: string,
  errorMessage: string,
  visible = useMessageQueueStore.getState().getDispatchQueue(queueKey),
) {
  const store = useMessageQueueStore.getState();
  store.loadFromStorage(queueKey);
  let items = store.getDispatchQueue(queueKey);
  let unconfirmed: QueueItem[] = [];
  if (
    chatId &&
    items.length &&
    items.every((item) => item.hostInput && item.hostInput !== "paused")
  ) {
    // Stop parks host inputs immediately. Resume can precede the receipt poll.
    const receipts = await refreshHostInputs(
      chatId,
      undefined,
      agentId,
      queueKey,
      items,
      errorMessage,
    );
    unconfirmed = items.filter((item) => !receipts.has(item.id));
    items = store.getDispatchQueue(queueKey);
  }
  // A peer may have appended work while this tab was taking the queue lock.
  const remaining = new Set(items.map((item) => item.id));
  const expected = visible.filter((item) => remaining.has(item.id));
  if (!items.length || items.some((item, i) => item.id !== expected[i]?.id))
    return;
  const paused = items.filter((item) => item.hostInput === "paused");
  if (
    !paused.length &&
    unconfirmed.some((old) =>
      items.some(
        (item) => item.id === old.id && item.hostInput === old.hostInput,
      ),
    )
  ) {
    throw new Error(errorMessage);
  }
  if (!chatId || !paused.length || items.some((item) => !item.hostInput)) {
    if (items[0].status === "failed")
      store.setItemStatus(queueKey, items[0].id, "pending");
    store.resumeQueue(queueKey);
    return;
  }

  store.setRunState(queueKey, "running");
  return releaseHostInputs(
    chatId,
    agentId,
    queueKey,
    paused,
    "queue",
    errorMessage,
  );
}

async function releaseHostInputs(
  chatId: string,
  agentId: string,
  queueKey: string,
  paused: QueueItem[],
  scope: "queue" | "next",
  errorMessage: string,
  signal?: AbortSignal,
) {
  const store = useMessageQueueStore.getState();
  const head = paused[0];
  const ids = new Set(paused.map((item) => item.id));
  let receipt: InputReceipt;
  try {
    receipt = await chatApi.resumeChatQueue(
      chatId,
      head.clientMessageId ?? head.id,
      agentId,
      scope,
      scope === "queue"
        ? paused.map((item) => item.clientMessageId ?? item.id)
        : undefined,
    );
  } catch (error) {
    if (error instanceof ApiError && error.status === 412) {
      store.setRunState(queueKey, "paused");
      await restoreHostQueue(chatId, agentId, queueKey, signal);
      return;
    }
    // A lost response can leave the whole queue released on the host.
    store.updateResumedHostInputs(queueKey, ids, "unconfirmed");
    const current = store.getQueue(queueKey).filter((item) => ids.has(item.id));
    const receipts = await refreshHostInputs(
      chatId,
      signal,
      agentId,
      queueKey,
      current,
      errorMessage,
    );
    const outstanding = store
      .getQueue(queueKey)
      .filter((item) => ids.has(item.id));
    if (
      outstanding.length &&
      outstanding.every((item) => item.hostInput === "paused")
    ) {
      store.setRunState(queueKey, "paused");
    }
    if (
      outstanding.some(
        (item) => item.hostInput !== "pending" && item.hostInput !== "claimed",
      )
    ) {
      throw error;
    }
    return [...receipts.values()].find((receipt) =>
      ["pending", "claimed", "applied", "completed"].includes(receipt.status),
    );
  }
  store.updateResumedHostInputs(queueKey, ids, "pending");
  if (store.getRunState(queueKey) !== "paused")
    applyHostInputReceipt(queueKey, head.id, receipt, errorMessage);
  return receipt;
}

/** Call only while holding the queue's send lock. A persisted `sending`
 * marker is not a live sender: reconcile its receipt before allowing the
 * queue to continue. Unknown receipt must remain explicitly retryable rather
 * than being silently resent (or blocking the queue forever). */
export async function recoverSendingQueueHead(
  chatId: string,
  signal: AbortSignal,
  agentId: string,
  queueKey: string,
  errorMessage: string,
): Promise<void> {
  const head = useMessageQueueStore.getState().getDispatchQueue(queueKey)[0];
  if (head?.status !== "sending") return;
  if (head.hostInput) {
    const store = useMessageQueueStore.getState();
    if (head.hostInput === "paused" && head.resumeRequested) {
      if (store.handoffs.has(queueKey)) {
        await waitForPoll(signal);
        return;
      }
      await withQueueControlLock(queueKey, async () => {
        store.loadFromStorage(queueKey);
        const current = store.getDispatchQueue(queueKey)[0];
        if (
          signal.aborted ||
          current?.id !== head.id ||
          !current.resumeRequested ||
          ["paused", "error"].includes(store.getRunState(queueKey))
        )
          return;
        try {
          await releaseHostInputs(
            chatId,
            agentId,
            queueKey,
            [current],
            "next",
            errorMessage,
            signal,
          );
        } catch {
          // Receipt polling continues if the connection is still unavailable.
        }
      });
      return;
    }
    await refreshHostInputs(
      chatId,
      signal,
      agentId,
      queueKey,
      [head],
      errorMessage,
    );
    await waitForPoll(signal);
    return;
  }
  try {
    if (!(await waitForChatIdle(chatId, signal, agentId, queueKey))) return;
  } catch (error) {
    if (signal.aborted) return;
    if (error instanceof Error) errorMessage = error.message;
  }
  const store = useMessageQueueStore.getState();
  const current = store.getQueue(queueKey).find((item) => item.id === head.id);
  if (
    !signal.aborted &&
    store.getRunState(queueKey) !== "paused" &&
    current?.status === "sending"
  ) {
    store.setItemStatus(queueKey, head.id, "failed", errorMessage);
  }
}
