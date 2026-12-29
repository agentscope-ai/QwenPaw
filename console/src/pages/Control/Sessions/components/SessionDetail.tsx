import { CopyableValue } from "@/components/interaction/CopyableValue";
import detail from "@/components/interaction/RecordDetail.module.less";
import { ResponsiveDetail } from "@/components/interaction/ResponsiveDetail";
import { useTranslation } from "react-i18next";
import { useIsMobile } from "@/hooks/useIsMobile";
import { getChannelLabel } from "@/utils/channel";
import { ChannelIcon } from "../../Channels/components";
import { formatTime, type Session } from "./constants";
import styles from "../index.module.less";

export function Channel({ channel }: { channel: string }) {
  const { t } = useTranslation();
  return (
    <span className={styles.channel}>
      <span aria-hidden>
        <ChannelIcon channelKey={channel} size={20} />
      </span>
      {getChannelLabel(channel, t)}
    </span>
  );
}

export function SessionDetail({
  row,
  owner,
  hint,
}: {
  row: Session;
  owner: string;
  hint?: string;
}) {
  const { t } = useTranslation();
  const mobile = useIsMobile();
  const field = (label: string, value: string, copy = false) => (
    <div>
      <dt>{label}</dt>
      <dd>
        {copy && value ? (
          <CopyableValue label={label} value={value} />
        ) : (
          value || "—"
        )}
      </dd>
    </div>
  );
  const title = t("sessions.detail");
  const content = (
    <>
      <div className={styles.between}>
        <Channel channel={row.channel} />
        {t(row.archived ? "sessions.archivedTab" : "sessions.activeTab")}
      </div>
      <dl>
        {field(t("sessions.owner"), owner)}
        {field(t("sessions.created"), formatTime(row.created_at))}
        {field(t("sessions.updated"), formatTime(row.updated_at))}
        {row.archived &&
          field(
            t("sessions.archivedAtColumn"),
            row.archived_at ? formatTime(row.archived_at) : "—",
          )}
      </dl>
      <dl>
        {field(t("sessions.recordId"), row.id, true)}
        {field(t("sessions.sessionId"), row.session_id, true)}
        {field(t("sessions.userId"), row.user_id, true)}
      </dl>
    </>
  );
  return (
    <ResponsiveDetail
      compact={mobile}
      placement="bottomLeft"
      title={row.name || row.id}
      triggerClassName={styles.name}
      bodyClassName={[detail.body, styles.popover].join(" ")}
      trigger={
        <>
          <span className={styles.sr}>{title} · </span>
          {row.name || row.id}
          {hint && <span className={styles.sr}> · {hint}</span>}
        </>
      }
    >
      {content}
    </ResponsiveDetail>
  );
}
