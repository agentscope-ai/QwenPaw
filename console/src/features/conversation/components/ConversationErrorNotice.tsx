import { useTranslation } from "react-i18next";
import styles from "./ConversationErrorNotice.module.less";

export function ConversationErrorNotice({
  error,
  collapseDiagnostic = false,
}: {
  error: unknown;
  collapseDiagnostic?: boolean;
}) {
  const { t } = useTranslation();
  const text = error instanceof Error ? error.message : String(error);
  const label = t("chat.composer.stopDetails", "查看错误详情");
  if (collapseDiagnostic) {
    return (
      <div role="alert" className={`${styles.notice} ${styles.quiet}`}>
        <details key={text}>
          <summary>{label}</summary>
          <div tabIndex={0} role="region" aria-label={label}>
            {text}
          </div>
        </details>
      </div>
    );
  }
  return (
    <div role="alert" className={styles.notice}>
      {text.length <= 100 ? (
        text
      ) : (
        <details key={text}>
          <summary>
            <span>{text.slice(0, 80).trimEnd()}…</span>
            <span>
              <span>{label}</span>
              <span>{t("preview.hideDetails", "收起详情")}</span>
            </span>
          </summary>
          <div tabIndex={0} role="region" aria-label={label}>
            {text}
          </div>
        </details>
      )}
    </div>
  );
}
