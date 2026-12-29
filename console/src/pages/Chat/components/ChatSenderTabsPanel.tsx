import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { message, Tooltip } from "antd";
import {
  Eraser as SparkClearLine,
  CircleAlert as SparkErrorCircleLine,
  Pause as SparkPauseLine,
  Play as SparkPlayFill,
  CircleStop as SparkStopCircleLine,
} from "lucide-react";
import { useTheme } from "../../../contexts/ThemeContext";
import {
  backgroundTaskKey,
  selectTasksForSession,
  useBackgroundTasksStore,
} from "../../../stores/backgroundTasksStore";
import {
  cancelBackgroundTask,
  stopBackgroundTaskWatcher,
} from "../../../hooks/useBackgroundTaskWatcher";
import {
  isQueuePaused,
  type QueueAttachment,
  type QueueItem,
  useMessageQueueStore,
} from "../../../stores/messageQueueStore";
import { getSenderTextareaFromTarget } from "../utils";
import BackgroundTaskPanel from "./BackgroundTaskPanel";
import MessageQueuePanel from "./MessageQueuePanel";

type TabKey = "bg" | "queue";

const EMPTY_QUEUE: QueueItem[] = [];

function canWithdraw(item: QueueItem) {
  return item.hostInput
    ? item.hostInput === "pending" || item.hostInput === "paused"
    : item.status === "pending";
}

interface ChatSenderTabsPanelProps {
  bgSessionId?: string;
  onCancelTask?: typeof cancelBackgroundTask;
  /** Frontend chat/session id used by the message-queue store. */
  queueSessionId: string;
  onWithdraw: (id: string) => Promise<QueueItem | undefined>;
  onDelete: (id: string) => void;
  onEdit: (draft: QueueItem, text: string) => void;
  onUploadDraftFiles?: (id: string, files: File[]) => Promise<void>;
  onRemoveDraftFile: (id: string, file: QueueAttachment) => void;
  onReorder: (items: QueueItem[]) => void;
  onSendInput: (item: QueueItem) => void;
  onClear: () => void;
  onStopAll?: () => void;
  onPauseResume: (action: "pause" | "resume") => void;
}

export default function ChatSenderTabsPanel({
  bgSessionId,
  onCancelTask = cancelBackgroundTask,
  queueSessionId,
  onWithdraw,
  onDelete,
  onEdit,
  onReorder,
  onUploadDraftFiles,
  onRemoveDraftFile,
  onSendInput,
  onClear,
  onStopAll,
  onPauseResume,
}: ChatSenderTabsPanelProps) {
  const { t } = useTranslation();
  const { isDark } = useTheme();
  const tasks = useBackgroundTasksStore((s) => s.tasks);
  const removeTasks = useBackgroundTasksStore((s) => s.removeTasks);
  // Self-subscribe so queue/run-state updates don't invalidate ChatPage options.
  const queueItems =
    useMessageQueueStore((s) => s.queues[queueSessionId]) ?? EMPTY_QUEUE;
  const runState = useMessageQueueStore(
    (s) => s.runStates[queueSessionId] ?? "idle",
  );
  const handoff = useMessageQueueStore((s) => s.handoffs.get(queueSessionId));
  const [collapsed, setCollapsed] = useState(false);
  const [batchBusy, setBatchBusy] = useState(false);
  const [showFinished, setShowFinished] = useState(false);

  const sessionTasks = useMemo(
    () => (bgSessionId ? selectTasksForSession(tasks, bgSessionId) : []),
    [tasks, bgSessionId],
  );
  const runningTasks = useMemo(
    () => sessionTasks.filter((task) => task.status === "running"),
    [sessionTasks],
  );
  const finishedTasks = useMemo(
    () =>
      sessionTasks.filter(
        (task) => task.status === "done" || task.status === "cancelled",
      ),
    [sessionTasks],
  );

  const hasBg = sessionTasks.length > 0;
  const hasQueue = queueItems.length > 0;
  const localQueueCount = queueItems.filter((item) => !item.hostInput).length;
  const clearQueueLabel = t(
    localQueueCount === queueItems.length
      ? "chat.queue.clear"
      : "chat.queue.clearLocal",
  );
  const hasRunningBg = runningTasks.length > 0;
  const isPausedOrError = isQueuePaused(queueItems, runState);

  const [activeTab, setActiveTab] = useState<TabKey>(() =>
    hasRunningBg ? "bg" : hasQueue ? "queue" : hasBg ? "bg" : "queue",
  );

  const panelRef = useRef<HTMLDivElement>(null);
  const [editingDraft, setEditingDraft] = useState<QueueItem>();
  const [uploadingDraftIds, setUploadingDraftIds] = useState<Set<string>>(
    () => new Set(),
  );
  const uploadDraftFiles = async (id: string, files: File[]) => {
    if (!onUploadDraftFiles) return;
    setUploadingDraftIds((pending) => new Set(pending).add(id));
    try {
      await onUploadDraftFiles(id, files);
    } finally {
      setUploadingDraftIds((pending) => {
        const next = new Set(pending);
        next.delete(id);
        return next;
      });
    }
  };
  const pendingWithdrawals = useRef(new Set<string>());
  const [withdrawalBatchIds, setWithdrawalBatchIds] = useState<
    ReadonlySet<string>
  >(new Set());
  const withdrawForEditing = useCallback(
    async (id: string) => {
      if (pendingWithdrawals.current.has(id)) return;
      pendingWithdrawals.current.add(id);
      setWithdrawalBatchIds((current) => new Set(current).add(id));
      try {
        const item = queueItems.find((entry) => entry.id === id);
        const draft = item?.status === "draft" ? item : await onWithdraw(id);
        if (draft) {
          setActiveTab("queue");
          setCollapsed(false);
          setEditingDraft(draft);
        }
      } finally {
        pendingWithdrawals.current.delete(id);
        if (!pendingWithdrawals.current.size) setWithdrawalBatchIds(new Set());
      }
    },
    [onWithdraw, queueItems],
  );

  useEffect(() => {
    if (!hasQueue) return;
    const handleEscape = (event: KeyboardEvent) => {
      if (
        event.key !== "Escape" ||
        event.defaultPrevented ||
        event.isComposing ||
        event.repeat ||
        event.ctrlKey ||
        event.metaKey ||
        event.altKey ||
        event.shiftKey
      )
        return;
      const textarea = getSenderTextareaFromTarget(event.target);
      if (!textarea || !panelRef.current?.parentElement?.contains(textarea))
        return;
      const waiting = [...queueItems]
        .reverse()
        .find(
          (item) =>
            !pendingWithdrawals.current.has(item.id) && canWithdraw(item),
        );
      if (!waiting) return;
      event.preventDefault();
      void withdrawForEditing(waiting.id);
    };
    document.addEventListener("keydown", handleEscape);
    return () => document.removeEventListener("keydown", handleEscape);
  }, [hasQueue, queueItems, withdrawForEditing]);

  useEffect(() => {
    if (activeTab === "bg" && !hasBg && hasQueue) setActiveTab("queue");
    if (activeTab === "queue" && !hasQueue && hasBg) setActiveTab("bg");
  }, [activeTab, hasBg, hasQueue]);

  const handleCancelAll = useCallback(async () => {
    if (runningTasks.length === 0 || batchBusy) return;
    setBatchBusy(true);
    try {
      const results = await Promise.allSettled(
        runningTasks.map((task) => cancelBackgroundTask(task)),
      );
      if (results.some((result) => result.status === "rejected")) return;
      message.info(
        t("tool.control.bgQueue.cancelAllDone", "Cancelled all running tasks"),
      );
    } finally {
      setBatchBusy(false);
    }
  }, [runningTasks, batchBusy, t, onCancelTask]);

  const handleClearFinished = useCallback(() => {
    if (finishedTasks.length === 0 || batchBusy) return;
    for (const task of finishedTasks) {
      stopBackgroundTaskWatcher(backgroundTaskKey(task));
    }
    removeTasks(finishedTasks.map(backgroundTaskKey));
    message.info(
      t("tool.control.bgQueue.clearAllDone", "Cleared completed tasks"),
    );
  }, [finishedTasks, batchBusy, removeTasks, t]);

  if (!hasBg && !hasQueue) return null;

  const borderColor = isDark ? "rgba(255,255,255,0.08)" : "rgba(0,0,0,0.06)";
  const tabInactiveBg = isDark ? "rgba(255,255,255,0.04)" : "rgba(0,0,0,0.03)";
  const tabActiveBg = isDark ? "rgba(255,255,255,0.08)" : "#fff";
  const textColor = isDark ? "#bbb" : "#555";
  const activeText = isDark ? "#eee" : "#222";
  const mutedColor = isDark ? "#888" : "#999";

  const bgBadgeBg = hasRunningBg
    ? isDark
      ? "rgba(250,173,20,0.2)"
      : "rgba(250,173,20,0.15)"
    : isDark
    ? "rgba(114,46,209,0.25)"
    : "rgba(114,46,209,0.12)";
  const bgBadgeColor = hasRunningBg ? "#d48806" : "#722ed1";

  const chipBtnStyle = {
    border: `1px solid ${borderColor}`,
    background: isDark ? "rgba(255,255,255,0.06)" : "rgba(255,255,255,0.9)",
    color: textColor,
    fontSize: 11,
    padding: "2px 10px",
    borderRadius: 999,
    lineHeight: 1,
    height: 24,
    display: "inline-flex" as const,
    alignItems: "center" as const,
    justifyContent: "center" as const,
    gap: 4,
    cursor: "pointer" as const,
  };

  const chipIconStyle = {
    fontSize: 12,
    display: "block" as const,
    flexShrink: 0,
    lineHeight: 1,
  };

  const chipLabelStyle = {
    lineHeight: 1,
    display: "inline-flex" as const,
    alignItems: "center" as const,
  };

  const bgBadgeCount = hasRunningBg
    ? runningTasks.length
    : showFinished && finishedTasks.length > 0
    ? finishedTasks.length
    : null;

  const renderTab = (
    key: TabKey,
    label: string,
    count: number | null,
    badgeBg: string,
    badgeColor: string,
  ) => {
    const active = activeTab === key;
    return (
      <button
        key={key}
        type="button"
        aria-label={key === "queue" ? `${label} ${count}` : undefined}
        aria-expanded={key === "queue" ? active && !collapsed : undefined}
        onClick={() => {
          setCollapsed(key === "queue" && active && !collapsed);
          setActiveTab(key);
        }}
        style={{
          display: "inline-flex",
          alignItems: "center",
          gap: 6,
          border: `1px solid ${borderColor}`,
          borderBottom: active
            ? `1px solid ${tabActiveBg}`
            : `1px solid ${borderColor}`,
          marginBottom: -1,
          borderTopLeftRadius: 6,
          borderTopRightRadius: 6,
          padding: "5px 12px",
          background: active ? tabActiveBg : tabInactiveBg,
          color: active ? activeText : textColor,
          fontSize: 12,
          fontWeight: active ? 600 : 500,
          cursor: "pointer",
          position: "relative",
          zIndex: active ? 1 : 0,
        }}
      >
        <span>{label}</span>
        {count != null && (
          <span
            style={{
              fontSize: 11,
              padding: "0 6px",
              borderRadius: 10,
              background: badgeBg,
              color: badgeColor,
              lineHeight: "16px",
            }}
          >
            {count}
          </span>
        )}
      </button>
    );
  };

  const tabActions =
    activeTab === "bg" && hasBg ? (
      <div style={{ display: "inline-flex", alignItems: "center", gap: 6 }}>
        <label
          style={{
            display: "inline-flex",
            alignItems: "center",
            gap: 4,
            fontSize: 11,
            color: textColor,
            cursor: "pointer",
            userSelect: "none",
            whiteSpace: "nowrap",
          }}
        >
          <input
            type="checkbox"
            checked={showFinished}
            onChange={(e) => setShowFinished(e.target.checked)}
          />
          {t("tool.control.bgQueue.showFinished", "Show completed")}
        </label>
        <button
          type="button"
          disabled={batchBusy || !hasRunningBg}
          onClick={() => void handleCancelAll()}
          style={{
            ...chipBtnStyle,
            opacity: batchBusy || !hasRunningBg ? 0.45 : 1,
            cursor: batchBusy || !hasRunningBg ? "not-allowed" : "pointer",
          }}
        >
          <SparkStopCircleLine
            size="1em"
            style={{ ...chipIconStyle, color: "#ff4d4f" }}
          />
          <span style={chipLabelStyle}>
            {t("tool.control.bgQueue.cancelAll", "Cancel all")}
          </span>
        </button>
        <button
          type="button"
          disabled={batchBusy || finishedTasks.length === 0}
          onClick={handleClearFinished}
          style={{
            ...chipBtnStyle,
            opacity: batchBusy || finishedTasks.length === 0 ? 0.45 : 1,
            cursor:
              batchBusy || finishedTasks.length === 0
                ? "not-allowed"
                : "pointer",
          }}
        >
          <SparkClearLine
            size="1em"
            style={{ ...chipIconStyle, color: mutedColor }}
          />
          <span style={chipLabelStyle}>
            {t("tool.control.bgQueue.clearAll", "Clear completed")}
          </span>
        </button>
      </div>
    ) : activeTab === "queue" && hasQueue ? (
      <div
        style={{
          display: "inline-flex",
          flexWrap: "wrap",
          alignItems: "center",
          gap: 4,
        }}
      >
        {isPausedOrError && runState !== "error" && (
          <span style={{ fontSize: 11, color: "#faad14", marginRight: 2 }}>
            {t("chat.queue.paused")}
          </span>
        )}
        {runState === "error" && (
          <span
            style={{
              display: "inline-flex",
              alignItems: "center",
              gap: 3,
              fontSize: 11,
              color: "#ff4d4f",
              marginRight: 2,
            }}
          >
            <SparkErrorCircleLine
              size="1em"
              style={{ fontSize: 11, display: "block" }}
            />
            {t("chat.queue.sendFailed")}
          </span>
        )}
        <Tooltip
          title={
            isPausedOrError ? t("chat.queue.resume") : t("chat.queue.pause")
          }
          mouseEnterDelay={0.5}
        >
          <button
            type="button"
            onClick={() => onPauseResume(isPausedOrError ? "resume" : "pause")}
            style={chipBtnStyle}
            aria-label={
              isPausedOrError ? t("chat.queue.resume") : t("chat.queue.pause")
            }
          >
            {isPausedOrError ? (
              <SparkPlayFill
                size="1em"
                style={{ ...chipIconStyle, color: "#52c41a" }}
              />
            ) : (
              <SparkPauseLine
                size="1em"
                style={{ ...chipIconStyle, color: "#faad14" }}
              />
            )}
            <span style={chipLabelStyle}>
              {isPausedOrError ? t("chat.queue.resume") : t("chat.queue.pause")}
            </span>
          </button>
        </Tooltip>
        {onStopAll && (
          <button type="button" onClick={onStopAll} style={chipBtnStyle}>
            <SparkStopCircleLine
              size="1em"
              style={{ ...chipIconStyle, color: "#ff4d4f" }}
            />
            <span style={chipLabelStyle}>{t("chat.queue.stopAll")}</span>
          </button>
        )}
        {localQueueCount > 1 && (
          <Tooltip title={clearQueueLabel} mouseEnterDelay={0.5}>
            <button
              type="button"
              onClick={onClear}
              style={chipBtnStyle}
              aria-label={clearQueueLabel}
            >
              <SparkClearLine
                size="1em"
                style={{ ...chipIconStyle, color: mutedColor }}
              />
              <span style={chipLabelStyle}>{clearQueueLabel}</span>
            </button>
          </Tooltip>
        )}
      </div>
    ) : null;

  return (
    <div
      ref={panelRef}
      data-sender-panel
      style={{
        display: "flex",
        flexDirection: "column",
        marginBottom: 4,
        borderRadius: 8,
        background: isDark ? "rgba(255,255,255,0.02)" : "rgba(0,0,0,0.01)",
        border: `1px solid ${borderColor}`,
        overflow: "hidden",
      }}
    >
      <div
        style={{
          display: "flex",
          alignItems: "center",
          gap: 8,
          flexWrap: "wrap",
          padding: "6px 10px 0",
          borderBottom: `1px solid ${borderColor}`,
          background: isDark ? "rgba(0,0,0,0.15)" : "rgba(0,0,0,0.02)",
        }}
      >
        <div
          style={{
            display: "flex",
            alignItems: "flex-end",
            gap: 4,
            flex: "1 1 auto",
            minWidth: 0,
          }}
        >
          {hasQueue &&
            renderTab(
              "queue",
              t("chat.queue.title", "Message queue"),
              queueItems.length,
              isDark ? "rgba(24,144,255,0.2)" : "rgba(24,144,255,0.12)",
              "var(--app-accent-text)",
            )}
          {hasBg &&
            renderTab(
              "bg",
              t("tool.control.bgQueue.title", "Background tasks"),
              bgBadgeCount,
              bgBadgeBg,
              bgBadgeColor,
            )}
        </div>
        {tabActions && (
          <div
            style={{
              display: "flex",
              alignItems: "center",
              maxWidth: "100%",
              paddingBottom: 5,
            }}
          >
            {tabActions}
          </div>
        )}
      </div>

      <div style={{ padding: "8px 12px" }}>
        {activeTab === "bg" && hasBg && (
          <BackgroundTaskPanel
            tasks={showFinished ? sessionTasks : runningTasks}
            hiddenCount={showFinished ? 0 : finishedTasks.length}
            onCancelTask={onCancelTask}
          />
        )}
        {activeTab === "queue" && hasQueue && !collapsed && (
          <MessageQueuePanel
            items={queueItems}
            editingDraft={editingDraft}
            onFinishEdit={() => setEditingDraft(undefined)}
            onWithdraw={withdrawForEditing}
            onDelete={onDelete}
            onEdit={onEdit}
            onUploadDraftFiles={
              onUploadDraftFiles ? uploadDraftFiles : undefined
            }
            onRemoveDraftFile={onRemoveDraftFile}
            uploadingDraftIds={uploadingDraftIds}
            onReorder={onReorder}
            onSendInput={onSendInput}
            handoff={handoff}
            withdrawingIds={withdrawalBatchIds}
          />
        )}
      </div>
    </div>
  );
}
