import { Suspense, useCallback, useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Button, message } from "antd";
import { chatApi } from "../../api/modules/chat";
import { conversationActivity } from "../../features/conversation-host/activityGate";
import type { createConversationActivation } from "../../features/conversation/runtime/activation";
import {
  getQueueKey,
  isComposerTextDraft,
  trackQueueHandoff,
  useMessageQueueStore,
  withSendLock,
  type QueueItem,
} from "../../stores/messageQueueStore";
import { lazyWithRetry } from "../../utils/lazyWithRetry";
import { restoreHostQueue, refreshHostInputs } from "../Chat/chatRunLifecycle";
import {
  changeHostInput,
  controlQueue,
  sendHostNow,
  submitQueueItem,
  useQueueDraftActions,
} from "../Chat/queueControls";
import { localWaitingIds } from "../Chat/sessionCommands";

const ChatSenderTabsPanel = lazyWithRetry(
  () => import("../Chat/components/ChatSenderTabsPanel"),
);

type Activation = ReturnType<typeof createConversationActivation>;
interface Props {
  chatId: string;
  agentId: string;
  activation: Activation;
  explicitId?: string;
  automaticId?: string;
  runId?: string;
  busy: boolean;
  attachmentsSupported: boolean;
  restore: (text: string) => boolean;
}

const store = useMessageQueueStore.getState;
export function ConversationQueue({
  chatId,
  agentId,
  activation,
  explicitId,
  automaticId,
  runId,
  busy,
  attachmentsSupported,
  restore,
}: Props) {
  const { t } = useTranslation();
  const key = getQueueKey(agentId, chatId);
  const failed = t("chat.queue.sendFailed");
  const [revision, reload] = useState(0);
  const [readFailed, setReadFailed] = useState(false);
  const tracked = useRef(new Set<string>());
  const sync = useRef(false);
  const mounted = useRef(false);
  const hasItems = useMessageQueueStore((s) => !!s.queues[key]?.length);
  const hasHost = useMessageQueueStore(
    (s) => !!s.queues[key]?.some((item) => item.hostInput),
  );
  useEffect(() => {
    mounted.current = true;
    store().loadFromStorage(key);
    return () => {
      mounted.current = false;
    };
  }, [key]);
  useEffect(() => {
    if (explicitId) tracked.current.add(explicitId);
  }, [explicitId]);
  useEffect(() => {
    if (automaticId) tracked.current.add(automaticId);
  }, [automaticId]);
  useEffect(() => {
    const abort = new AbortController();
    const { signal } = abort;
    let reading = false;
    let timer: number | undefined;
    const refresh = async () => {
      if (reading || document.hidden || signal.aborted) return;
      reading = true;
      window.clearTimeout(timer);
      try {
        const before = store()
          .getQueue(key)
          .filter((item) => item.hostInput);
        const rows = await restoreHostQueue(chatId, agentId, key, signal);
        if (signal.aborted) return;
        const ids = new Set(rows.map((row) => row.input_id));
        for (const id of tracked.current) if (!ids.has(id)) sync.current = true;
        tracked.current = ids;
        if (before.length) {
          const receipts = await refreshHostInputs(
            chatId,
            signal,
            agentId,
            key,
            before,
            failed,
          );
          if (signal.aborted) return;
          for (const receipt of receipts.values()) {
            if (["completed", "applied"].includes(receipt.status))
              sync.current = true;
          }
        }
        const run = activation.getSnapshot().conversation?.execution;
        if (
          sync.current &&
          run?.connection === "disconnected" &&
          !run.stopping
        ) {
          sync.current = false;
          void activation.resume();
        }
        setReadFailed(false);
      } catch {
        if (!signal.aborted) setReadFailed(true);
      } finally {
        reading = false;
        if (
          !signal.aborted &&
          (tracked.current.size || sync.current || hasHost || busy)
        )
          timer = window.setTimeout(refresh, 2500);
      }
    };
    void refresh();
    document.addEventListener("visibilitychange", refresh);
    return () => {
      abort.abort();
      window.clearTimeout(timer);
      document.removeEventListener("visibilitychange", refresh);
    };
  }, [
    key,
    chatId,
    agentId,
    activation,
    automaticId,
    explicitId,
    hasHost,
    busy,
    revision,
    failed,
  ]);

  const upload = useCallback(
    async (file: File, owner: string) => {
      try {
        const { url } = await chatApi.uploadFile(file, { agentId: owner });
        return {
          url: chatApi.filePreviewUrl(url),
          type: file.type,
          name: file.name,
        };
      } catch (error) {
        message.error(t("workspace.uploadFailed"));
        throw error;
      }
    },
    [t],
  );
  const drafts = useQueueDraftActions(key, agentId, upload);
  async function operate<T>(fn: () => Promise<T>) {
    const lease = conversationActivity.begin({ chatId, agentId }, "prepare");
    if (!lease) return;
    try {
      return await fn();
    } catch (error) {
      if (mounted.current)
        message.error(error instanceof Error ? error.message : failed);
    } finally {
      lease.release();
      if (mounted.current) reload((value) => value + 1);
    }
  }
  const update = (id: string, discard: boolean) =>
    operate(async () => {
      const item = store()
        .getQueue(key)
        .find((row) => row.id === id);
      if (!item || (item.agentId && item.agentId !== agentId)) return;
      if (item.hostInput) {
        if (!["pending", "paused"].includes(item.hostInput)) return;
        await changeHostInput(key, chatId, agentId, item, discard, failed);
      } else if (item.status !== "sending") {
        if (discard) store().remove(key, id);
        else store().setItemStatus(key, id, "draft");
      }
      const draft = store()
        .getQueue(key)
        .find((row) => row.id === id && row.status === "draft");
      if (!discard && draft && mounted.current) {
        if (isComposerTextDraft(draft) && restore(draft.text))
          store().remove(key, id);
        else return draft;
      }
    });
  const send = (item: QueueItem) =>
    operate(async () => {
      if (item.agentId && item.agentId !== agentId) return;
      if (item.hostInput) {
        await trackQueueHandoff(
          key,
          async () => {
            if (!mounted.current) return;
            const { receipt } = await sendHostNow(
              key,
              chatId,
              agentId,
              item,
              runId ?? "",
              failed,
            );
            if (receipt.disposition === "rejected")
              throw new Error(receipt.reason || failed);
            sync.current = true;
          },
          item.id,
        );
        return;
      }
      await withSendLock(item.clientMessageId ?? item.id, async () => {
        if (!mounted.current) return;
        const fresh = store().enqueue(
          key,
          { ...item, agentId, channel: "console", hostInput: "submitting" },
          item,
        );
        if (!fresh) throw new Error(failed);
        await submitQueueItem(
          key,
          chatId,
          agentId,
          fresh,
          runId,
          "auto",
          failed,
          () => {
            sync.current = true;
          },
        );
      });
    });
  const stopAll = () => {
    const local = localWaitingIds(key);
    void operate(() =>
      trackQueueHandoff(key, async () => {
        if (!mounted.current) return;
        if (busy && !runId) throw new Error(t("chat.steer.statusUnknown"));
        const result = await chatApi.clearChatQueue(
          chatId,
          agentId,
          runId,
          true,
        );
        store().clearWaiting(key, local, new Set(result.cleared_input_ids));
      }),
    );
  };
  return (
    <>
      {readFailed && (
        <div role="alert">
          {t("chat.queue.readFailed")}{" "}
          <Button
            aria-label={t("common.retry") + " · " + t("chat.queue.title")}
            size="small"
            onClick={() => reload((v) => v + 1)}
          >
            {t("common.retry")}
          </Button>
        </div>
      )}
      {hasItems && (
        <Suspense fallback={null}>
          <ChatSenderTabsPanel
            queueSessionId={key}
            onWithdraw={(id) => update(id, false)}
            onDelete={(id) => void update(id, true)}
            onEdit={drafts.handleQueueEdit}
            onReorder={drafts.handleQueueReorder}
            onUploadDraftFiles={
              attachmentsSupported ? drafts.uploadDraftFiles : undefined
            }
            onRemoveDraftFile={drafts.removeDraftFile}
            onSendInput={(item) => void send(item)}
            onClear={() => store().clear(key, true)}
            onStopAll={stopAll}
            onPauseResume={(action) =>
              void operate(async () => {
                const receipt = await controlQueue(
                  key,
                  chatId,
                  agentId,
                  action,
                  failed,
                  () => mounted.current,
                );
                if (receipt) sync.current = true;
              })
            }
          />
        </Suspense>
      )}
    </>
  );
}
