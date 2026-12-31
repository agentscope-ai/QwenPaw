import { withPendingSessionSettings } from "@/features/session-settings/pendingSessionSettings";
import { setPendingThinking } from "@/features/thinking/sessionThinkingApi";
import { buildAuthHeaders } from "../../api/authHeaders";
import { getApiUrl } from "../../api/config";
import { ApiError } from "../../api/request";
import { setPendingProjectDirectory } from "../../features/project-directory/pendingProjectDirectory";
import { notifyProjectDirectoryChanged } from "../../features/project-directory/projectDirectoryChangeEvent";
import i18n from "../../i18n";
import {
  isDraftQueueKey,
  STORAGE_PREFIX,
  type QueueItem,
  useMessageQueueStore,
  withBackgroundSendLock,
} from "../../stores/messageQueueStore";
import { DEFAULT_AGENT_ID } from "../../utils/agentDisplayName";
import { QWENPAW_CLIENT_MESSAGE_ID_KEY } from "../../utils/clientMessageId";
import {
  clearBackgroundAbortIfCurrent,
  hasBackgroundQueue,
  setBackgroundAbort,
  stopBackgroundQueue,
} from "./backgroundQueueRegistry";
import {
  applyChatPayloadTransforms,
  bindChatSubmission,
  queuedBizParams,
  queuedContent,
  chatRequestOptions,
  DEFAULT_CHANNEL,
  DEFAULT_USER_ID,
} from "./chatPayload";
import {
  awaitInChatScope,
  recoverSendingQueueHead,
  waitForChatStatusIdle,
  waitForChatIdle,
} from "./chatRunLifecycle";
import { conflictMessage } from "./harnessAdmission";
import sessionApi from "./sessionApi";

/** Send queued inputs while no chat view owns the conversation. */
export async function startBackgroundQueue(
  queueKey: string,
  backendSessionId: string,
  chatId: string,
) {
  stopBackgroundQueue(queueKey);
  const store = useMessageQueueStore.getState();
  if (!store.getDispatchQueue(queueKey).length) return;

  const controller = new AbortController();
  const { signal } = controller;
  setBackgroundAbort(queueKey, controller);
  const errorMessage = i18n.t("chat.queue.sendFailed");

  try {
    // Let the departing view release its ownership lock before we try it.
    await new Promise<void>((resolve) => setTimeout(resolve, 0));
    while (!signal.aborted) {
      const keepSending = await withBackgroundSendLock(
        queueKey,
        async () => {
          const [head] = store.getDispatchQueue(queueKey);
          if (
            !head ||
            ["paused", "error"].includes(store.getRunState(queueKey))
          )
            return false;
          if (head.hostInput === "paused" && !head.resumeRequested)
            return false;
          if (!["pending", "sending"].includes(head.status)) return false;

          const agentId = head.agentId || DEFAULT_AGENT_ID;
          try {
            if (head.status === "sending") {
              await recoverSendingQueueHead(
                chatId,
                signal,
                agentId,
                queueKey,
                errorMessage,
              );
              return true;
            }
            const idle = head.retryCount
              ? await waitForChatIdle(chatId, signal, agentId, queueKey)
              : await waitForChatStatusIdle(chatId, signal, agentId);
            if (!idle) return false;
          } catch (error) {
            if (
              !signal.aborted &&
              !["paused", "error"].includes(store.getRunState(queueKey))
            ) {
              store.setItemStatus(
                queueKey,
                head.id,
                "failed",
                error instanceof Error ? error.message : errorMessage,
              );
            }
            return false;
          }

          if (signal.aborted) return false;
          const item = store.claimLocalInput(queueKey, head.id);
          if (!item) {
            const [current] = store.getDispatchQueue(queueKey);
            return !!current && current.id !== head.id;
          }
          return sendBackgroundInput(
            item,
            queueKey,
            backendSessionId,
            chatId,
            signal,
          );
        },
        signal,
      );
      if (!keepSending) break;
    }
  } finally {
    clearBackgroundAbortIfCurrent(queueKey, controller);
  }
}

async function sendBackgroundInput(
  item: QueueItem,
  queueKey: string,
  backendSessionId: string,
  chatId: string,
  signal: AbortSignal,
) {
  const store = useMessageQueueStore.getState();
  const inputId = item.clientMessageId ?? item.id;
  const sessionId = item.backendSessionId || backendSessionId;
  const agentId = item.agentId || DEFAULT_AGENT_ID;
  // A queued message runs as its chat is set when its turn comes, not as
  // the page showed the chat when the message was written.
  const context = { ...item.requestContext, follows_chat_selection: true };
  let accepted = false;
  let conflict: string | undefined;
  try {
    const pendingRequest = withPendingSessionSettings(
      applyChatPayloadTransforms(
        {
          ...chatRequestOptions(context, queuedBizParams(item)),
          input: [
            {
              role: "user",
              metadata: { [QWENPAW_CLIENT_MESSAGE_ID_KEY]: inputId },
              content: queuedContent(item),
            },
          ],
          session_id: sessionId,
          user_id: item.userId || DEFAULT_USER_ID,
          channel: item.channel || DEFAULT_CHANNEL,
          stream: true,
        },
        agentId,
        inputId,
        undefined,
        context,
      ),
      agentId,
      queueKey,
    );
    // The request can be accepted after this view releases its local wait.
    const response = fetch(getApiUrl("/console/chat"), {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        ...buildAuthHeaders(),
        "X-Agent-Id": agentId,
      },
      body: JSON.stringify(
        bindChatSubmission(
          pendingRequest.requestBody,
          sessionId,
          chatId,
          item.privateReplyId,
          item.text,
        ),
      ),
    });
    void response.then(
      (res) => {
        if (signal.aborted) void res.body?.cancel().catch(() => {});
      },
      () => {},
    );
    const res = await awaitInChatScope(response, signal);
    if (signal.aborted) {
      void res.body?.cancel().catch(() => {});
      return false;
    }
    if (res.ok) {
      accepted = true;
      setPendingThinking(agentId, queueKey, null);
      if (pendingRequest.projectDir) {
        setPendingProjectDirectory(agentId, queueKey, null);
        notifyProjectDirectoryChanged(
          { kind: "session", agentId, sessionId: queueKey },
          { preserveTabs: true },
        );
      }
      await drainResponse(res.body, signal);
    } else if (res.status === 409) {
      conflict = conflictMessage(new ApiError(409, await res.text()));
    }
  } catch {
    // An accepted input belongs to the host even if its subscription breaks.
  }

  if (accepted) {
    store.remove(queueKey, item.id);
    return !signal.aborted;
  }
  // A view change before headers leaves an unknown receipt for history reconciliation.
  if (!signal.aborted)
    store.setItemStatus(
      queueKey,
      item.id,
      "failed",
      conflict ?? i18n.t("chat.queue.sendFailed"),
    );
  return false;
}

/** Drain the SSE subscriber until ownership ends. The host owns the run. */
async function drainResponse(body: Response["body"], signal: AbortSignal) {
  if (!body) return;
  const reader = body.getReader();
  const cancel = () => {
    // A stalled cancel hook must not keep the browser's send locks held.
    void reader.cancel().catch(() => {});
  };
  signal.addEventListener("abort", cancel, { once: true });
  try {
    if (signal.aborted) cancel();
    while (!signal.aborted) {
      const { done } = await awaitInChatScope(reader.read(), signal);
      if (done) break;
    }
  } finally {
    signal.removeEventListener("abort", cancel);
    reader.releaseLock();
  }
}

/** Start background senders for saved queues outside the foreground view. */
export function startAllBackgroundQueues(foregroundQueueKey: string) {
  const store = useMessageQueueStore.getState();
  for (let i = 0; i < localStorage.length; i++) {
    const storageKey = localStorage.key(i);
    if (!storageKey?.startsWith(STORAGE_PREFIX)) continue;
    const queueKey = storageKey.slice(STORAGE_PREFIX.length);
    if (
      queueKey === foregroundQueueKey ||
      isDraftQueueKey(queueKey) ||
      hasBackgroundQueue(queueKey)
    )
      continue;

    store.loadFromStorage(queueKey);
    const [head] = store.getDispatchQueue(queueKey);
    if (
      !head ||
      !["pending", "sending"].includes(head.status) ||
      ["paused", "error"].includes(store.getRunState(queueKey))
    )
      continue;

    // The queued input carries its runtime identity across Agent switches.
    const backendSessionId =
      head.backendSessionId || sessionApi.getBackendSessionId(queueKey);
    const chatId = sessionApi.getRealIdForSession(queueKey) || queueKey;
    void startBackgroundQueue(queueKey, backendSessionId, chatId);
  }
}
