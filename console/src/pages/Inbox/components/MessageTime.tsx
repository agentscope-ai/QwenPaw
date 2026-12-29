import { useTranslation } from "react-i18next";
import { ResponsiveDetail } from "@/components/interaction/ResponsiveDetail";
import type { PushMessage } from "../types";
import { fullTime, mailTime, receivedTime } from "../utils/messageTime";
import styles from "./PushMessageCard.module.less";

export function FullTime({ date }: { date: Date | null }) {
  const { t } = useTranslation();
  return date ? (
    <time dateTime={date.toISOString()}>{fullTime(date)}</time>
  ) : (
    <span>{t("inbox.unknownTime")}</span>
  );
}

export function MessageTime({
  message,
  compact,
  selecting,
}: {
  message: PushMessage;
  compact: boolean;
  selecting: boolean;
}) {
  const { t, i18n } = useTranslation();
  const { createdAt: date, metadata } = message;
  const community = metadata?.sourceType === "community";
  const mail = metadata?.sourceType === "mail";
  const other = community
    ? receivedTime(metadata?.payload?.received_at)
    : mail
    ? mailTime(metadata?.payload?.date)
    : null;
  const title = t(community ? "communityInbox.occurredAt" : "inbox.recordedAt");
  const today = date?.toDateString() === new Date().toDateString();
  const label =
    title + " · " + (date ? fullTime(date) : t("inbox.unknownTime"));
  const short = date ? (
    <time dateTime={date.toISOString()} aria-label={label}>
      {date.toLocaleString(i18n?.language, {
        ...(!today ? { month: "numeric", day: "numeric" } : {}),
        hour: "2-digit",
        minute: "2-digit",
        hourCycle: "h23",
      })}
    </time>
  ) : (
    <span>{t("inbox.unknownTime")}</span>
  );
  if (selecting || (!date && !other))
    return <span className={styles.when}>{short}</span>;
  return (
    <div data-row-actions="" className={styles.when}>
      <ResponsiveDetail
        compact={compact}
        title={title}
        triggerTitle={label}
        trigger={short}
        placement="bottomRight"
        triggerClassName={styles.clock}
        bodyClassName={styles.timeBody}
      >
        <div>
          <FullTime date={date} />
        </div>
        {(mail || community) && (
          <>
            <strong>
              {t(community ? "inbox.detailReceivedAt" : "inbox.mailDetailDate")}
            </strong>
            <div>
              <FullTime date={other} />
            </div>
          </>
        )}
      </ResponsiveDetail>
    </div>
  );
}
