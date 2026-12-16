import { Button } from "antd";
import { RefreshCw } from "lucide-react";
import { useTranslation } from "react-i18next";
import { SteerTargetChanged, type SteerSnapshot } from "../runtime/steer";
import type { HistoryRecord } from "../domain/history";
import { matchesSteerMessage } from "../domain/steerProjection";
import { MessageContent } from "./MessageContent";
import { ConversationErrorNotice } from "./ConversationErrorNotice";
import styles from "./SteerReceipts.module.less";

/** Receipt presentation with reconciliation supplied by the main-chat owner. */
export function SteerReceipts({
  state,
  records,
  onRefresh,
}: {
  state: SteerSnapshot;
  records: readonly HistoryRecord[];
  onRefresh(): void;
}) {
  const { t } = useTranslation();
  const visible = state.receipts.filter(
    (receipt) =>
      !records.some((record) => matchesSteerMessage(record, receipt)),
  );
  const labels: Record<string, string> = {
    submitting: t("chat.steer.submitting", "正在追加"),
    accepted: t("chat.steer.accepted", "已接收，等待应用"),
    applied: t("chat.steer.syncing", "已应用，等待消息同步"),
    failed: t("chat.steer.failed", "追加失败"),
    unknown: t("chat.steer.unknown", "追加结果待确认"),
  };
  if (!visible.length && !state.pending && !state.error && !state.storageError)
    return null;
  return (
    <aside
      className={styles.receipts}
      aria-label={t("chat.steer.receipts", "追加指令回执")}
    >
      {visible.map((receipt) => (
        <div
          className={styles.entry}
          data-status={receipt.status}
          key={JSON.stringify([receipt.turn_id, receipt.client_message_id])}
        >
          <span role="status">
            {labels[receipt.status] ??
              t("chat.steer.unknown", "追加结果待确认")}
          </span>
          <MessageContent content={receipt.content} />
          {receipt.reason && <ConversationErrorNotice error={receipt.reason} />}
        </div>
      ))}
      {state.pending && (
        <p>
          {t(
            "chat.steer.pendingNotice",
            "上次追加结果尚未确认，请先核对；不会自动重发。",
          )}
        </p>
      )}
      {state.error !== undefined &&
        !visible.some((receipt) => receipt.reason === String(state.error)) && (
          <ConversationErrorNotice
            error={
              state.error instanceof SteerTargetChanged
                ? t("chat.steer.targetChanged")
                : state.error
            }
          />
        )}
      {state.storageError !== undefined && (
        <div role="alert">
          {t(
            "chat.steer.storageUnavailable",
            "无法保存追加请求的恢复记录；离开或刷新前请先核对结果。",
          )}
        </div>
      )}
      <Button
        htmlType="button"
        size="small"
        className={styles.verify}
        icon={<RefreshCw size={14} aria-hidden />}
        disabled={state.loading || state.submitting}
        onClick={onRefresh}
      >
        {t("chat.steer.verify", "核对追加结果")}
      </Button>
    </aside>
  );
}
