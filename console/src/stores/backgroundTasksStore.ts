import { create } from "zustand";

export type BackgroundTaskStatus = "running" | "done" | "cancelled";

export interface BackgroundTaskRef {
  sessionId: string;
  toolCallId: string;
  runId?: string;
}

export function backgroundTaskKey({
  sessionId,
  runId,
  toolCallId,
}: BackgroundTaskRef): string {
  return JSON.stringify([sessionId, runId ?? null, toolCallId]);
}

export interface BackgroundTask extends BackgroundTaskRef {
  toolName: string;
  startTime: number;
  /** Frozen when status becomes done/cancelled; used for stable duration display. */
  endTime: number | null;
  status: BackgroundTaskStatus;
  /** Last polling attempt could not establish whether the tool is still active. */
  observationFailed?: boolean;
  /** SSE incremental text (may be truncated). */
  liveOutput: string;
  /** Final result text after completion. */
  result: string | null;
}

interface BackgroundTasksState {
  tasks: BackgroundTask[];
  addTask: (
    task: Omit<BackgroundTask, "status" | "liveOutput" | "result" | "endTime">,
  ) => void;
  updateTask: (
    taskKey: string,
    updates: Partial<
      Pick<
        BackgroundTask,
        | "status"
        | "liveOutput"
        | "result"
        | "toolName"
        | "endTime"
        | "observationFailed"
      >
    >,
  ) => void;
  appendLiveOutput: (taskKey: string, chunk: string) => void;
  removeTask: (taskKey: string) => void;
  removeTasks: (taskKeys: string[]) => void;
}

const OUTPUT_MAX = 80_000;

function truncateOutput(text: string): string {
  if (text.length <= OUTPUT_MAX) return text;
  return text.slice(text.length - OUTPUT_MAX);
}

export const useBackgroundTasksStore = create<BackgroundTasksState>((set) => ({
  tasks: [],

  addTask: (task) =>
    set((state) => {
      if (
        state.tasks.some(
          (t) => backgroundTaskKey(t) === backgroundTaskKey(task),
        )
      ) {
        return state;
      }
      return {
        tasks: [
          ...state.tasks,
          {
            ...task,
            status: "running",
            endTime: null,
            liveOutput: "",
            result: null,
          },
        ],
      };
    }),

  updateTask: (taskKey, updates) =>
    set((state) => ({
      tasks: state.tasks.map((t) => {
        if (backgroundTaskKey(t) !== taskKey) return t;
        const next = { ...t, ...updates };
        if (updates.result) next.result = truncateOutput(updates.result);
        const becomingTerminal =
          (updates.status === "done" || updates.status === "cancelled") &&
          t.endTime == null &&
          next.endTime == null;
        if (becomingTerminal) {
          next.endTime = Date.now();
        }
        return next;
      }),
    })),

  appendLiveOutput: (taskKey, chunk) =>
    set((state) => ({
      tasks: state.tasks.map((t) =>
        backgroundTaskKey(t) === taskKey
          ? { ...t, liveOutput: truncateOutput(t.liveOutput + chunk) }
          : t,
      ),
    })),

  removeTask: (taskKey) =>
    set((state) => ({
      tasks: state.tasks.filter((t) => backgroundTaskKey(t) !== taskKey),
    })),

  removeTasks: (taskKeys) =>
    set((state) => {
      if (taskKeys.length === 0) return state;
      const drop = new Set(taskKeys);
      return {
        tasks: state.tasks.filter((t) => !drop.has(backgroundTaskKey(t))),
      };
    }),
}));

export function selectTasksForSession(
  tasks: BackgroundTask[],
  sessionId: string,
): BackgroundTask[] {
  // Empty/pending filter → show nothing (avoid cross-session flash).
  // Tasks with empty sessionId must NOT appear under other sessions.
  if (!sessionId) return [];
  return tasks.filter((t) => t.sessionId === sessionId);
}

export function selectBackgroundTaskSwitchState(
  tasks: BackgroundTask[],
  sessionId: string,
): "running" | "unknown" | undefined {
  const active = selectTasksForSession(tasks, sessionId).filter(
    (task) => task.status === "running",
  );
  if (active.some((task) => !task.observationFailed)) return "running";
  return active.length ? "unknown" : undefined;
}
