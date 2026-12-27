/**
 * Renders a row of Ant Design Tags summarising what a backup covers:
 * agent count, skipped conversation history, global config, skill pool, and secrets.
 * Used in the BackupTable scope column and potentially elsewhere.
 */
import { Tag } from "antd";
import { useTranslation } from "react-i18next";
import type { BackupMeta } from "@/api/types/backup";
import styles from "./ScopeTags.module.less";

interface Props {
  scope: BackupMeta["scope"];
  agentCount?: number;
  compact?: boolean;
}

export default function ScopeTags({ scope, agentCount, compact }: Props) {
  const { t } = useTranslation();
  const tagClass = compact ? styles.compactTag : undefined;
  return (
    <div className={styles.scopeTags}>
      {scope.include_agents && agentCount ? (
        <Tag className={tagClass}>
          {t("backup.agents", { count: agentCount })}
        </Tag>
      ) : null}
      {scope.include_agents && scope.include_session_history === false && (
        <Tag className={tagClass}>{t("backup.sessionHistoryOmitted")}</Tag>
      )}
      {scope.include_global_config && (
        <Tag className={tagClass}>{t("backup.globalConfig")}</Tag>
      )}
      {scope.include_skill_pool && (
        <Tag className={tagClass}>{t("backup.skillPool")}</Tag>
      )}
      {scope.include_secrets && (
        <Tag className={tagClass} color="warning">
          {t("backup.secrets")}
        </Tag>
      )}
    </div>
  );
}
