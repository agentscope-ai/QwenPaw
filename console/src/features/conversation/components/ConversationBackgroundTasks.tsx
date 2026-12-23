import { createPortal } from "react-dom";
import { ChevronRight, ListChecks, RefreshCw } from "lucide-react";
import {
  useId,
  type RefObject,
  useLayoutEffect,
  useRef,
  useEffect,
  useState,
  useSyncExternalStore,
} from "react";
import { useTranslation } from "react-i18next";
import {
  type createBackgroundTasks,
  canCancelBackgroundTask as canCancel,
} from "../runtime/backgroundTasks";
import styles from "./ConversationBackgroundTasks.module.less";

type Owner = ReturnType<typeof createBackgroundTasks>;

export function ConversationBackgroundTasks({
  owner,
  menuSlot,
  moreTrigger,
}: {
  owner: Owner;
  menuSlot?: HTMLElement | null;
  moreTrigger?: RefObject<HTMLButtonElement | null>;
}) {
  const { t } = useTranslation();
  const state = useSyncExternalStore(owner.subscribe, owner.getSnapshot);
  const panelId = useId();
  const trigger = useRef<HTMLButtonElement>(null);
  const checkStatus = useRef<HTMLButtonElement>(null);
  // These actions immediately disable their own button. Keep Escape and
  // subsequent keyboard navigation inside the open panel.
  const retainFocus = (button: HTMLButtonElement) => {
    if (button === document.activeElement) checkStatus.current?.focus();
  };
  const output = useRef<HTMLPreElement>(null);
  const panel = useRef<HTMLElement>(null);
  const [expanded, setExpanded] = useState(false);
  const [showFinished, setShowFinished] = useState(false);
  const [failedCancel, setFailedCancel] = useState<string>();
  const [batchIds, setBatchIds] = useState<ReadonlySet<string>>();
  const [batchBusy, setBatchBusy] = useState(false);
  useEffect(() => {
    let stopped = false;
    let polling = false;
    let failures = 0;
    let generation = 0;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const isVisible = () => document.visibilityState !== "hidden";
    const poll = async () => {
      if (stopped || polling || !isVisible()) return;
      polling = true;
      const current = generation;
      try {
        await owner.refresh();
        if (stopped || current !== generation || !isVisible()) return;
        failures = owner.getSnapshot().error ? failures + 1 : 0;
        timer = setTimeout(
          () => {
            timer = undefined;
            void poll();
          },
          Math.min(30_000, 3000 * 2 ** Math.min(failures, 4)),
        );
      } finally {
        if (current === generation) polling = false;
      }
    };
    const wake = () => {
      const visible = isVisible();
      clearTimeout(timer);
      timer = undefined;
      if (!visible) {
        generation += 1;
        polling = false;
      }
      owner.setObserving(visible);
      failures = 0;
      if (visible) void poll();
    };
    wake();
    document.addEventListener("visibilitychange", wake);
    window.addEventListener("focus", wake);
    return () => {
      stopped = true;
      clearTimeout(timer);
      document.removeEventListener("visibilitychange", wake);
      window.removeEventListener("focus", wake);
      owner.setObserving(false);
    };
  }, [owner]);
  useEffect(() => {
    if (!expanded) return;
    const outside = (event: Event) => {
      if (!panel.current?.contains(event.target as Node)) {
        setExpanded(false);
        owner.closeOutput();
      }
    };
    document.addEventListener("pointerdown", outside);
    document.addEventListener("focusin", outside);
    return () => {
      document.removeEventListener("pointerdown", outside);
      document.removeEventListener("focusin", outside);
    };
  }, [expanded, owner]);
  const running = state.tasks.filter(
    (task) => task.info.status !== "completed",
  );
  const finished = state.tasks.filter(
    (task) => task.info.status === "completed",
  );
  const visible = showFinished
    ? state.tasks
    : state.tasks.filter(
        (task) =>
          task.info.status !== "completed" ||
          task.info.tool_call_id === state.output?.id,
      );
  // A fulfilled request can still have an ambiguous receipt. Only retain
  // the affected IDs here; the owner decides when each outcome is resolved.
  const batchFailed =
    !batchBusy &&
    running.some(
      ({ info, cancel }) =>
        batchIds?.has(info.tool_call_id) &&
        cancel !== "pending" &&
        cancel !== "accepted",
    );
  const cancelFailed = running.some(
    ({ info, cancel }) =>
      info.tool_call_id === failedCancel &&
      cancel !== "pending" &&
      cancel !== "accepted" &&
      cancel !== "unknown",
  );
  const cancel = async (id: string) => {
    setFailedCancel(undefined);
    setBatchIds((ids) => {
      if (!ids?.has(id)) return ids;
      const remaining = new Set(ids);
      remaining.delete(id);
      return remaining;
    });
    try {
      await owner.cancel(id);
    } catch {
      setFailedCancel(id);
    }
  };
  const cancelAll = async () => {
    if (batchBusy) return;
    const ids = running.filter(canCancel).map((task) => task.info.tool_call_id);
    setBatchBusy(true);
    setFailedCancel(undefined);
    const unresolved = running
      .filter(
        ({ info, cancel }) =>
          batchIds?.has(info.tool_call_id) && cancel === "unknown",
      )
      .map(({ info }) => info.tool_call_id);
    setBatchIds(new Set([...unresolved, ...ids]));
    try {
      await Promise.allSettled(ids.map((id) => owner.cancel(id)));
    } finally {
      setBatchBusy(false);
    }
  };
  const inMenu = Boolean(menuSlot && !running.length && !state.error);
  useLayoutEffect(() => {
    if (expanded && inMenu) checkStatus.current?.focus({ preventScroll: true });
  }, [expanded, inMenu]);
  const button = (
    <button
      type="button"
      ref={trigger}
      title={t("tool.control.bgQueue.title", "后台任务")}
      aria-label={
        t("tool.control.bgQueue.title", "后台任务") + " · " + running.length
      }
      aria-expanded={expanded}
      aria-controls={expanded ? panelId : undefined}
      onClick={() => {
        setExpanded(!expanded);
        if (expanded) owner.closeOutput();
      }}
    >
      <ListChecks size={18} aria-hidden="true" />
      {running.length > 0 && <span>{running.length}</span>}
      {Boolean(state.error) && !expanded && (
        <span role="alert" aria-label={t("chat.backgroundTasks.queryFailed")}>
          !
        </span>
      )}
    </button>
  );
  return (
    <section
      data-in-menu={inMenu || undefined}
      className={styles.panel}
      ref={panel}
      onKeyDown={(event) => {
        if (expanded && event.key === "Escape") {
          event.stopPropagation();
          setExpanded(false);
          owner.closeOutput();
          (inMenu ? moreTrigger?.current : trigger.current)?.focus();
        }
      }}
      aria-label={t("tool.control.bgQueue.title", "后台任务")}
    >
      {inMenu && menuSlot ? createPortal(button, menuSlot) : button}
      {expanded && (
        <div className={styles.popover} id={panelId}>
          <div className={styles.heading}>
            <strong>{t("tool.control.bgQueue.title")}</strong>
            <label
              onMouseDown={(event) => {
                // Keep focus off the surrounding main until label activation.
                if (event.target === event.currentTarget)
                  event.preventDefault();
              }}
            >
              <input
                type="checkbox"
                checked={showFinished}
                onChange={(event) => {
                  setShowFinished(event.target.checked);
                  if (
                    !event.target.checked &&
                    finished.some(
                      (task) => task.info.tool_call_id === state.output?.id,
                    )
                  )
                    owner.closeOutput();
                }}
              />
              {t("tool.control.bgQueue.showFinished", "显示已完成")}
            </label>
            <button
              type="button"
              ref={checkStatus}
              aria-disabled={state.checking || undefined}
              aria-busy={state.checking}
              aria-label={t("chat.backgroundTasks.checkStatus")}
              title={t("chat.backgroundTasks.checkStatus")}
              onClick={() => {
                if (!state.checking)
                  void owner.refresh({ verifyMissing: true });
              }}
            >
              <RefreshCw size={15} aria-hidden="true" />
            </button>
          </div>
          {Boolean(state.error) && (
            <p role="alert">{t("chat.backgroundTasks.queryFailed")}</p>
          )}
          {batchFailed && (
            <p role="alert">{t("chat.backgroundTasks.batchFailed")}</p>
          )}
          {cancelFailed && (
            <p role="alert">{t("chat.backgroundTasks.cancelFailed")}</p>
          )}
          {!visible.length && (
            <p>
              {t(
                state.checking
                  ? "chat.backgroundTasks.checking"
                  : "chat.backgroundTasks.empty",
              )}
            </p>
          )}
          <ul className={styles.list}>
            {visible.map((task) => {
              const id = task.info.tool_call_id;
              const selected = state.output?.id === id;
              const status = !task.available
                ? t("chat.backgroundTasks.unchecked")
                : task.info.status === "completed"
                ? task.info.force_cancelled ||
                  task.info.end_state === "interrupted"
                  ? t("chat.backgroundTasks.cancelled")
                  : task.info.end_state === "error"
                  ? t("chat.toolStatus.failed")
                  : t("chat.toolStatus.completed")
                : t("chat.toolStatus.running");
              return (
                <li key={id}>
                  <div className={styles.row}>
                    <button
                      type="button"
                      aria-expanded={selected}
                      disabled={!task.available}
                      onClick={() => {
                        if (!selected) void owner.openOutput(id);
                        else {
                          if (!showFinished && task.info.status === "completed")
                            (inMenu
                              ? moreTrigger?.current
                              : trigger.current
                            )?.focus();
                          owner.closeOutput();
                        }
                      }}
                    >
                      <ChevronRight size={15} aria-hidden="true" />
                      <span>{task.info.tool_name}</span>
                    </button>
                    <span>
                      {status}
                      {task.info.status !== "completed" &&
                        Number.isFinite(task.info.elapsed) &&
                        ` · ${t("chat.backgroundTasks.observed", {
                          seconds: Math.max(0, Math.floor(task.info.elapsed)),
                        })}`}
                    </span>
                    {task.info.status !== "completed" && (
                      <button
                        type="button"
                        disabled={!canCancel(task)}
                        onClick={(event) => {
                          retainFocus(event.currentTarget);
                          void cancel(id);
                        }}
                      >
                        {t("tool.control.bgQueue.cancel", "取消")}
                      </button>
                    )}
                  </div>
                  {task.cancel && (
                    <p role="status">
                      {t(`chat.backgroundTasks.cancel.${task.cancel}`)}
                    </p>
                  )}
                  {selected && state.output && (
                    <div>
                      <pre
                        ref={output}
                        className={styles.output}
                        tabIndex={0}
                        aria-label={task.info.tool_name}
                      >
                        {state.output.text ||
                          (state.output.phase === "loading"
                            ? t("common.loading")
                            : t("tool.control.bgQueue.noOutput", "暂无输出"))}
                      </pre>
                      {state.output.gap && (
                        <small>{t("chat.backgroundTasks.outputGap")}</small>
                      )}
                      {state.output.truncated && (
                        <small>{t("chat.backgroundTasks.outputLimit")}</small>
                      )}
                      {(state.output.phase === "disconnected" ||
                        state.output.phase === "error") && (
                        <p role="status">
                          {t("chat.backgroundTasks.outputDisconnected")}
                          <button
                            type="button"
                            onClick={() => {
                              output.current?.focus({ preventScroll: true });
                              void owner.openOutput(id);
                            }}
                          >
                            {t("chat.backgroundTasks.reloadOutput")}
                          </button>
                        </p>
                      )}
                    </div>
                  )}
                </li>
              );
            })}
          </ul>
          <div className={styles.actions}>
            <button
              type="button"
              disabled={batchBusy || !running.some(canCancel)}
              onClick={(event) => {
                retainFocus(event.currentTarget);
                void cancelAll();
              }}
            >
              {t("tool.control.bgQueue.cancelAll", "取消全部")}
            </button>
            <button
              type="button"
              disabled={!finished.length}
              onClick={(event) => {
                retainFocus(event.currentTarget);
                void owner.removeFinished();
              }}
            >
              {t("tool.control.bgQueue.clearAll", "清除已完成")}
            </button>
          </div>
          <p className={styles.notice}>
            {t("chat.backgroundTasks.scopeNotice")}{" "}
            {state.unassignedCount > 0 &&
              t("chat.backgroundTasks.unassigned", {
                count: state.unassignedCount,
              })}
          </p>
        </div>
      )}
    </section>
  );
}
