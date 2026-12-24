import { MessageSquare } from "lucide-react";
import { useTranslation } from "react-i18next";
import styles from "./ChatRouteNotFoundState.module.less";

export default function ChatRouteNotFoundState({
  onNewChat,
}: {
  onNewChat: () => void;
}) {
  const { t } = useTranslation();

  return (
    <div className={styles.emptyState}>
      <MessageSquare
        className={styles.icon}
        strokeWidth={1.5}
        aria-hidden="true"
        focusable="false"
      />
      <h2 className={styles.title}>{t("chat.routeNotFoundTitle")}</h2>
      <p className={styles.description}>{t("chat.routeNotFoundDescription")}</p>
      <button className={styles.action} type="button" onClick={onNewChat}>
        {t("chat.newTask")}
      </button>
    </div>
  );
}
