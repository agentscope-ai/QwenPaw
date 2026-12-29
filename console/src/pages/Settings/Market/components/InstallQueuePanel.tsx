import {
  memo,
  useCallback,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
} from "react";
import { ArrowDownToLine, LoaderCircle, Minus, ChevronUp } from "lucide-react";
import { useTranslation } from "react-i18next";
import layout from "@/components/extensions/ExtensionLayout.module.less";
import {
  findActive,
  isActive,
  type InstallQueueItem,
  type MarketInstallController,
} from "../useMarketInstall";
import { QueueItem } from "./QueueItem";
import styles from "./InstallQueue.module.less";

/** Memoized install queue panel — only re-renders when queue changes */
export const InstallQueuePanel = memo(function InstallQueuePanel({
  queue,
  reveal,
  docked,
  onClearCompleted,
  onCancel,
  onRetry,
}: {
  queue: InstallQueueItem[];
  reveal: MarketInstallController["reveal"];
  docked: boolean;
  onClearCompleted: () => void;
  onCancel: (id: string) => void;
  onRetry: (id: string, verified?: boolean) => void;
}) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  const [expanded, setExpanded] = useState<string>();
  const toggle = useRef<HTMLButtonElement>(null);
  const panel = useRef<HTMLElement>(null);
  const dismissed = useRef(false);
  const active = queue.filter(isActive);
  const waiting = active.filter((q) => q.status === "queued").length;
  const running = active.filter((q) => q.status !== "unverified");
  const unknown = active.length - running.length;
  const failed = queue.filter((q) => q.status === "failed").length;
  const previous = useRef(0);
  const complete = queue.every((q) => q.status === "completed");
  const focusRow = useCallback((id: string) => {
    const row = Array.from(
      panel.current?.querySelectorAll<HTMLElement>("[data-task]") ?? [],
    ).find((el) => el.dataset.task === id);
    row?.focus({ preventScroll: true });
    row?.scrollIntoView?.({ block: "nearest" });
  }, []);
  const collapse = useCallback((restore = false) => {
    dismissed.current = true;
    setOpen(false);
    setExpanded(undefined);
    if (restore) toggle.current?.focus();
  }, []);
  useLayoutEffect(() => {
    if (!reveal?.focus) return;
    setOpen(true);
    const frame = requestAnimationFrame(() => focusRow(reveal.id));
    return () => cancelAnimationFrame(frame);
  }, [reveal, focusRow]);
  useEffect(() => {
    if (docked && failed + unknown > previous.current && !dismissed.current)
      setOpen(true);
    previous.current = failed + unknown;
  }, [failed, unknown, docked]);
  useEffect(() => {
    if (!open) return;
    function outside(e: PointerEvent) {
      if (
        e.target instanceof Element &&
        !panel.current?.contains(e.target) &&
        !e.target.closest(
          `.${layout.skillFilters},.${layout.chips},[role=menu]`,
        )
      )
        collapse();
    }
    document.addEventListener("pointerdown", outside);
    return () => document.removeEventListener("pointerdown", outside);
  }, [open, collapse]);
  useEffect(() => {
    if (!complete || !open || expanded) return;
    const timer = setTimeout(() => {
      if (!panel.current?.matches(":hover,:focus-within")) setOpen(false);
    }, 2200);
    return () => clearTimeout(timer);
  }, [complete, open, expanded]);
  const summary = running.length
    ? t(
        running[0].target === "pool"
          ? "market.importing"
          : "market.status.installing",
      )
    : t(
        failed || unknown
          ? "market.needsAttention"
          : complete
          ? "market.allDone"
          : "market.ended",
      );
  const label = t("market.installQueue");
  return (
    <aside
      className={`${styles.tasks} ${open ? styles.wide : ""}`}
      ref={panel}
      aria-label={label}
      onKeyDown={(e) => {
        if (e.key !== "Escape" || !open || e.defaultPrevented) return;
        e.stopPropagation();
        if (expanded) {
          focusRow(expanded);
          setExpanded(undefined);
        } else collapse(true);
      }}
    >
      <div className={styles.taskhead}>
        <button
          type="button"
          ref={toggle}
          className={styles.toggleQ}
          aria-expanded={open}
          onClick={() => {
            if (open) collapse();
            else {
              dismissed.current = false;
              setOpen(true);
            }
          }}
        >
          {running.length ? (
            <LoaderCircle size={16} className={styles.turn} />
          ) : (
            <ArrowDownToLine size={16} />
          )}
          <strong>{label}</strong>
          {open ? (
            <span>{queue.length}</span>
          ) : (
            <span aria-live="polite">
              {summary}
              {waiting > 0 && ` · ${waiting} ${t("market.status.queued")}`}
            </span>
          )}
          {!!unknown && (
            <em className={styles.pending}>
              {unknown} {t("market.status.unverified")}
            </em>
          )}
          {!!failed && (
            <em>
              {failed} {t("market.status.failed")}
            </em>
          )}
          {!open && <ChevronUp size={14} />}
        </button>
        {open && (
          <>
            {queue.length > active.length && (
              <button
                type="button"
                className={styles.clear}
                onClick={() => {
                  setExpanded(undefined);
                  if (active.length) toggle.current?.focus();
                  else
                    panel.current?.parentElement
                      ?.querySelector<HTMLElement>(
                        '[data-page-header] input:checked, [data-page-header] [aria-selected="true"],[data-page-header] button',
                      )
                      ?.focus();
                  onClearCompleted();
                }}
              >
                {t("market.clearCompleted")}
              </button>
            )}
            <button
              type="button"
              aria-label={t("market.collapseQueue")}
              className={styles.qicon}
              onClick={() => collapse(true)}
            >
              <Minus size={16} />
            </button>
          </>
        )}
      </div>
      {open && (
        <div className={styles.qscroll}>
          {queue.map((q) => (
            <QueueItem
              key={q.id}
              item={q}
              conflict={
                !isActive(q) &&
                !!findActive(queue, q.result, q.target, q.agentId)
              }
              expanded={expanded === q.id}
              onExpand={setExpanded}
              onCancel={onCancel}
              onRetry={onRetry}
            />
          ))}
        </div>
      )}
    </aside>
  );
});
