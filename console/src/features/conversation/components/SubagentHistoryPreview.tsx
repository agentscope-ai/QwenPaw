import { useTranslation } from "react-i18next";
import { useEffect, useRef, useState } from "react";
import { OsDrawer } from "../../../os/OsOverlay";
import { chatApi } from "../../../api/modules/chat";
import type { ConversationRef } from "../domain/history";
import styles from "./ReadOnlyExecutionContent.module.less";
import { lazyWithRetry } from "../../../utils/lazyWithRetry";
import { ReadOnlyPreview } from "./ReadOnlyPreview";

// Keep the drawer and its Escape handler available while the viewer loads.
const ReadOnlyConversationViewer = lazyWithRetry(
  () =>
    import("./ReadOnlyConversationViewer").then((module) => ({
      default: module.ReadOnlyConversationViewer,
    })),
  "Conversation/ReadOnlyConversationViewer",
);

/** Resolve the selected child chat without adopting it as the active conversation. */
export function SubagentHistoryPreview({
  chatId,
  onClose,
}: {
  chatId: string;
  onClose(): void;
}) {
  const { t } = useTranslation();
  const title = useRef<HTMLSpanElement>(null);
  const [resolved, setResolved] = useState<{
    reference: string;
    target: ConversationRef;
  }>();
  const [error, setError] = useState(false);
  const [revision, setRevision] = useState(0);
  useEffect(() => {
    setResolved(undefined);
    setError(false);
    if (!chatId.trim()) return;
    const controller = new AbortController();
    void chatApi
      .resolveChat(chatId, { signal: controller.signal })
      .then((result) => {
        if (controller.signal.aborted) return;
        // The sidebar passes a persisted ID. This lookup never requests a session alias.
        if (
          result.chat.id !== chatId ||
          (result.chat.source !== undefined &&
            result.chat.source !== "subagent") ||
          typeof result.agent_id !== "string" ||
          !result.agent_id.trim()
        ) {
          setError(true);
          return;
        }
        setResolved({
          reference: chatId,
          target: { agentId: result.agent_id, chatId },
        });
      })
      .catch(() => {
        if (!controller.signal.aborted) setError(true);
      });
    return () => controller.abort();
  }, [chatId, revision]);
  return (
    <OsDrawer
      open
      title={
        <span tabIndex={-1} ref={title} className={styles.previewTitle}>
          {t("conversationViewer.childTitle", "子智能体只读历史")}
        </span>
      }
      width={720}
      onClose={onClose}
    >
      <ReadOnlyPreview
        identity={chatId}
        pending={t("conversationViewer.openingHistory", "正在打开只读历史")}
        onClose={onClose}
        onRetry={() => title.current?.focus({ preventScroll: true })}
      >
        {!chatId.trim() ? (
          <p role="alert">
            {t("conversationViewer.childMissing", "无法定位子智能体会话。")}
          </p>
        ) : resolved?.reference === chatId ? (
          <ReadOnlyConversationViewer target={resolved.target} />
        ) : error ? (
          <div className={styles.snapshot}>
            <p role="alert">
              {t("conversationViewer.childMissing", "无法定位子智能体会话。")}
            </p>
            <div className={styles.controls}>
              <button
                type="button"
                onClick={() => {
                  title.current?.focus({ preventScroll: true });
                  setRevision((value) => value + 1);
                }}
              >
                {t("conversationViewer.retry", "重试")}
              </button>
            </div>
          </div>
        ) : (
          <p role="status">
            {t("conversationViewer.resolvingChild", "正在定位子智能体会话")}
          </p>
        )}
      </ReadOnlyPreview>
    </OsDrawer>
  );
}
