import { useContext, useEffect, useId, useRef, useState } from "react";
import {
  ArrowUpRight,
  Clock3,
  Ellipsis,
  Layers,
  Pause,
  Plus,
  Settings,
  Square,
} from "lucide-react";
import { message as notification, Popover } from "antd";
import { useTranslation } from "react-i18next";
import {
  AUTO_OFFLOAD_REMINDER_SECS,
  useToolCallControl,
} from "../../../../hooks/useToolCallControl";
import { controlActionErrorMessage } from "../../../../components/Chat/ToolCards/shared/controlActionError";
import { ToolCallControlContext } from "../../../../components/Chat/ToolCards/shared/ToolCallControlContext";
import { addRouterBasename } from "../../../../utils/navigationMode";
import {
  backgroundTaskStatus,
  type BackgroundTaskState,
} from "../../runtime/backgroundTasks";
import styles from "../ExecutionViewer.module.less";

const EXTENSION_SECONDS = 30;
type Action = "offload" | "cancel" | "keep" | "delay" | "extend";

export default function ConversationToolRowControls({
  id,
  name,
  running,
  task,
  showTitle,
  processOpen,
}: {
  id: string;
  processOpen?: boolean;
  name: string;
  running: boolean;
  task?: BackgroundTaskState;
  showTitle: boolean;
}) {
  const { t } = useTranslation();
  const owner = useContext(ToolCallControlContext);
  const session = owner?.runtimeSessionId ?? "";
  const panelId = useId();
  const control = useToolCallControl(
    session,
    id,
    running && !task,
    name,
    undefined,
    "row",
  );
  const trigger = useRef<HTMLButtonElement>(null);
  const settings = useRef<HTMLAnchorElement>(null);
  const submitted = useRef(false);
  const [pending, setPending] = useState<Action | null>(null);
  const [open, setOpen] = useState(false);
  useEffect(() => {
    if (processOpen === false) setOpen(false);
  }, [processOpen]);
  const [kept, setKept] = useState(false);
  const [offloadError, setOffloadError] = useState<string>();
  if (
    !owner ||
    (!task && (!running || !control.coordinatorRunning || control.isBackground))
  )
    return null;

  const terminating = pending === "offload" || pending === "cancel";
  const locked = pending !== null;
  const autoOffload =
    control.defaultPolicy === "offload" && (control.offloadRemaining ?? 0) > 0;
  const canExtendKill =
    control.killRemaining !== null &&
    control.killRemaining > 0 &&
    (control.maxInternalTimeoutSecs === null ||
      control.elapsed + control.killRemaining + EXTENSION_SECONDS <=
        control.maxInternalTimeoutSecs + 0.01);

  const submit = async (action: Action) => {
    if (submitted.current) return;
    submitted.current = true;
    if (action === "offload") setOffloadError(undefined);
    setPending(action);
    let awaitingStatus = false;
    try {
      if (action === "offload" || action === "cancel") {
        setOpen(false);
        // Acceptance is not a terminal status; the existing poll confirms it.
        await owner.api[action](session, id);
        awaitingStatus = true;
      } else {
        const result =
          action === "keep"
            ? await owner.api.preventOffload(session, id)
            : action === "delay"
            ? await owner.api.extendOffload(session, id, EXTENSION_SECONDS)
            : await owner.api.extendKill(session, id, EXTENSION_SECONDS);
        control.updateRemaining(
          result.offload_remaining,
          result.kill_remaining,
        );
        if (action === "keep" && result.offload_remaining === null)
          setKept(true);
      }
    } catch (error) {
      if (!(error instanceof Error && error.name === "AbortError")) {
        const reason = controlActionErrorMessage(error, t);
        if (action === "offload") setOffloadError(reason);
        else notification.error(reason);
      }
    } finally {
      if (!awaitingStatus) {
        submitted.current = false;
        setPending(null);
      }
    }
  };
  const dismiss = () => {
    setOpen(false);
    trigger.current?.focus({ preventScroll: true });
  };
  const more = t("common.more", "More");
  const title = t("tool.control.row.title");
  const panelOpen = open && processOpen !== false && !terminating && !task;
  const locating = task?.available === true;
  const offloading = pending === "offload" && !task;
  const disabled = task ? !locating : locked;
  const quickLabel = task
    ? t(`tool.control.row.background.${backgroundTaskStatus(task)}`)
    : t(
        offloading ? "tool.control.row.offloading" : "tool.control.row.offload",
      );
  const taskTitle = task && (task.title ?? name);
  const seconds = Math.ceil(control.offloadRemaining ?? 0);
  const reminderLabel = t("tool.control.row.reminder", { seconds });
  const extension = t("tool.control.row.elapsed", {
    seconds: EXTENSION_SECONDS,
  });
  const keepLabel = t("tool.control.keep");
  return (
    <>
      <div className={styles.toolActions}>
        <button
          className={styles.toolOffload}
          type="button"
          aria-disabled={disabled || undefined}
          aria-label={taskTitle ? `${quickLabel} · ${taskTitle}` : undefined}
          title={showTitle ? taskTitle : undefined}
          onClick={(event) => {
            if (disabled) return;
            if (task) {
              event.currentTarget.focus({ preventScroll: true });
              void owner.background?.openOutput(id);
            } else void submit("offload");
          }}
        >
          <Layers size={15} aria-hidden="true" />
          <span
            className={
              taskTitle && showTitle ? styles.toolOffloadText : undefined
            }
            aria-live="polite"
          >
            {(processOpen === undefined || !task) && quickLabel}
            {taskTitle && showTitle && ` · ${taskTitle}`}
          </span>
          {locating && <ArrowUpRight size={13} aria-hidden="true" />}
        </button>
        {!task && (
          <Popover
            trigger="click"
            placement="topRight"
            arrow={false}
            open={panelOpen}
            onOpenChange={setOpen}
            fresh
            destroyOnHidden
            content={
              <>
                {panelOpen && (
                  <section
                    id={panelId}
                    className={styles.toolPopover}
                    role="dialog"
                    aria-label={title}
                    onKeyDown={(event) => {
                      if (event.key === "Escape") {
                        event.preventDefault();
                        event.stopPropagation();
                        dismiss();
                      }
                      if (
                        event.key === "Tab" &&
                        event.shiftKey &&
                        event.target === settings.current
                      ) {
                        event.preventDefault();
                        trigger.current?.focus({ preventScroll: true });
                      }
                    }}
                    onBlur={(event) => {
                      if (
                        event.relatedTarget &&
                        event.relatedTarget !== trigger.current &&
                        !event.currentTarget.contains(event.relatedTarget)
                      )
                        setOpen(false);
                    }}
                  >
                    <header className={styles.toolPopoverHeader}>
                      <h3>{title}</h3>
                      <a
                        ref={settings}
                        href={addRouterBasename(
                          window.location.pathname,
                          "/offload-policy",
                        )}
                        target="_blank"
                        rel="noreferrer"
                        aria-label={t("tool.control.row.settings")}
                        title={t("tool.control.row.settings")}
                      >
                        <Settings size={16} aria-hidden="true" />
                      </a>
                    </header>
                    <dl>
                      <dt>{t("tool.control.row.elapsedLabel")}</dt>
                      <dd>
                        {t("tool.control.row.elapsed", {
                          seconds: Math.floor(control.elapsed),
                        })}
                      </dd>
                      <dt>{t("tool.control.row.defaultPolicy")}</dt>
                      <dd>
                        {t(
                          control.defaultPolicy === "offload"
                            ? "tool.control.row.autoOffload"
                            : "tool.control.row.keepForeground",
                        )}
                      </dd>
                    </dl>
                    {(autoOffload || canExtendKill) && (
                      <div className={styles.toolPopoverActions}>
                        {autoOffload && (
                          <>
                            <button
                              type="button"
                              aria-disabled={locked}
                              onClick={() => void submit("keep")}
                            >
                              <Pause size={15} aria-hidden="true" />
                              {keepLabel}
                            </button>
                            <button
                              type="button"
                              aria-disabled={locked}
                              onClick={() => void submit("delay")}
                            >
                              <Plus size={15} aria-hidden="true" />
                              {t("tool.control.row.delayAction")}
                              <span>{extension}</span>
                            </button>
                          </>
                        )}
                        {canExtendKill && (
                          <button
                            type="button"
                            aria-disabled={locked}
                            onClick={() => void submit("extend")}
                          >
                            <Clock3 size={15} aria-hidden="true" />
                            {t("tool.control.row.extendKill")}
                            <span>{extension}</span>
                          </button>
                        )}
                      </div>
                    )}
                    <div className={styles.toolPopoverActions}>
                      <button
                        className={styles.toolCancel}
                        type="button"
                        aria-disabled={locked}
                        onClick={() => void submit("cancel")}
                      >
                        <Square size={15} aria-hidden="true" />
                        {t("tool.control.row.cancel")}
                      </button>
                    </div>
                  </section>
                )}
              </>
            }
          >
            <button
              ref={trigger}
              type="button"
              disabled={terminating}
              aria-label={more}
              title={more}
              aria-expanded={panelOpen}
              aria-haspopup="dialog"
              aria-controls={panelOpen ? panelId : undefined}
              onKeyDown={(event) => {
                if (!panelOpen) return;
                if (event.key === "Escape") {
                  event.preventDefault();
                  event.stopPropagation();
                  dismiss();
                } else if (
                  event.key === "Tab" &&
                  !event.shiftKey &&
                  settings.current
                ) {
                  event.preventDefault();
                  settings.current.focus({ preventScroll: true });
                }
              }}
            >
              <Ellipsis size={16} aria-hidden="true" />
            </button>
          </Popover>
        )}
      </div>
      {!task && offloadError && (
        <div className={styles.toolOffloadError} role="alert">
          {offloadError}
        </div>
      )}
      {!task && !terminating && control.showOffloadReminder && (
        <div className={styles.toolReminder}>
          <span className={styles.toolTimer} aria-hidden="true">
            <svg viewBox="0 0 36 36">
              <circle cx="18" cy="18" r="15" />
              <circle
                cx="18"
                cy="18"
                r="15"
                pathLength="1"
                strokeDasharray="1"
                strokeDashoffset={1 - seconds / AUTO_OFFLOAD_REMINDER_SECS}
                transform="rotate(-90 18 18)"
              />
            </svg>
          </span>
          <span
            className={styles.toolReminderLabel}
            role="timer"
            aria-label={reminderLabel}
          >
            {reminderLabel}
          </span>
          <div className={styles.toolReminderActions}>
            <button
              type="button"
              aria-disabled={locked}
              onClick={() => void submit("keep")}
            >
              {keepLabel}
            </button>
            <button
              type="button"
              aria-disabled={locked}
              onClick={() => void submit("delay")}
            >
              {t("tool.control.row.delay", { seconds: EXTENSION_SECONDS })}
            </button>
          </div>
        </div>
      )}
      {!task && !terminating && kept && control.offloadRemaining === null && (
        <div className={styles.toolKept} role="status">
          <Pause size={14} aria-hidden="true" />
          {t("tool.control.row.kept")}
        </div>
      )}
    </>
  );
}
