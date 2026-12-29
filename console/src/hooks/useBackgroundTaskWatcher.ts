/**
 * Tracks offloaded tool calls with polling and opens output SSE on demand.
 * Updates backgroundTasksStore with liveOutput and final status/result.
 */

import { message } from "antd";
import i18n from "../i18n";
import {
  extractOutputText,
  subscribeToolCallStream,
  toolCallsApi,
} from "../api/modules/toolCalls";
import {
  backgroundTaskKey,
  type BackgroundTaskRef,
  useBackgroundTasksStore,
} from "../stores/backgroundTasksStore";
import { resolveBackendSessionId } from "../utils/resolveBackendSessionId";

const POLL_INTERVAL_MS = 3000;

type AbortFn = () => void;

const activeStatusWatchers = new Map<string, AbortFn>();
const activeOutputStreams = new Map<string, AbortFn>();
const fetchingResults = new Set<string>();

function runningTask(key: string) {
  return useBackgroundTasksStore
    .getState()
    .tasks.find(
      (task) => backgroundTaskKey(task) === key && task.status === "running",
    );
}

function chunkToText(payload: unknown): string {
  if (!payload || typeof payload !== "object") return "";
  const p = payload as { data?: unknown; type?: string };
  const data = p.data;
  if (data == null) return "";
  if (typeof data === "string") return data;
  if (typeof data === "object") {
    const d = data as Record<string, unknown>;
    if (typeof d.text === "string") return d.text;
    if (typeof d.content === "string") return d.content;
    // ToolChunk / ToolResponse-like: content may be array of blocks
    if (Array.isArray(d.content)) {
      return d.content
        .map((b) =>
          b &&
          typeof b === "object" &&
          typeof (b as { text?: string }).text === "string"
            ? (b as { text: string }).text
            : "",
        )
        .filter(Boolean)
        .join("");
    }
    try {
      return JSON.stringify(data);
    } catch {
      return "";
    }
  }
  return String(data);
}

async function finishBackgroundTask(
  call: BackgroundTaskRef,
  cancelled: boolean,
): Promise<void> {
  const { sessionId, toolCallId, runId } = call;
  const key = backgroundTaskKey(call);
  stopBackgroundTaskWatcher(key);
  if (fetchingResults.has(key) || !runningTask(key)) return;
  fetchingResults.add(key);
  let resultText = "";
  let status: "done" | "cancelled" = cancelled ? "cancelled" : "done";

  try {
    const output = await toolCallsApi.getOutput(sessionId, toolCallId, runId);
    resultText = extractOutputText(output);
    if (
      output.final_state === "interrupted" ||
      output.final_state === "cancelled"
    ) {
      status = "cancelled";
    }
  } catch {
    // The live output remains available if the tool result has expired.
  } finally {
    fetchingResults.delete(key);
  }

  const task = runningTask(key);
  if (!task) return;
  useBackgroundTasksStore.getState().updateTask(key, {
    status,
    result: resultText || task.liveOutput || null,
  });

  const toolName = task.toolName || toolCallId;
  if (status === "cancelled") {
    message.info(
      i18n.t("tool.control.toast.bgCancelled", {
        tool: toolName,
        defaultValue: `Background tool cancelled: ${toolName}`,
      }),
    );
  } else {
    message.success(
      i18n.t("tool.control.toast.bgComplete", {
        tool: toolName,
        defaultValue: `Background tool complete: ${toolName}`,
      }),
    );
  }
}

function startPolling(call: BackgroundTaskRef): AbortFn {
  const { sessionId, toolCallId, runId } = call;
  const key = backgroundTaskKey(call);
  let stopped = false;
  let inFlight = false;
  const updateObservation = (observationFailed: boolean) => {
    const task = stopped ? undefined : runningTask(key);
    if (!task) return false;
    if (Boolean(task.observationFailed) !== observationFailed) {
      useBackgroundTasksStore.getState().updateTask(key, { observationFailed });
    }
    return true;
  };
  const timer = setInterval(async () => {
    if (stopped || inFlight) return;
    inFlight = true;
    const finishPoll = async (cancelled: boolean) => {
      if (stopped) return;
      await finishBackgroundTask(call, cancelled);
    };
    try {
      const info = await toolCallsApi.getInfo(sessionId, toolCallId, runId);
      if (!updateObservation(false)) return;
      if (info.status === "running" || info.status === "offloaded") {
        return;
      }
      const cancelled =
        info.end_state === "interrupted" || !!info.force_cancelled;
      await finishPoll(cancelled);
    } catch {
      // Confirm absence through the session list before treating the task as completed.
      if (stopped || !runningTask(key)) return;
      try {
        const { items } = await toolCallsApi.list(sessionId);
        if (!updateObservation(false)) return;
        const stillActive = items.some(
          (item) =>
            item.tool_call_id === toolCallId &&
            (item.run_id ?? undefined) === runId,
        );
        if (!stillActive) {
          await finishPoll(false);
        }
      } catch {
        updateObservation(true);
      }
    } finally {
      inFlight = false;
    }
  }, POLL_INTERVAL_MS);

  return () => {
    stopped = true;
    clearInterval(timer);
  };
}

/**
 * Register a task in the background queue and start status polling.
 * Idempotent: safe for both manual offload and system auto-offload.
 *
 * sessionId may be empty on the first turn before the local session resolves.
 * We still enqueue the task so the panel can display it.
 */
export function registerBackgroundTask(
  opts: BackgroundTaskRef & {
    toolName: string;
    startTime?: number;
    /** When true, skip polling and hydrate /output immediately. */
    alreadyCompleted?: boolean;
  },
): void {
  const {
    toolCallId,
    runId,
    toolName,
    startTime = Date.now(),
    alreadyCompleted = false,
  } = opts;
  if (!toolCallId) return;

  const resolvedSessionId = resolveBackendSessionId(opts.sessionId);

  const call = { sessionId: resolvedSessionId, toolCallId, runId };
  useBackgroundTasksStore.getState().addTask({
    ...call,
    toolName: toolName || toolCallId,
    startTime,
  });

  const track = (sessionId: string) => {
    const resolved = { ...call, sessionId };
    if (alreadyCompleted) void finishBackgroundTask(resolved, false);
    else startBackgroundTaskWatcher(resolved);
  };
  if (resolvedSessionId) {
    track(resolvedSessionId);
    return;
  }

  const pendingKey = backgroundTaskKey(call);
  let attempts = 0;
  const timer = setInterval(() => {
    if (!runningTask(pendingKey)) {
      clearInterval(timer);
      return;
    }
    const sessionId = resolveBackendSessionId();
    if (sessionId) {
      const resolvedKey = backgroundTaskKey({ ...call, sessionId });
      useBackgroundTasksStore.setState(({ tasks }) => ({
        tasks: tasks.some((task) => backgroundTaskKey(task) === resolvedKey)
          ? tasks.filter((task) => backgroundTaskKey(task) !== pendingKey)
          : tasks.map((task) =>
              backgroundTaskKey(task) === pendingKey
                ? { ...task, sessionId }
                : task,
            ),
      }));
      track(sessionId);
    }
    if (sessionId || ++attempts >= 20) clearInterval(timer);
  }, 250);
}

/**
 * Start polling an offloaded tool call status. Idempotent per run and call.
 */
function startBackgroundTaskWatcher(call: BackgroundTaskRef): void {
  const key = backgroundTaskKey(call);
  if (
    activeStatusWatchers.has(key) ||
    fetchingResults.has(key) ||
    !runningTask(key)
  ) {
    return;
  }
  activeStatusWatchers.set(key, startPolling(call));
}

/** Open live output for a visible task. Idempotent per run and call. */
export function startBackgroundTaskStream(call: BackgroundTaskRef): void {
  const { sessionId, toolCallId, runId } = call;
  const key = backgroundTaskKey(call);
  if (
    activeOutputStreams.has(key) ||
    fetchingResults.has(key) ||
    !runningTask(key)
  ) {
    return;
  }

  let active = true;
  let transportAbort: AbortFn = () => {};
  const stop = () => {
    active = false;
    transportAbort();
  };

  transportAbort = subscribeToolCallStream(
    sessionId,
    toolCallId,
    {
      onChunk: (payload) => {
        if (!active) return;
        const text = chunkToText(payload);
        if (text) {
          useBackgroundTasksStore.getState().appendLiveOutput(key, text);
        }
      },
      onDone: () => {
        if (!active) return;
        active = false;
        activeOutputStreams.delete(key);
        void finishBackgroundTask(call, false);
      },
      onError: () => {
        if (!active) return;
        active = false;
        activeOutputStreams.delete(key);
      },
    },
    runId,
  );
  activeOutputStreams.set(key, stop);
}

/** Stop live output without changing the task or its status polling. */
export function stopBackgroundTaskStream(key: string): void {
  const abort = activeOutputStreams.get(key);
  if (!abort) return;
  activeOutputStreams.delete(key);
  abort();
}

/** Stop all tracking without changing task status (e.g. row removal). */
export function stopBackgroundTaskWatcher(key: string): void {
  const abort = activeStatusWatchers.get(key);
  if (abort) {
    abort();
    activeStatusWatchers.delete(key);
  }
  stopBackgroundTaskStream(key);
}

/**
 * User cancelled from panel: stop stream, call cancel API, update store.
 * On API failure, resume the watcher so the task is not orphaned.
 */
export async function cancelBackgroundTask(
  call: BackgroundTaskRef,
): Promise<void> {
  const { sessionId, toolCallId, runId } = call;
  const key = backgroundTaskKey(call);
  const sid = (sessionId || "").trim();
  if (!sid) {
    message.error(
      i18n.t(
        "chat.backgroundTasks.cancelFailed",
        "Failed to cancel background task",
      ),
    );
    throw new Error("Missing backend session id for cancel");
  }
  const hadOutputStream = activeOutputStreams.has(key);
  stopBackgroundTaskWatcher(key);
  try {
    await toolCallsApi.cancel(sid, toolCallId, runId);
  } catch (err) {
    startBackgroundTaskWatcher(call);
    if (hadOutputStream) {
      startBackgroundTaskStream(call);
    }
    message.error(
      i18n.t(
        "chat.backgroundTasks.cancelFailed",
        "Failed to cancel background task",
      ),
    );
    throw err;
  }
  const live =
    useBackgroundTasksStore
      .getState()
      .tasks.find((t) => backgroundTaskKey(t) === key)?.liveOutput || "";
  useBackgroundTasksStore.getState().updateTask(key, {
    status: "cancelled",
    result: live || null,
  });
}

/**
 * Stop watchers and drop store rows that do not belong to the given session.
 * Call before hydrating a newly selected session to avoid leaking SSE/poll.
 * Pass an empty session id to tear down every tracked task (e.g. blank "new" chat).
 * Orphan rows with empty sessionId are always treated as stale on switch.
 */
export function stopBackgroundWatchersNotInSession(
  backendSessionId: string,
): void {
  const store = useBackgroundTasksStore.getState();
  const staleIds = !backendSessionId
    ? store.tasks.map(backgroundTaskKey)
    : store.tasks
        .filter((t) => !t.sessionId || t.sessionId !== backendSessionId)
        .map(backgroundTaskKey);
  for (const id of staleIds) {
    stopBackgroundTaskWatcher(id);
  }
  if (staleIds.length > 0) {
    store.removeTasks(staleIds);
  }
}

/**
 * Rehydrate the background task panel from the backend list of still-offloaded
 * tool calls. Idempotent with live registerBackgroundTask paths.
 */
export async function hydrateBackgroundTasksForSession(
  backendSessionId: string,
  signal?: AbortSignal,
): Promise<void> {
  if (!backendSessionId) return;
  try {
    const { items } = await toolCallsApi.list(backendSessionId);
    if (signal?.aborted) return;
    for (const item of items) {
      if (item.status !== "offloaded") continue;
      const elapsedMs = Math.max(0, Math.round((item.elapsed || 0) * 1000));
      registerBackgroundTask({
        sessionId: item.session_id || backendSessionId,
        toolCallId: item.tool_call_id,
        runId: item.run_id ?? undefined,
        toolName: item.tool_name || item.tool_call_id,
        startTime: Date.now() - elapsedMs,
      });
    }
  } catch (err) {
    console.error(
      "[hydrateBackgroundTasksForSession] list failed:",
      backendSessionId,
      err,
    );
  }
}
