import { Modal } from "antd";
import { memo } from "react";
import {
  Clock3,
  LoaderCircle,
  Check,
  TriangleAlert,
  CircleSlash,
  ChevronRight,
  RotateCcw,
  X,
} from "lucide-react";
import { useTranslation } from "react-i18next";
import type { InstallQueueItem } from "../useMarketInstall";
import { sourceLabel } from "./skillSources";
import styles from "./InstallQueue.module.less";

const icons = {
  unverified: TriangleAlert,
  queued: Clock3,
  installing: LoaderCircle,
  completed: Check,
  failed: TriangleAlert,
  cancelled: CircleSlash,
  cancelling: LoaderCircle,
};
interface QueueItemProps {
  expanded: boolean;
  onExpand: (id?: string) => void;
  item: InstallQueueItem;
  conflict: boolean;
  /** Accepts item id so parent can pass a stable reference */
  onCancel: (id: string) => void;
  onRetry: (id: string, verified?: boolean) => void;
}

export const QueueItem = memo(function QueueItem({
  item,
  conflict,
  expanded,
  onExpand,
  onCancel,
  onRetry,
}: QueueItemProps) {
  const { t } = useTranslation();

  const canCancel =
    (item.status === "queued" && !item.resumeTaskId) ||
    (item.status === "installing" && item.target === "workspace");
  const canRetry =
    (item.status === "unverified" && Boolean(item.resumeTaskId)) ||
    item.status === "failed" ||
    item.status === "cancelled";

  const missingLocks = item.message === "__NO_WEB_LOCKS__";
  let displayMessage = "";
  if (missingLocks) displayMessage = t("market.webLocksUnavailable");
  else if (item.message === "__GUARD__")
    displayMessage = t("market.guardUnavailable");
  else if (item.message === "__TIMED_OUT__") {
    displayMessage = t("market.queueMsg.timedOut");
  } else if (
    item.message &&
    !(item.status === "completed" && item.message === item.result.name)
  ) {
    displayMessage =
      item.status === "failed"
        ? t("market.queueMsg.failedPrefix", { msg: item.message })
        : item.message;
  }

  const Icon = icons[item.status];
  const target =
    item.target === "pool"
      ? t("nav.skillPool")
      : t("market.workspace", { agent: item.agentLabel || item.agentId });
  const loading = item.status === "installing" || item.status === "cancelling";
  return (
    <div
      className={`${styles.task} ${styles[item.status] || ""}`}
      tabIndex={-1}
      data-task={item.id}
    >
      <div className={styles.qline}>
        <button
          type="button"
          className={styles.qname}
          aria-expanded={expanded}
          onClick={() => onExpand(expanded ? undefined : item.id)}
        >
          <Icon size={16} className={loading ? styles.turn : undefined} />
          <span>
            <strong>
              {item.result.name}
              <ChevronRight size={12} />
            </strong>
            <small>{target}</small>
          </span>
        </button>
        <span role="status" className={styles.qstate}>
          {item.status === "cancelling"
            ? t("market.cancelling")
            : item.target === "pool" && item.status === "installing"
            ? t("market.importing")
            : t(`market.status.${item.status}`)}
        </span>
        {canCancel && (
          <button
            type="button"
            className={styles.qicon}
            title={t("common.cancel")}
            aria-label={`${t("common.cancel")} ${item.result.name}`}
            onClick={(e) => {
              e.currentTarget
                .closest<HTMLElement>("[data-task]")
                ?.focus({ preventScroll: true });
              onCancel(item.id);
            }}
          >
            <X size={15} />
          </button>
        )}
        {canRetry && (
          <button
            type="button"
            className={styles.retry}
            onClick={() => onRetry(item.id)}
          >
            {!conflict && <RotateCcw size={12} />}
            {t(
              conflict
                ? "market.viewTask"
                : item.status === "unverified"
                ? "market.checkStatus"
                : "market.retry",
            )}
          </button>
        )}
      </div>
      {item.status === "unverified" && (!item.resumeTaskId || missingLocks) && (
        <div className={styles.reason} role="status">
          {item.message === "__GUARD__" || missingLocks
            ? displayMessage
            : t("market.missingReceipt")}
          {item.canRelease && !item.resumeTaskId && (
            <button
              type="button"
              className={styles.retry}
              onClick={() =>
                Modal.confirm({
                  title: t("market.checked"),
                  content: t("market.releaseHint", {
                    name: item.result.name,
                    agent: item.agentLabel || item.agentId,
                  }),
                  okText: t("market.release"),
                  cancelText: t("common.cancel"),
                  autoFocusButton: "cancel",
                  onOk: () => onRetry(item.id, true),
                })
              }
            >
              {t("market.checked")}
            </button>
          )}
        </div>
      )}
      {item.status === "failed" && displayMessage && (
        <div className={styles.reason}>{displayMessage}</div>
      )}
      {expanded && (
        <div className={styles.qmeta}>
          {t("market.sources")} ·{" "}
          {sourceLabel(item.result.source, item.result.source_label)}
          <br />
          {t("market.detail.slug")} · {item.result.slug}
          <br />
          {t("market.detail.version")} ·{" "}
          {item.result.version || t("market.detail.missing")}
          {item.agentId && (
            <>
              <br />
              {target} · {item.agentId}
            </>
          )}
          {item.status !== "failed" && !missingLocks && displayMessage && (
            <>
              <br />
              {displayMessage}
            </>
          )}
        </div>
      )}
    </div>
  );
});
