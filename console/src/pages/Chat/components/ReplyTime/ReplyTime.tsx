import { Popover } from "antd";
import { useSyncExternalStore } from "react";
import { useTranslation } from "react-i18next";
import {
  getShowReplyTimePreference,
  subscribeChatDisplayPreference,
} from "@/utils/chatDisplayPreference";
import type { ReplyTiming } from "../../turnUsage";
import { formatReplyDuration } from "./formatReplyDuration";
import styles from "./ReplyTime.module.less";

function Breakdown({ timing }: { timing: ReplyTiming }) {
  const { t } = useTranslation();
  const omitted = timing.model_calls + timing.tool_calls - timing.steps.length;
  return (
    <div className={styles.steps}>
      {timing.steps.map((step, index) => (
        <div key={index} className={styles.step}>
          <span title={step.name}>
            {t(`chat.replyTiming.${step.kind}`)}
            {step.name && `: ${step.name}`}
          </span>
          <span>{formatReplyDuration(step.duration_ms)}</span>
        </div>
      ))}
      {omitted > 0 && (
        <div>{t("chat.replyTiming.omitted", { count: omitted })}</div>
      )}
      <div className={`${styles.step} ${styles.total}`}>
        <span>{t("chat.replyTiming.total")}</span>
        <span>{formatReplyDuration(timing.total_ms)}</span>
      </div>
    </div>
  );
}

/** Latency of one reply. Replies saved before it was measured show nothing. */
export default function ReplyTime({ timing }: { timing?: ReplyTiming }) {
  const { t } = useTranslation();
  const visible = useSyncExternalStore(
    subscribeChatDisplayPreference,
    getShowReplyTimePreference,
  );
  if (!visible || !timing) return null;

  const summary = [formatReplyDuration(timing.total_ms)];
  if (timing.model_calls > 0) {
    summary.push(
      t("chat.replyTiming.modelCalls", { count: timing.model_calls }),
    );
  }
  if (timing.tool_calls > 0) {
    summary.push(t("chat.replyTiming.toolCalls", { count: timing.tool_calls }));
  }

  return (
    <Popover
      trigger={["hover", "focus"]}
      content={<Breakdown timing={timing} />}
    >
      <button type="button" className={styles.trigger}>
        {summary.join(" · ")}
      </button>
    </Popover>
  );
}
