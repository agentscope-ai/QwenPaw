import { Suspense, type ReactNode } from "react";
import { useTranslation } from "react-i18next";
import { ConversationPageBoundary } from "../conversation-host/ConversationPageBoundary";
import styles from "./TerminalDock.module.less";

/** Keep terminal failures local to the panel or the selected tab. */
export function TerminalBoundary({
  identity,
  children,
  open = true,
  onHide,
}: {
  identity: string;
  children: ReactNode;
  open?: boolean;
  onHide?: () => void;
}) {
  const { t } = useTranslation();
  return (
    <ConversationPageBoundary
      identity={identity}
      fallback={(retry) =>
        open && (
          <div className={styles.failure}>
            <span role="alert">{t("terminal.loadFailed")}</span>
            <button type="button" onClick={retry}>
              {t("common.retry")}
            </button>
            {onHide && (
              <button type="button" onClick={onHide}>
                {t("terminal.hide")}
              </button>
            )}
          </div>
        )
      }
    >
      <Suspense
        fallback={
          open && (
            <div className={styles.empty} role="status">
              {t("common.loading", "Loading…")}
            </div>
          )
        }
      >
        {children}
      </Suspense>
    </ConversationPageBoundary>
  );
}
