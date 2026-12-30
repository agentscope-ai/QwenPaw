import { useTranslation } from "react-i18next";
import { SteerTargetChanged, type SteerSnapshot } from "../runtime/steer";
import type { HistoryRecord } from "../domain/history";
import { receiptAnchor, visibleReceipts } from "../domain/steerProjection";
import { MessageContent } from "./MessageContent";
import { ConversationErrorNotice } from "./ConversationErrorNotice";
import styles from "./SteerReceipts.module.less";
import recoveryStyles from "./ConversationErrorNotice.module.less";

/** Receipt presentation with reconciliation supplied by the main-chat owner. */
export function SteerReceipts({
  state,
  records,
  onRefresh,
  onRelease,
}: {
  state: SteerSnapshot;
  records: readonly HistoryRecord[];
  onRefresh(): void;
  onRelease?(id: string, restore: boolean): void;
}) {
  const { t } = useTranslation();
  const visible = visibleReceipts(records, state.receipts);
  const labels: Record<string, string> = {
    submitting: t("chat.steer.submitting", "正在追加"),
    accepted: t("chat.steer.accepted", "已接收，等待应用"),
    applied: t("chat.steer.syncing", "已应用，等待消息同步"),
    failed: t("chat.steer.failed", "追加失败"),
    unknown: t("chat.steer.unknown", "追加结果待确认"),
  };
  if (!visible.length && !state.pending && !state.error && !state.storageError)
    return null;
  const targetChanged = state.error instanceof SteerTargetChanged;
  return (
    <aside
      className={styles.receipts}
      aria-label={t("chat.steer.receipts", "追加指令回执")}
    >
      {visible.map((receipt) => (
        <div
          className={styles.entry}
          data-status={receipt.status}
          key={receiptAnchor(receipt)}
          data-conversation-anchor={receiptAnchor(receipt)}
          data-conversation-user={receiptAnchor(receipt)}
        >
          <span role="status">
            {labels[receipt.status] ??
              t("chat.steer.unknown", "追加结果待确认")}
          </span>
          <MessageContent content={receipt.content} />
          {receipt.reason && (
            <ConversationErrorNotice
              error={receipt.reason}
              collapseDiagnostic
            />
          )}
        </div>
      ))}
      {state.pending && targetChanged && <p>{t("chat.steer.pendingNotice")}</p>}
      {state.pending &&
        onRelease &&
        state.status?.turn_id === null &&
        !state.loading &&
        !state.submitting &&
        !state.error && (
          <div>
            <p>
              {t(
                "chat.steer.duplicateRisk",
                "Check history before resending. The original may have arrived. Reattach files if needed.",
              )}
            </p>
            {state.pending.receipt.content.some(
              (part) => part.type === "text" && part.text,
            ) && (
              <button
                type="button"
                className={recoveryStyles.textAction}
                onClick={() =>
                  onRelease(state.pending!.receipt.client_message_id, true)
                }
              >
                {t("chat.steer.restoreText", "Append text to draft")}
              </button>
            )}
            <button
              type="button"
              className={recoveryStyles.textAction}
              onClick={() =>
                onRelease(state.pending!.receipt.client_message_id, false)
              }
            >
              {t("chat.steer.dismissPending", "Stop waiting")}
            </button>
          </div>
        )}
      <div className={styles.statusRow}>
        {targetChanged ? (
          <p role="alert">{t("chat.steer.targetChanged")}</p>
        ) : state.pending ? (
          <p>{t("chat.steer.pendingNotice")}</p>
        ) : state.error !== undefined ? (
          <p role="status">{t("chat.instructionStatusUnavailable")}</p>
        ) : null}
        <button
          type="button"
          className={recoveryStyles.textAction}
          disabled={state.loading || state.submitting}
          onClick={onRefresh}
        >
          {t("chat.checkInstructionStatus")}
        </button>
      </div>
      {!targetChanged &&
        state.error !== undefined &&
        !visible.some((receipt) => receipt.reason === String(state.error)) && (
          <ConversationErrorNotice error={state.error} collapseDiagnostic />
        )}
      {state.storageError !== undefined && (
        <div role="alert" className={styles.storageError}>
          {t(
            "chat.steer.storageUnavailable",
            "无法保存追加请求的恢复记录；离开或刷新前请先核对结果。",
          )}
        </div>
      )}
    </aside>
  );
}
