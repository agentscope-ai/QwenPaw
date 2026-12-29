import { useTranslation } from "react-i18next";
import { ActionConfirmation } from "@/components/interaction/ActionConfirmation";
import { getChannelLabel } from "@/utils/channel";
import type { Decision, Session } from "./constants";
import styles from "../index.module.less";

export function SessionConfirmation({
  decision,
  owner,
  rows,
  results,
  hints,
  busy,
  failed,
  close,
  confirm,
}: {
  decision: Decision;
  owner: string;
  rows: Session[];
  results: Session[];
  hints: Map<string, string>;
  busy: boolean;
  failed: boolean;
  close: () => void;
  confirm: () => void;
}) {
  const { t } = useTranslation();
  const ids = new Set(decision.ids);
  const targets = rows.filter((row) => ids.has(row.id));
  const matches = new Set(results.map((row) => row.id));
  const outside = targets.filter((row) => !matches.has(row.id));
  const verb = t(
    decision.operation === "delete"
      ? "common.delete"
      : decision.operation === "restore"
      ? "sessions.restore"
      : "sessions.archive.action",
  );
  const target = targets[0];
  if (!target || targets.length !== ids.size) return null;
  const group = (items: Session[], label: string) =>
    items.length > 0 && (
      <>
        <strong>{t(label, { count: items.length })}</strong>
        <ul>
          {items.map((item) => (
            <li key={item.id}>
              {item.name || item.id}
              <small>
                {getChannelLabel(item.channel, t)} · {item.user_id} ·{" "}
                {item.session_id} · {item.id}
              </small>
            </li>
          ))}
        </ul>
      </>
    );
  const count = targets.length;
  return (
    <ActionConfirmation
      title={t("sessions.confirmAction", { action: verb, count })}
      confirmLabel={decision.batch ? `${verb} (${count})` : verb}
      danger={decision.operation === "delete"}
      busy={busy}
      onClose={close}
      onConfirm={confirm}
    >
      <div className={styles.review}>
        <span>
          {owner} ·{" "}
          {t(target.archived ? "sessions.archivedTab" : "sessions.activeTab")}
        </span>
        <p>
          {t(
            decision.operation === "delete"
              ? "sessions.irreversible"
              : decision.operation === "restore"
              ? "sessions.restoreImpact"
              : "sessions.archiveImpact",
          )}
        </p>
        {outside.length > 0 && (
          <p className={styles.outside}>
            {t("sessions.hidden", { count: outside.length })}
          </p>
        )}
        {count === 1 ? (
          <p>
            <strong>{target.name || target.id}</strong>
            <small>
              {[getChannelLabel(target.channel, t), hints.get(target.id)]
                .filter(Boolean)
                .join(" · ")}
            </small>
          </p>
        ) : (
          <details>
            <summary>{t("sessions.review", { count })}</summary>
            <div tabIndex={0}>
              {group(
                targets.filter((r) => matches.has(r.id)),
                "sessions.matched",
              )}
              {group(outside, "sessions.outside")}
            </div>
          </details>
        )}
        {failed && <p role="alert">{t("sessions.failed")}</p>}
      </div>
    </ActionConfirmation>
  );
}
