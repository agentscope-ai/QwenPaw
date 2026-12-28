import { useTranslation } from "react-i18next";
import { ActionConfirmation } from "@/components/interaction/ActionConfirmation";
import {
  getCronLocalProjectDir,
  requiresCronLocalProjectMapping,
  type CronJobSpecOutput as CronJob,
} from "@/api/types";
import { readText } from "./RequestInput";
import { scheduleLabel } from "./ScheduleSummary";
import type { Command } from "./columns";
import { destination } from "./editorSummary";
import type { Conversation } from "./conversations";
import type { EditorValues } from "./editorSummary";
import styles from "../index.module.less";

export interface Decision {
  job: CronJob;
  kind: Command;
  previous?: number;
  again?: boolean;
  error?: string;
}
interface Props {
  decision: Decision;
  busy: boolean;
  chats: Conversation[];
  onClose: () => void;
  onEdit: () => void;
  onAccept: () => void;
}
export function JobAction({
  decision,
  busy,
  chats,
  onClose,
  onEdit,
  onAccept,
}: Props) {
  const { t } = useTranslation();
  const { job, kind, again, error } = decision;
  const remove = kind === "delete",
    review = kind === "review";
  const dir = getCronLocalProjectDir(job);
  const missing = review && requiresCronLocalProjectMapping(job) && !dir;
  const route = destination(job, chats, t);
  const agent = job.task_type === "agent";
  const input = agent ? job.request?.input : job.text;
  const raw = review && input != null ? JSON.stringify(input, null, 2) : "";
  const body = typeof input === "string" ? input : readText(raw);
  const runtime: EditorValues["runtime"] = job.runtime;
  const yes = (value?: boolean) => t(value ? "common.yes" : "common.no");
  const inbox =
    job.save_result_to_inbox ??
    !(job.task_type === "text" && job.schedule.type === "cron");
  const target = job.dispatch?.target;
  const title = remove
    ? t("cronJobs.confirmDelete")
    : review
    ? t("cronJobs.importReviewTitle")
    : t("cronJobs.executeNowTitle");
  const label = missing
    ? t("cronJobs.list.setDir")
    : error
    ? t("common.retry")
    : remove
    ? t("confirmation.deleteJob")
    : review
    ? t("cronJobs.importReviewApprove")
    : again
    ? t("cronJobs.list.again")
    : t("cronJobs.executeNowConfirm");
  return (
    <ActionConfirmation
      title={title}
      confirmLabel={label}
      busy={busy}
      danger={remove || again}
      onClose={onClose}
      onConfirm={missing ? onEdit : onAccept}
      secondary={
        review && !missing
          ? { label: t("cronJobs.editJob"), onClick: onEdit }
          : undefined
      }
    >
      <div className={styles.decision}>
        {review && (
          <p className={styles.reviewNotice}>
            {missing
              ? t("cronJobs.importReviewProjectDirRequired")
              : t("cronJobs.list.reviewHint")}
          </p>
        )}
        <strong>{job.name}</strong>
        {review &&
          (body === null ? (
            <details open>
              <summary>{t("cronJobs.jsonMode")}</summary>
              <pre>{raw}</pre>
            </details>
          ) : (
            <pre>{body}</pre>
          ))}
        {remove ? (
          <p>{t("cronJobs.list.deleteHint")}</p>
        ) : (
          <>
            <dl className={styles.facts}>
              <dt>{t("cronJobs.taskType")}</dt>
              <dd>
                {t(agent ? "cronJobs.editor.agent" : "cronJobs.editor.message")}
              </dd>
              {review && (
                <>
                  <dt>{t("cronJobs.editor.plan")}</dt>
                  <dd>
                    {scheduleLabel(job, t, true)} ·{" "}
                    {job.schedule.timezone || "UTC"}
                  </dd>
                  <dt>{t("cronJobs.importReviewProjectDirLabel")}</dt>
                  <dd>{dir || "—"}</dd>
                  <dt>{t("cronJobs.runtimeToolSafety")}</dt>
                  <dd>{yes(runtime?.tool_safety)}</dd>
                  <dt>{t("cronJobs.runtimeShareSession")}</dt>
                  <dd>{yes(runtime?.share_session)}</dd>
                </>
              )}
              <dt>
                {t(
                  route.silent
                    ? "cronJobs.editor.delivery"
                    : "cronJobs.editor.recipient",
                )}
              </dt>
              <dd>{route.label || "—"}</dd>
              <dt>{t("cronJobs.saveResultToInbox")}</dt>
              <dd>{yes(inbox)}</dd>
            </dl>
            {!route.silent && (
              <details>
                <summary>{t("cronJobs.list.identifiers")}</summary>
                <dl className={styles.facts}>
                  <dt>{t("cronJobs.editor.channel")} ID</dt>
                  <dd>{job.dispatch?.channel}</dd>
                  {route.chat && (
                    <>
                      <dt>{t("cronJobs.editor.recipient")} ID</dt>
                      <dd>{route.chat.id}</dd>
                    </>
                  )}
                  <dt>{t("cronJobs.dispatchTargetUserId")}</dt>
                  <dd>{target?.user_id}</dd>
                  <dt>{t("cronJobs.dispatchTargetSessionId")}</dt>
                  <dd>{target?.session_id}</dd>
                </dl>
              </details>
            )}
            {!review && (
              <p>{t(again ? "cronJobs.list.risk" : "cronJobs.list.manual")}</p>
            )}
          </>
        )}
        {error && <div role="alert">{t("cronJobs.list." + error)}</div>}
      </div>
    </ActionConfirmation>
  );
}
