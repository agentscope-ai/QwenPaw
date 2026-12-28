import { Spin } from "antd";
import { useTranslation } from "react-i18next";
import { CollectionPageShell } from "./index";
import styles from "./CollectionLoading.module.less";

/** Only for collections using this frame in their loaded state. */
export function CollectionLoading({
  title,
  sharedInset = false,
}: {
  title: string;
  sharedInset?: boolean;
}) {
  const { t } = useTranslation();
  return (
    <CollectionPageShell
      title={title}
      className={sharedInset ? undefined : styles.frame}
    >
      <div
        role="status"
        aria-label={t("common.loading")}
        className={styles.loading}
      >
        <Spin size="small" /> {t("common.loading")}
      </div>
    </CollectionPageShell>
  );
}

// Only opt into collection geometry for routes that use the same loaded frame.
const collectionTitles = new Map([
  ["core.skill-pool", "nav.skillPool"],
  ["core.mcp", "mcp.title"],
  ["core.tools", "tools.title"],
  ["core.skills", "skills.title"],
  ["core.agents", "nav.agents"],
  ["core.models", "nav.models"],
  ["core.sessions", "sessions.title"],
  ["core.inbox", "inbox.title"],
  ["core.backups", "backup.title"],
]);
export function RouteLoading({
  routeId,
  title,
}: {
  routeId?: string;
  title?: string;
}) {
  const { t } = useTranslation();
  const key = collectionTitles.get(routeId ?? "");
  if (key)
    return (
      <CollectionLoading
        title={t(key)}
        sharedInset={
          routeId === "core.mcp" ||
          routeId === "core.skill-pool" ||
          routeId === "core.backups" ||
          routeId === "core.tools" ||
          routeId === "core.skills" ||
          routeId === "core.models"
        }
      />
    );
  return (
    <div
      className={styles.loading}
      role="status"
      aria-label={t("common.loading")}
    >
      <Spin size="small" />
      {title ? title + " · " : ""}
      {t("common.loading")}
    </div>
  );
}
