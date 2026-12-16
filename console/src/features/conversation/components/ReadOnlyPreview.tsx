import { Suspense, type ReactNode } from "react";
import { useTranslation } from "react-i18next";
import { ConversationPageBoundary } from "../../conversation-host/ConversationPageBoundary";
import styles from "./ReadOnlyExecutionContent.module.less";

/** An optional preview must never replace the surrounding page on failure. */
export function ReadOnlyPreview({
  onRetry,
  identity,
  pending,
  onClose,
  children,
}: {
  onRetry?(): void;
  identity: string;
  pending: string;
  onClose(): void;
  children: ReactNode;
}) {
  const { t } = useTranslation();
  return (
    <ConversationPageBoundary
      identity={identity}
      fallback={(retry) => (
        <div className={styles.snapshot}>
          <p role="alert">
            {t("conversationViewer.previewError", "无法打开预览。")}
          </p>
          <div className={styles.controls}>
            <button
              type="button"
              onClick={() => {
                onRetry?.();
                retry();
              }}
            >
              {t("conversationViewer.retry", "重试")}
            </button>
            <button type="button" onClick={onClose}>
              {t("common.close", "关闭")}
            </button>
          </div>
        </div>
      )}
    >
      <Suspense fallback={<p role="status">{pending}</p>}>{children}</Suspense>
    </ConversationPageBoundary>
  );
}
