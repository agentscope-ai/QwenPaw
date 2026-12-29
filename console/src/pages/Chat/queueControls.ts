import { queuedContent } from "./chatPayload";
import { ApiError } from "../../api/request";
import { submittingHostInputs } from "./chatRunLifecycle";
import { useCallback } from "react";
import { chatApi } from "../../api/modules/chat";
import {
  useMessageQueueStore,
  withQueueControlLock,
  withSendLock,
  type QueueItem,
  type QueueAttachment,
} from "../../stores/messageQueueStore";
import {
  applyHostInputReceipt,
  pauseChatQueue,
  resumeChatQueue,
} from "./chatRunLifecycle";

export function useQueueDraftActions(
  queueKey: string,
  selectedAgent: string,
  uploadAttachment: (file: File, agentId: string) => Promise<QueueAttachment>,
) {
  const handleQueueEdit = useCallback(
    (draft: QueueItem, text: string) => {
      useMessageQueueStore
        .getState()
        .editDraft(queueKey, draft.id, (current) =>
          current.text === draft.text ? { text } : undefined,
        );
    },
    [queueKey],
  );

  const handleQueueReorder = useCallback(
    (reordered: QueueItem[]) => {
      useMessageQueueStore.getState().reorder(queueKey, reordered);
    },
    [queueKey],
  );

  const uploadDraftFiles = useCallback(
    async (id: string, files: File[]) => {
      const store = useMessageQueueStore.getState();
      const draft = store
        .getQueue(queueKey)
        .find((item) => item.id === id && item.status === "draft");
      if (!draft) return;
      // A concurrent Send sees the draft before or after this selection, never half of it.
      await withSendLock(
        draft.clientMessageId ?? id,
        async () => {
          const uploaded: QueueAttachment[] = [];
          for (const file of files) {
            store.loadFromStorage(queueKey);
            if (
              !store
                .getQueue(queueKey)
                .some((entry) => entry.id === id && entry.status === "draft")
            )
              return;
            try {
              uploaded.push(
                await uploadAttachment(file, draft.agentId || selectedAgent),
              );
            } catch {
              // uploadAttachment reports this file's error. The remaining files still belong to the draft.
            }
          }
          if (uploaded.length)
            store.editDraft(queueKey, id, (current) => ({
              attachments: [...(current.attachments ?? []), ...uploaded],
            }));
        },
        { ifAvailable: false },
      );
    },
    [queueKey, selectedAgent, uploadAttachment],
  );

  const removeDraftFile = useCallback(
    (id: string, file: QueueAttachment) => {
      useMessageQueueStore
        .getState()
        .editDraft(queueKey, id, ({ attachments = [] }) => {
          const index = attachments.findIndex(
            (entry) => entry.url === file.url && entry.name === file.name,
          );
          if (index < 0) return;
          return { attachments: attachments.filter((_, i) => i !== index) };
        });
    },
    [queueKey],
  );

  return {
    handleQueueEdit,
    handleQueueReorder,
    uploadDraftFiles,
    removeDraftFile,
  };
}

export async function changeHostInput(
  queueKey: string,
  backendChatId: string,
  selectedAgent: string,
  item: QueueItem,
  discard: boolean,
  errorMessage: string,
) {
  const id = item.id;
  const remove = discard ? chatApi.deleteChatInput : chatApi.withdrawChatInput;
  const receipt = await remove(
    backendChatId,
    item.clientMessageId ?? id,
    item.agentId || selectedAgent,
  );
  applyHostInputReceipt(queueKey, id, receipt, errorMessage);
}
export async function sendHostNow(
  queueKey: string,
  backendChatId: string,
  selectedAgent: string,
  item: QueueItem,
  target: string,
  errorMessage: string,
) {
  const store = useMessageQueueStore.getState();
  const inputId = item.clientMessageId ?? item.id;
  const receipt = await chatApi.resumeChatQueue(
    backendChatId,
    inputId,
    item.agentId || selectedAgent,
    "input",
    undefined,
    target,
  );
  const started =
    receipt.disposition === "started" &&
    (receipt.status === "claimed" || receipt.status === "completed");
  if (started) {
    if (store.getDispatchQueue(queueKey).some((entry) => entry.id !== item.id))
      store.setRunState(queueKey, "paused");
    store.remove(queueKey, item.id);
  } else {
    applyHostInputReceipt(queueKey, item.id, receipt, errorMessage);
  }

  return { receipt, started };
}
export async function controlQueue(
  queueKey: string,
  backendChatId: string | undefined,
  selectedAgent: string,
  action: "pause" | "resume",
  errorMessage: string,
  current: () => boolean,
) {
  const visible = useMessageQueueStore.getState().getDispatchQueue(queueKey);
  return withQueueControlLock(queueKey, async () => {
    if (!current()) return;
    if (action === "pause") {
      await pauseChatQueue(queueKey, backendChatId, selectedAgent);
      return;
    }
    return resumeChatQueue(
      queueKey,
      backendChatId,
      selectedAgent,
      errorMessage,
      visible,
    );
  });
}

export async function submitQueueItem(
  queueKey: string,
  chatId: string,
  selectedAgent: string,
  item: QueueItem,
  duringRunId: string | undefined,
  intent: "auto" | "follow_up" | "steer" | "interrupt",
  errorMessage: string,
  accepted: () => void,
) {
  const store = useMessageQueueStore.getState();
  const inputId = item.clientMessageId ?? item.id;
  const agentId = item.agentId || selectedAgent;
  const approvalLevel = item.requestContext?.approval_level;
  submittingHostInputs.add(item.id);
  // Another tab can read this shared row before the POST reaches the host.
  try {
    await withSendLock(
      inputId,
      async () => {
        try {
          const receipt = await chatApi.submitChatInput(
            chatId,
            inputId,
            queuedContent(item),
            agentId,
            {
              intent,
              approvalLevel:
                typeof approvalLevel === "string" ? approvalLevel : undefined,
              duringRunId,
            },
          );
          if (receipt.disposition !== "rejected") accepted();
          applyHostInputReceipt(queueKey, item.id, receipt, errorMessage);
        } catch (error) {
          // If the response was lost, look up this same input before allowing a retry.
          if (error instanceof ApiError && error.status < 500) {
            store.setItemStatus(queueKey, item.id, "failed", error.message);
          }
        }
      },
      { ifAvailable: false },
    );
  } finally {
    submittingHostInputs.delete(item.id);
  }
}
