import { memo } from "react";
import { Button, Popconfirm, Tag, Tooltip } from "antd";
import { Globe, RefreshCw, Unlink } from "lucide-react";
import { useTranslation } from "react-i18next";
import type { AgentSummary } from "@/api/types/agents";
import { getAgentDisplayName } from "@/utils/agentDisplayName";
import styles from "./AgentGallery.module.less";

const STATE_COLORS: Record<string, string> = {
  ready: "green",
  login_required: "gold",
  disconnected: "orange",
  error: "red",
};

/** A remote entry: chat with it locally, manage it on its own service. */
export const RemoteAgentTile = memo(function RemoteAgentTile({
  agent,
  onRemove,
  onReconnect,
}: {
  agent: AgentSummary;
  onRemove: (agent: AgentSummary) => void;
  onReconnect: (agent: AgentSummary) => void;
}) {
  const { t } = useTranslation();
  const remote = agent.remote!;
  return (
    <article
      className={styles.card}
      style={{ borderRadius: 12 }}
      data-remote-agent={agent.id}
    >
      <div className={styles.top}>
        <Globe size={15} aria-hidden="true" />
        <span>{t("remoteAgents.remoteBadge", { host: remote.host })}</span>
        <Tooltip title={remote.error_message}>
          <Tag color={STATE_COLORS[remote.state]}>
            {t(`remoteAgents.state.${remote.state}`, remote.state)}
          </Tag>
        </Tooltip>
      </div>
      <div className={styles.open}>
        <strong>{getAgentDisplayName(agent, t)}</strong>
        <span>{`${remote.host}:${remote.port}`}</span>
        <span className={styles.identity}>
          <code>{remote.agent_id}</code>
        </span>
      </div>
      <div className={styles.quickActions}>
        <Button
          type="text"
          aria-label={t("remoteAgents.reconnect")}
          title={t("remoteAgents.reconnect")}
          icon={<RefreshCw size={16} />}
          onClick={() => onReconnect(agent)}
        />
        <Popconfirm
          title={t("remoteAgents.removeConfirm")}
          description={t("remoteAgents.removeConfirmDesc")}
          okText={t("remoteAgents.remove")}
          onConfirm={() => onRemove(agent)}
        >
          <Button
            type="text"
            danger
            aria-label={t("remoteAgents.remove")}
            title={t("remoteAgents.remove")}
            icon={<Unlink size={16} />}
          />
        </Popconfirm>
      </div>
    </article>
  );
});
