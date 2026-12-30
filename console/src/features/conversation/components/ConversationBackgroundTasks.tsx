import { taskKey } from "../transport/backgroundTaskHints";
import { createPortal } from "react-dom";
import {
  Check,
  ChevronRight,
  Crosshair,
  Info,
  ListChecks,
  RefreshCw,
} from "lucide-react";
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
  backgroundTaskStatus,
  canCancelBackgroundTask as canCancel,
} from "../runtime/backgroundTasks";
import styles from "./ConversationBackgroundTasks.module.less";

type Owner = ReturnType<typeof createBackgroundTasks>;

export function ConversationBackgroundTasks({
  owner,
  menuSlot,
  moreTrigger,
  onLocateTool,
}: {
  owner: Owner;
  onLocateTool?: (instanceId: string) => boolean;
  menuSlot?: HTMLElement | null;
  moreTrigger?: RefObject<HTMLButtonElement | null>;
}) {
  const { t } = useTranslation();
  const state = useSyncExternalStore(owner.subscribe, owner.getSnapshot);
  const panelId = useId();
  const scopeId = useId();
  const [showScope, setShowScope] = useState(false);
  const pointerTarget = useRef<EventTarget | null>(null);
  const [pointerLocated, setPointerLocated] = useState(false);
  useEffect(() => {
    const trackPointer = (event: PointerEvent) => {
      pointerTarget.current = event.target;
    };
    const trackKeyboard = () => {
      pointerTarget.current = null;
    };
    document.addEventListener("pointerdown", trackPointer, true);
    document.addEventListener("keydown", trackKeyboard, true);
    return () => {
      document.removeEventListener("pointerdown", trackPointer, true);
      document.removeEventListener("keydown", trackKeyboard, true);
    };
  }, []);
  const trigger = useRef<HTMLButtonElement>(null);
  const checkStatus = useRef<HTMLButtonElement>(null);
  // These actions immediately disable their own button. Keep Escape and
  // subsequent keyboard navigation inside the open panel.
  const retainFocus = (button: HTMLButtonElement) => {
    if (button === document.activeElement) checkStatus.current?.focus();
  };
  const output = useRef<HTMLPreElement>(null);
  const panel = useRef<HTMLElement>(null);
  const selectedTrigger = useRef<HTMLButtonElement>(null);
  const returnFocus = useRef<HTMLElement>();
  const [opened, setExpanded] = useState(false);
  const outputId = state.output?.id;
  const expanded = opened || outputId !== undefined;
  const collapse = () => {
    setExpanded(false);
    owner.closeOutput();
  };
  const [showFinished, setShowFinished] = useState(false);
  const [failedCancel, setFailedCancel] = useState<string>();
  const [unlocated, setUnlocated] = useState<string>();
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
        returnFocus.current = undefined;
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
          taskKey(task.info) === state.output?.id,
      );
  // A fulfilled request can still have an ambiguous receipt. Only retain
  // the affected IDs here; the owner decides when each outcome is resolved.
  const batchFailed =
    !batchBusy &&
    running.some(
      ({ info, cancel }) =>
        batchIds?.has(taskKey(info)) &&
        cancel !== "pending" &&
        cancel !== "accepted",
    );
  const cancelFailed = running.some(
    ({ info, cancel }) =>
      taskKey(info) === failedCancel &&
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
    const ids = running.filter(canCancel).map((task) => taskKey(task.info));
    setBatchBusy(true);
    setFailedCancel(undefined);
    const unresolved = running
      .filter(
        ({ info, cancel }) =>
          batchIds?.has(taskKey(info)) && cancel === "unknown",
      )
      .map(({ info }) => taskKey(info));
    setBatchIds(new Set([...unresolved, ...ids]));
    try {
      await Promise.allSettled(ids.map((id) => owner.cancel(id)));
    } finally {
      setBatchBusy(false);
    }
  };
  const title = t("tool.control.bgQueue.title", "后台任务");
  const count = running.length;
  const inMenu = Boolean(menuSlot && !count && !state.error);
  useLayoutEffect(() => {
    if (expanded && inMenu && !outputId)
      checkStatus.current?.focus({ preventScroll: true });
  }, [expanded, inMenu, outputId]);
  useLayoutEffect(() => {
    if (!outputId) return;
    setExpanded(true);
    const active = document.activeElement;
    if (
      active instanceof HTMLElement &&
      active !== document.body &&
      !panel.current?.contains(active)
    ) {
      returnFocus.current = active;
      setPointerLocated(
        pointerTarget.current instanceof Node &&
          active.contains(pointerTarget.current),
      );
      selectedTrigger.current?.focus();
    } else {
      setPointerLocated(false);
    }
  }, [outputId]);
  const button = (
    <button
      type="button"
      ref={trigger}
      title={title}
      aria-label={count ? `${title} · ${count}` : title}
      aria-expanded={expanded}
      aria-controls={expanded ? panelId : undefined}
      onClick={() => {
        if (expanded) collapse();
        else setExpanded(true);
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
        if (pointerLocated) setPointerLocated(false);
        if (expanded && event.key === "Escape") {
          event.stopPropagation();
          const origin = returnFocus.current;
          returnFocus.current = undefined;
          collapse();
          (origin?.isConnected
            ? origin
                .closest("details[data-turn-process]:not([open])")
                ?.querySelector<HTMLElement>(":scope > summary") ?? origin
            : inMenu
            ? moreTrigger?.current
            : trigger.current
          )?.focus({ preventScroll: true });
        }
      }}
      aria-label={t("tool.control.bgQueue.title", "后台任务")}
    >
      {inMenu && menuSlot ? createPortal(button, menuSlot) : button}
      {expanded && (
        <div className={styles.popover} id={panelId}>
          <div className={styles.heading}>
            <div className={styles.titleGroup}>
              <h3>
                {title}
                {count > 0 && (
                  <>
                    {" · "}
                    <span>{count}</span>
                  </>
                )}
              </h3>
              <button
                type="button"
                aria-label={t("chat.backgroundTasks.scopeHelp")}
                aria-expanded={showScope}
                aria-controls={scopeId}
                onClick={() => setShowScope((show) => !show)}
              >
                <Info size={15} aria-hidden="true" />
              </button>
            </div>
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
                      (task) => taskKey(task.info) === state.output?.id,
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
          <p id={scopeId} className={styles.notice} hidden={!showScope}>
            {t("chat.backgroundTasks.scopeNotice")}
          </p>
          {state.unassignedCount > 0 && (
            <p className={styles.notice}>
              {t("chat.backgroundTasks.unassigned", {
                count: state.unassignedCount,
              })}
            </p>
          )}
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
              const id = taskKey(task.info);
              const selected = state.output?.id === id;
              const status = backgroundTaskStatus(task);
              const title = task.title ?? task.info.tool_name;
              const succeeded =
                status === "completed" && task.info.end_state === "success";
              const elapsed =
                status === "running" &&
                !state.error &&
                Number.isFinite(task.info.started_at) &&
                Number.isFinite(task.info.elapsed) &&
                task.info.elapsed >= 0
                  ? Math.floor(task.info.elapsed)
                  : undefined;
              const statusLabel = t(
                status === "unchecked" || status === "cancelled"
                  ? `chat.backgroundTasks.${status}`
                  : `chat.toolStatus.${status}`,
              );
              return (
                <li key={id}>
                  <div className={styles.row}>
                    <button
                      type="button"
                      ref={selected ? selectedTrigger : undefined}
                      aria-expanded={selected}
                      data-pointer-focus={
                        (selected && pointerLocated) || undefined
                      }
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
                      <span>{title}</span>
                    </button>
                    <span className={styles.status} data-status={status}>
                      {succeeded && (
                        <Check
                          size={13}
                          role="img"
                          aria-label={t("chat.backgroundTasks.succeeded")}
                        />
                      )}
                      <span>
                        {statusLabel}
                        {elapsed !== undefined &&
                          ` · ${t("chat.backgroundTasks.elapsed", {
                            seconds: elapsed,
                          })}`}
                      </span>
                    </span>
                    <div className={styles.taskActions}>
                      {onLocateTool &&
                        task.available &&
                        task.info.instance_id && (
                          <button
                            type="button"
                            title={t("chat.backgroundTasks.locateTool")}
                            aria-label={t("chat.backgroundTasks.locateTool")}
                            onClick={() => {
                              if (onLocateTool(task.info.instance_id!)) {
                                setUnlocated(undefined);
                                collapse();
                              } else setUnlocated(id);
                            }}
                          >
                            <Crosshair size={15} aria-hidden="true" />
                          </button>
                        )}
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
                  </div>
                  {unlocated === id && (
                    <p role="status">
                      {t("chat.backgroundTasks.toolOutsideWindow")}
                    </p>
                  )}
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
                        aria-label={title}
                        hidden={
                          !state.output.text &&
                          (state.output.phase === "disconnected" ||
                            state.output.phase === "error")
                        }
                      >
                        {state.output.text ||
                          (state.output.phase === "loading"
                            ? t("common.loading")
                            : state.output.phase === "streaming"
                            ? t("chat.backgroundTasks.waitingOutput")
                            : state.output.phase === "closed"
                            ? t("tool.control.bgQueue.noOutput", "暂无输出")
                            : "")}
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
                              (output.current?.hidden
                                ? selectedTrigger.current
                                : output.current
                              )?.focus({ preventScroll: true });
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
            {count > 1 && (
              <button
                className={styles.cancelAll}
                type="button"
                disabled={batchBusy || !running.some(canCancel)}
                onClick={(event) => {
                  retainFocus(event.currentTarget);
                  void cancelAll();
                }}
              >
                {t("tool.control.bgQueue.cancelAll", "取消全部")}
              </button>
            )}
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
        </div>
      )}
    </section>
  );
}
