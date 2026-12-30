import {
  CircleCheck,
  CircleHelp,
  CirclePause,
  CircleX,
  LoaderCircle,
  Square,
} from "lucide-react";
import { useTranslation } from "react-i18next";
import { hasDuration, type ExecutionTiming } from "../domain/timing";
import { ExecutionTimingLabel } from "./ExecutionTimingLabel";
import styles from "./ExecutionViewer.module.less";

const states = {
  completed: [CircleCheck, "执行完成"],
  running: [LoaderCircle, "执行中"],
  failed: [CircleX, "执行失败"],
  interrupted: [CirclePause, "已中断"],
  cancelled: [Square, "已取消"],
  unknown: [CircleHelp, "状态未知"],
} as const;

export function ExecutionSummary({
  status,
  timing,
  identity,
  showStatusIcon = true,
}: {
  status: keyof typeof states;
  timing?: ExecutionTiming;
  identity?: { name: string; avatar?: string };
  showStatusIcon?: boolean;
}) {
  const { t } = useTranslation();
  const [Icon, fallback] = states[status];
  const visible =
    hasDuration(timing) &&
    (status === "running" ||
      ((status === "completed" || status === "interrupted") &&
        (timing.source === "server" || timing.observingSinceMs === undefined)));
  return (
    <span className={styles.executionSummary} data-state={status}>
      {identity?.name && (
        <>
          {identity.avatar && (
            <img width={20} height={20} alt="" src={identity.avatar} />
          )}
          <span title={identity.name}>{identity.name}</span>
        </>
      )}
      {showStatusIcon && <Icon size={14} aria-hidden="true" />}
      {t(
        `chat.${
          ["completed", "unknown", "cancelled"].includes(status)
            ? "executionSummary"
            : "toolStatus"
        }.${status}`,
        fallback,
      )}
      {visible && (
        <span aria-live="off">
          {" "}
          · <ExecutionTimingLabel timing={timing} showSource={false} />
        </span>
      )}
    </span>
  );
}
