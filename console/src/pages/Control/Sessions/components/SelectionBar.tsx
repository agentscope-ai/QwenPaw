import type { ReactNode } from "react";
import { Checkbox } from "antd";
import { Archive, ArchiveRestore, Trash2, X } from "lucide-react";
import { useTranslation } from "react-i18next";
import { IconButton } from "@/components/interaction/IconButton";
import type { Operation } from "./constants";
import styles from "../index.module.less";

export function SelectionBar({
  compact,
  archived,
  batch,
  blocked,
  pending,
  picked,
  total,
  count,
  outside,
  sort,
  toggle,
  review,
  exit,
}: {
  compact: boolean;
  archived: boolean;
  batch: boolean;
  blocked: boolean;
  pending: boolean;
  picked: number;
  total: number;
  count: number;
  outside: number;
  sort: ReactNode;
  toggle: (checked: boolean) => void;
  review: (operation: Operation, trigger: HTMLButtonElement) => void;
  exit: () => void;
}) {
  const { t } = useTranslation();
  const label = t(compact ? "sessions.loaded" : "sessions.page");
  const VerbIcon = archived ? ArchiveRestore : Archive;
  return (
    <div className={batch ? styles.bar : styles.columns} data-compact={compact}>
      <div className={styles.subject}>
        <Checkbox
          className={styles.check}
          aria-label={label}
          title={label}
          disabled={blocked || !total}
          checked={picked > 0 && picked === total}
          indeterminate={picked > 0 && picked < total}
          onChange={(e) => toggle(e.target.checked)}
        >
          {compact ? t("skills.selectAll") : null}
        </Checkbox>
        {batch ? (
          <span className={styles.counter} aria-live="polite">
            {count
              ? t("sessions.selectedItems", { count })
              : t("sessions.chooseSessions")}
            {outside > 0 && (
              <small>{t("sessions.outside", { count: outside })}</small>
            )}
          </span>
        ) : (
          <span>{t("sessions.sessionNamePlaceholder")}</span>
        )}
      </div>
      {batch ? (
        <div className={styles.verbs}>
          {count > 0 && (
            <>
              <button
                className={styles.link}
                disabled={blocked}
                onClick={(e) =>
                  review(archived ? "restore" : "archive", e.currentTarget)
                }
              >
                <VerbIcon size={16} />
                {t(archived ? "sessions.restore" : "sessions.archive.action")}
              </button>
              <button
                className={styles.link}
                disabled={blocked}
                onClick={(e) => review("delete", e.currentTarget)}
              >
                <Trash2 size={16} />
                {t("common.delete")}
              </button>
            </>
          )}
          <IconButton
            type="text"
            icon={X}
            label={t("sessions.cancelSelection")}
            disabled={pending}
            onClick={exit}
          />
        </div>
      ) : (
        <>
          <span>{t("sessions.channel")}</span>
          {sort}
          <span>{t("common.actions")}</span>
        </>
      )}
    </div>
  );
}
