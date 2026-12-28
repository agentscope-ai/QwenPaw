import { Dropdown, Switch } from "@agentscope-ai/design";
import {
  requiresCronImportReview,
  type CronJobSpecOutput as CronJob,
} from "../../../../api/types";
import {
  Bot,
  Send,
  Ellipsis,
  ListChecks,
  Play,
  Pencil,
  History,
  ShieldCheck,
} from "lucide-react";
import { useRef } from "react";
import type { TFunction } from "i18next";
import { IconButton } from "@/components/interaction/IconButton";
import { destination } from "./editorSummary";
import type { Conversation } from "./conversations";
import styles from "../index.module.less";

export type Command = "run" | "review" | "delete";
export interface ColumnHandlers {
  onToggleEnabled: (job: CronJob) => void;
  onExecuteNow: (job: CronJob) => void;
  onPromoteImported: (job: CronJob) => void;
  onViewHistory: (job: CronJob) => void;
  onEdit: (job: CronJob) => void;
  onDelete: (id: string) => void;
  historyInMenu: boolean;
  pending: Map<string, string>;
  uncertain: Map<string, number>;
  notes: Map<string, string>;
  conversations: Conversation[];
  t: TFunction;
}
type Props = { job: CronJob; h: ColumnHandlers };
export function Identity({ job, h }: Props) {
  const Icon = job.task_type === "agent" ? Bot : Send;
  const target = destination(job, h.conversations, h.t);
  const note = h.notes.get(job.id);
  const unknown = h.uncertain.has(job.id);
  const status = unknown ? "unknown" : note;
  return (
    <div>
      <div className={styles.identity}>
        <Icon aria-hidden size={16} />
        <button
          type="button"
          data-job-edit={job.id}
          aria-haspopup="dialog"
          title={h.t("cronJobs.editJob")}
          className={styles.taskName}
          aria-disabled={h.pending.has(job.id)}
          onClick={() => {
            if (!h.pending.has(job.id)) h.onEdit(job);
          }}
        >
          <strong>
            {job.name}
            <Pencil size={13} aria-hidden />
          </strong>
          {target.label && (
            <span>
              {!target.silent && <>{h.t("cronJobs.editor.delivery")} → </>}
              {target.label}
            </span>
          )}
        </button>
      </div>
      {status && (
        <div role="status" className={styles.feedback}>
          {h.t("cronJobs.list." + status)}{" "}
          {!unknown && (
            <button
              type="button"
              onClick={() => {
                if (status === "rollback") h.onToggleEnabled(job);
                else if (status === "deleteFailed") h.onDelete(job.id);
                else if (status === "reviewFailed") h.onPromoteImported(job);
                else h.onExecuteNow(job);
              }}
            >
              {h.t("common.retry")}
            </button>
          )}
        </div>
      )}
    </div>
  );
}
export function StateControl({ job, h }: Props) {
  const busy = h.pending.get(job.id);
  if (requiresCronImportReview(job))
    return (
      <button
        type="button"
        className={styles.review}
        aria-label={job.name + " · " + h.t("cronJobs.importReviewTitle")}
        disabled={!!busy}
        onClick={() => h.onPromoteImported(job)}
      >
        <ShieldCheck size={15} />
        {h.t("cronJobs.importReviewBadge")}
      </button>
    );
  return (
    <Switch
      size="small"
      checked={job.enabled}
      data-job-switch={job.id}
      aria-label={job.name + " " + h.t("cronJobs.enabled")}
      aria-disabled={!!busy}
      aria-busy={busy === "toggle"}
      onChange={() => {
        if (!busy) h.onToggleEnabled(job);
      }}
    />
  );
}
export function Commands({ job, h }: Props) {
  const { t } = h;
  const menu = useRef<HTMLButtonElement>(null);
  const busy = h.pending.has(job.id);
  const check = h.uncertain.has(job.id);
  const label = check ? t("cronJobs.list.verify") : t("cronJobs.executeNow");
  return (
    <div className={styles.actionColumn}>
      <IconButton
        type="text"
        disabled={busy || requiresCronImportReview(job)}
        label={job.name + " · " + label}
        tooltip={label}
        icon={check ? ListChecks : Play}
        onClick={() => h.onExecuteNow(job)}
      />
      {!check && !h.historyInMenu && (
        <IconButton
          type="text"
          label={job.name + " · " + t("cronJobs.executionHistory")}
          tooltip={t("cronJobs.executionHistory")}
          icon={History}
          onClick={() => h.onViewHistory(job)}
        />
      )}
      <Dropdown
        trigger={["click"]}
        autoFocus
        placement="bottomRight"
        menu={{
          items: [
            { key: "edit", label: t("cronJobs.edit"), disabled: busy },
            ...(!check && h.historyInMenu
              ? [{ key: "history", label: t("cronJobs.executionHistory") }]
              : []),
            {
              key: "delete",
              label: t("cronJobs.delete"),
              disabled: busy,
              danger: true,
            },
          ],
          onClick: ({ key }: { key: string }) => {
            menu.current?.focus();
            if (key === "edit") h.onEdit(job);
            if (key === "history") h.onViewHistory(job);
            if (key === "delete") h.onDelete(job.id);
          },
        }}
      >
        <button
          type="button"
          ref={menu}
          aria-haspopup="menu"
          aria-label={job.name + " · " + t("cronJobs.action")}
          className={styles.mobileMoreBtn}
        >
          <Ellipsis size={16} />
        </button>
      </Dropdown>
    </div>
  );
}
