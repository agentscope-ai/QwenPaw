import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
} from "react";
import { useTranslation } from "react-i18next";
import { ChevronDown } from "lucide-react";
import {
  backgroundTaskKey,
  useBackgroundTasksStore,
  type BackgroundTask,
} from "../../../stores/backgroundTasksStore";
import {
  cancelBackgroundTask,
  startBackgroundTaskStream,
  stopBackgroundTaskStream,
  stopBackgroundTaskWatcher,
} from "../../../hooks/useBackgroundTaskWatcher";
import { message } from "antd";

/** ~3 collapsed rows (bordered ~36px + 6px gaps) so 1–3 items do not overflow. */
const LIST_MAX_HEIGHT_PX = 120;
const SCROLL_EDGE_PX = 1;

function measureListOverflow(el: HTMLElement): {
  canScrollUp: boolean;
  canScrollDown: boolean;
} {
  const { scrollTop, clientHeight, scrollHeight } = el;
  return {
    canScrollUp: scrollTop > SCROLL_EDGE_PX,
    canScrollDown: scrollTop + clientHeight < scrollHeight - SCROLL_EDGE_PX,
  };
}

interface BackgroundTaskPanelProps {
  tasks: BackgroundTask[];
  hiddenCount: number;
  onCancelTask?: typeof cancelBackgroundTask;
}

function formatDuration(startTime: number, endTime: number | null): string {
  const end = endTime ?? Date.now();
  const secs = Math.max(0, Math.floor((end - startTime) / 1000));
  if (secs < 60) return `${secs}s`;
  const m = Math.floor(secs / 60);
  const s = secs % 60;
  return `${m}m ${s}s`;
}

export default function BackgroundTaskPanel({
  tasks,
  hiddenCount,
  onCancelTask = cancelBackgroundTask,
}: BackgroundTaskPanelProps) {
  const { t } = useTranslation();
  const removeTask = useBackgroundTasksStore((s) => s.removeTask);
  const [expandedId, setExpandedId] = useState<string | null>(null);
  const [listOverflow, setListOverflow] = useState({
    canScrollUp: false,
    canScrollDown: false,
  });
  const listRef = useRef<HTMLDivElement>(null);
  const [, setTick] = useState(0);
  const syncListOverflow = useCallback(() => {
    const el = listRef.current;
    if (!el) {
      setListOverflow({
        canScrollUp: false,
        canScrollDown: false,
      });
      return;
    }
    setListOverflow(measureListOverflow(el));
  }, []);

  const hasRunning = tasks.some((task) => task.status === "running");
  useEffect(() => {
    if (!hasRunning) return;
    const id = setInterval(() => setTick((n) => n + 1), 1000);
    return () => clearInterval(id);
  }, [hasRunning]);

  const expandedTask = tasks.find(
    (task) => backgroundTaskKey(task) === expandedId,
  );

  useEffect(() => {
    if (expandedId && !expandedTask) setExpandedId(null);
  }, [expandedId, expandedTask]);

  const expandedToolCallId = expandedTask?.toolCallId;
  const expandedSessionId = expandedTask?.sessionId;
  const expandedRunId = expandedTask?.runId;
  const expandedStatus = expandedTask?.status;

  useEffect(() => {
    if (
      !expandedToolCallId ||
      !expandedSessionId ||
      expandedStatus !== "running"
    ) {
      return;
    }
    const call = {
      sessionId: expandedSessionId,
      toolCallId: expandedToolCallId,
      runId: expandedRunId,
    };
    startBackgroundTaskStream(call);
    return () => stopBackgroundTaskStream(backgroundTaskKey(call));
  }, [expandedToolCallId, expandedSessionId, expandedRunId, expandedStatus]);

  useLayoutEffect(() => {
    syncListOverflow();
    const el = listRef.current;
    if (!el || typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(() => syncListOverflow());
    observer.observe(el);
    for (const child of Array.from(el.children)) {
      observer.observe(child);
    }
    return () => observer.disconnect();
  }, [tasks, syncListOverflow]);

  const handleClose = useCallback(
    async (task: BackgroundTask) => {
      if (task.status === "running") {
        try {
          await onCancelTask(task);
          message.info(
            t("tool.control.toast.cancelled", "Tool call cancelled"),
          );
        } catch {
          // cancelBackgroundTask reports the failure and restores the watcher.
        }
        return;
      }
      stopBackgroundTaskWatcher(backgroundTaskKey(task));
      removeTask(backgroundTaskKey(task));
    },
    [removeTask, t, onCancelTask],
  );

  const borderColor = "var(--app-border-subtle)";
  // Mask colors contribute alpha only; they are not rendered theme colors.
  const listMask =
    listOverflow.canScrollUp && listOverflow.canScrollDown
      ? "linear-gradient(to bottom, transparent, black 20px, black calc(100% - 28px), transparent)"
      : listOverflow.canScrollDown
      ? "linear-gradient(to bottom, black 0, black calc(100% - 28px), transparent)"
      : listOverflow.canScrollUp
      ? "linear-gradient(to bottom, transparent, black 20px, black 100%)"
      : undefined;

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
      <div style={{ position: "relative" }}>
        <div
          ref={listRef}
          onScroll={syncListOverflow}
          style={{
            display: "flex",
            flexDirection: "column",
            gap: 6,
            maxHeight: LIST_MAX_HEIGHT_PX,
            overflowY: "auto",
            WebkitMaskImage: listMask,
            maskImage: listMask,
          }}
        >
          {tasks.length === 0 && (
            <div
              style={{
                fontSize: 12,
                color: "var(--app-text-tertiary)",
                padding: "6px 8px",
              }}
            >
              {hiddenCount > 0
                ? t("tool.control.bgQueue.emptyHiddenFinished", {
                    count: hiddenCount,
                    defaultValue: "{{count}} completed (hidden)",
                  })
                : t("tool.control.bgQueue.emptyRunning", "No running tasks")}
            </div>
          )}
          {tasks.map((task) => {
            const key = backgroundTaskKey(task);
            const isExpanded = expandedId === key;
            const isRunning = task.status === "running";
            const duration = formatDuration(task.startTime, task.endTime);
            const statusText = isRunning
              ? `${t("tool.control.bgQueue.running", "Running")} ${duration}`
              : task.status === "cancelled"
              ? `${t("tool.control.bgQueue.cancelled", "Cancelled")} · ${t(
                  "tool.control.bgQueue.totalDuration",
                  "Total",
                )} ${duration}`
              : `${t("tool.control.bgQueue.doneLabel", "Task completed")} · ${t(
                  "tool.control.bgQueue.totalDuration",
                  "Total",
                )} ${duration}`;
            return (
              <div
                key={key}
                role="button"
                tabIndex={0}
                onClick={() => setExpandedId((id) => (id === key ? null : key))}
                onKeyDown={(e) => {
                  if (e.key === "Enter" || e.key === " ") {
                    e.preventDefault();
                    setExpandedId((id) => (id === key ? null : key));
                  }
                }}
                style={{
                  display: "flex",
                  alignItems: "center",
                  gap: 8,
                  padding: "6px 8px",
                  borderRadius: 6,
                  border: `2px solid ${
                    isExpanded ? "var(--app-accent-border)" : "transparent"
                  }`,
                  background: isExpanded
                    ? "var(--app-accent-soft)"
                    : "var(--app-fill-faint)",
                  cursor: "pointer",
                  fontSize: 12,
                }}
              >
                <span
                  style={{
                    width: 8,
                    height: 8,
                    borderRadius: "50%",
                    background: isRunning
                      ? "var(--app-accent)"
                      : task.status === "cancelled"
                      ? "var(--app-status-idle)"
                      : "var(--app-success)",
                    flexShrink: 0,
                  }}
                />
                <span
                  style={{
                    flex: 1,
                    overflow: "hidden",
                    textOverflow: "ellipsis",
                    whiteSpace: "nowrap",
                    color: "var(--app-text)",
                  }}
                  title={[task.toolName, task.runId, task.toolCallId]
                    .filter(Boolean)
                    .join(" · ")}
                >
                  {task.toolName}
                </span>
                <span
                  style={{
                    color: "var(--app-text-tertiary)",
                    whiteSpace: "nowrap",
                  }}
                >
                  {statusText}
                </span>
                <button
                  type="button"
                  onClick={(e) => {
                    e.stopPropagation();
                    void handleClose(task);
                  }}
                  style={{
                    border: `1px solid ${
                      isRunning ? "var(--app-error-border)" : borderColor
                    }`,
                    background: "transparent",
                    cursor: "pointer",
                    color: isRunning
                      ? "var(--app-error-text)"
                      : "var(--app-text-secondary)",
                    fontSize: 11,
                    padding: "1px 8px",
                    borderRadius: 4,
                    flexShrink: 0,
                    whiteSpace: "nowrap",
                  }}
                >
                  {isRunning
                    ? t("tool.control.bgQueue.cancel", "Cancel")
                    : t("tool.control.bgQueue.remove", "Remove")}
                </button>
              </div>
            );
          })}
        </div>
        {listOverflow.canScrollDown && (
          <div
            style={{
              position: "absolute",
              left: 0,
              right: 0,
              bottom: 0,
              display: "flex",
              alignItems: "center",
              justifyContent: "center",
              gap: 4,
              height: 28,
              fontSize: 11,
              color: "var(--app-text-secondary)",
              pointerEvents: "none",
              background:
                "linear-gradient(to top, var(--app-surface), transparent)",
            }}
          >
            <ChevronDown size={12} aria-hidden />
            {t("tool.control.bgQueue.scrollMore", "Scroll to view more")}
          </div>
        )}
      </div>
      {expandedTask && (
        <pre
          style={{
            margin: 0,
            padding: 8,
            maxHeight: 160,
            overflow: "auto",
            fontSize: 11,
            fontFamily: "ui-monospace, SFMono-Regular, Menlo, monospace",
            whiteSpace: "pre-wrap",
            wordBreak: "break-word",
            background: "var(--app-surface-sunken)",
            border: `1px solid ${borderColor}`,
            borderRadius: 6,
            color: "var(--app-text)",
          }}
        >
          {(expandedTask.status === "running"
            ? expandedTask.liveOutput
            : expandedTask.result || expandedTask.liveOutput) ||
            t("tool.control.bgQueue.noOutput", "No output yet")}
        </pre>
      )}
    </div>
  );
}
