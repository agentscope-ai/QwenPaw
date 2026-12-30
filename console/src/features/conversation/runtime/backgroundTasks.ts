import { taskKey } from "../transport/backgroundTaskHints";
import { ApiError } from "../../../api/request";
import {
  extractOutputText,
  type ToolCallInfo,
} from "../../../api/modules/toolCalls";
import {
  conversationActivity,
  type ConversationScope,
  type createActivityGate,
} from "../../conversation-host/activityGate";
import {
  BackgroundCancelNotSent,
  type createBackgroundTaskTransport,
} from "../transport/backgroundTasks";

const OUTPUT_LIMIT = 80_000;

export interface BackgroundTaskState {
  info: ToolCallInfo;
  available: boolean;
  title?: string;
  cancel?: "pending" | "accepted" | "unknown" | "rejected" | "notSent";
  error?: unknown;
}

export function backgroundTaskStatus({
  info,
  available,
}: Pick<BackgroundTaskState, "info" | "available">) {
  if (!available) return "unchecked";
  if (info.status !== "completed") return "running";
  if (info.force_cancelled || info.end_state === "interrupted")
    return "cancelled";
  return info.end_state === "error" ? "failed" : "completed";
}

export function canCancelBackgroundTask(task: BackgroundTaskState) {
  return (
    task.available &&
    ["running", "offloaded"].includes(task.info.status) &&
    (!task.cancel || task.cancel === "rejected" || task.cancel === "notSent")
  );
}

export interface BackgroundTasksSnapshot {
  tasks: readonly BackgroundTaskState[];
  checking: boolean;
  unassignedCount: number;
  error?: unknown;
  output?: {
    id: string;
    text: string;
    truncated: boolean;
    gap: boolean;
    phase: "loading" | "streaming" | "closed" | "disconnected" | "error";
    error?: unknown;
  };
}

/** A page owns tracking; disposing it never sends a backend cancellation. */
export function createBackgroundTasks(
  scope: ConversationScope,
  transport: Pick<
    ReturnType<typeof createBackgroundTaskTransport>,
    "list" | "cancel" | "readStream" | "getOutput"
  > & { forgetFinished?(id: string): void },
  gate: ReturnType<typeof createActivityGate> = conversationActivity,
  toolCount: () => number = () => 0,
  resolveTitle?: (info: ToolCallInfo) => string | undefined,
) {
  const owner = { ...scope };
  let snapshot: BackgroundTasksSnapshot = {
    tasks: [],
    checking: false,
    unassignedCount: 0,
  };
  let disposed = false;
  let observing = true;
  let checkedTools = 0;
  // A foreground call can outlive an idle chat status. It blocks switching
  // without appearing in the background task list or gaining cancel controls.
  let foreground: string[] = [];
  let read: AbortController | undefined;
  let outputRequest: AbortController | undefined;
  let streamId: string | undefined;
  const commands = new Map<string, AbortController>();
  const dismissed = new Set<string>();
  const withdrawn = new Set<string>();
  const listeners = new Set<() => void>();
  const publish = (patch: Partial<BackgroundTasksSnapshot>) => {
    if (disposed) return;
    snapshot = { ...snapshot, ...patch };
    listeners.forEach((listener) => listener());
  };
  const update = (id: string, patch: Partial<BackgroundTaskState>) =>
    publish({
      tasks: snapshot.tasks.map((task) =>
        taskKey(task.info) === id ? { ...task, ...patch } : task,
      ),
    });

  function closeOutput() {
    outputRequest?.abort();
    outputRequest = undefined;
    streamId = undefined;
    publish({ output: undefined });
  }

  async function openOutput(id: string) {
    const matches = snapshot.tasks.filter(
      ({ info }) => taskKey(info) === id || info.tool_call_id === id,
    );
    if (matches.length !== 1) return;
    const [task] = matches;
    id = taskKey(task.info);
    if (disposed || !observing || !task?.available) return;
    const previous = snapshot.output?.id === id ? snapshot.output : undefined;
    // The backend subscription only delivers future chunks. Never join two
    // observations into a single line or imply that missing bytes were replayed.
    const reconnecting = Boolean(previous && task.info.status !== "completed");
    let gap = reconnecting || !!previous?.gap;
    let separate = reconnecting && !!previous?.text;
    let text = previous?.text ?? "";
    let truncated = previous?.truncated ?? false;
    outputRequest?.abort();
    const controller = new AbortController();
    outputRequest = controller;
    streamId = task.info.status === "completed" ? undefined : id;
    const show = (
      phase: NonNullable<BackgroundTasksSnapshot["output"]>["phase"],
      error?: unknown,
    ) => {
      if (outputRequest === controller && !controller.signal.aborted)
        publish({ output: { id, text, truncated, gap, phase, error } });
    };
    show("loading");
    try {
      if (task.info.status !== "completed") {
        const result = await transport.readStream(
          id,
          controller.signal,
          (data) => {
            if (controller.signal.aborted) return;
            const value =
              data && typeof data === "object"
                ? (data as { text?: unknown; content?: unknown })
                : undefined;
            const chunk =
              typeof data === "string"
                ? data
                : typeof value?.text === "string"
                ? value.text
                : typeof value?.content === "string"
                ? value.content
                : Array.isArray(value?.content)
                ? value.content
                    .map((block) =>
                      block && typeof block.text === "string" ? block.text : "",
                    )
                    .join("")
                : "";
            if (!chunk) return;
            const next = separate ? "\n…\n" + chunk : chunk;
            separate = false;
            truncated ||= text.length + next.length > OUTPUT_LIMIT;
            text = (text + next).slice(-OUTPUT_LIMIT);
            show("streaming");
          },
          () => show("streaming"),
        );
        if (controller.signal.aborted) return;
        if (result === "disconnected") {
          show("disconnected");
          return;
        }
      }
      streamId = undefined;
      if (!text) show("loading");
      const output = await transport.getOutput(id, controller.signal);
      if (controller.signal.aborted) return;
      const finalText = extractOutputText(output);
      if (finalText) {
        if (output.is_closed) gap = false;
        truncated = finalText.length > OUTPUT_LIMIT;
        text = finalText.slice(-OUTPUT_LIMIT);
      }
      show(output.is_closed ? "closed" : "disconnected");
      void refresh();
    } catch (error) {
      if (!controller.signal.aborted) show("error", error);
    }
  }

  async function refresh({ verifyMissing = false } = {}) {
    if (disposed || !observing || read || commands.size) return;
    const controller = new AbortController();
    read = controller;
    // Starting a retry cannot restore the previous list's authority. Clearing
    // the error here also dismisses an open abandonment prompt during polling.
    publish({ checking: true });
    try {
      // Probe once when a tracked task disappears, then only on manual retry.
      const tracked = snapshot.tasks
        .filter(
          ({ info, available }) =>
            (available || verifyMissing) &&
            info.status !== "completed" &&
            !withdrawn.has(info.tool_call_id) &&
            !withdrawn.has(taskKey(info)),
        )
        .map(({ info }) => taskKey(info));
      // A list started before a new tool was discovered cannot rule out
      // background work for that tool, even if it finishes afterwards.
      const knownAtStart = toolCount();
      const result = await transport.list(controller.signal, tracked);
      if (disposed || controller.signal.aborted) return;
      checkedTools = knownAtStart;
      // Ownership may have changed after the transport filtered this page.
      const items = result.items.filter(
        (info) =>
          !withdrawn.has(info.tool_call_id) && !withdrawn.has(taskKey(info)),
      );
      foreground = items
        .filter((info) => info.status === "running" && !info.offload_reason)
        .map((info) => info.tool_call_id);
      const incoming = new Map(items.map((info) => [taskKey(info), info]));
      const tasks = snapshot.tasks.map((task): BackgroundTaskState => {
        const info = incoming.get(taskKey(task.info));
        incoming.delete(taskKey(task.info));
        if (!info) {
          // Finalized entries are absent from subsequent active lists.
          // Output requests independently revalidate ownership.
          if (task.info.status === "completed") return task;
          return { ...task, available: false };
        }
        const title = resolveTitle?.(info);
        return {
          ...task,
          info,
          available: true,
          ...(title ? { title } : {}),
          ...(info.status === "completed"
            ? { cancel: undefined, error: undefined }
            : {}),
        };
      });
      for (const info of incoming.values()) {
        // Foreground completions are not background work.
        if (
          !dismissed.has(taskKey(info)) &&
          (info.status === "offloaded" || info.offload_reason)
        ) {
          const title = resolveTitle?.(info);
          tasks.push({ info, available: true, ...(title ? { title } : {}) });
        }
      }
      const selected = tasks.find(
        (task) => taskKey(task.info) === snapshot.output?.id,
      );
      if (snapshot.output && !selected?.available) closeOutput();
      publish({
        tasks,
        error: undefined,
        unassignedCount:
          result.unassignedCount + (result.items.length - items.length),
      });
      // Polling can observe completion before the stream closes or after it disconnects.
      if (
        selected?.info.status === "completed" &&
        streamId === taskKey(selected.info)
      )
        void openOutput(streamId);
    } catch (error) {
      if (!controller.signal.aborted)
        publish({ error: error || new Error("Tool status unavailable") });
    } finally {
      if (read === controller) {
        read = undefined;
        publish({ checking: false });
      }
    }
  }

  return {
    getSnapshot: () => snapshot,
    withdraw(id: string) {
      if (disposed || withdrawn.has(id)) return;
      withdrawn.add(id);
      transport.forgetFinished?.(id);
      for (const { info } of snapshot.tasks) {
        const key = taskKey(info);
        if (info.tool_call_id !== id && key !== id) continue;
        if (snapshot.output?.id === key) closeOutput();
        update(key, { available: false });
      }
      if (foreground.includes(id)) publish({});
    },
    getSwitchState(): "checking" | "running" | "unknown" | undefined {
      if (commands.size) return "running";
      // An earlier empty list cannot establish idle after a failed read.
      // A shared session alone does not associate any tool with this chat.
      if (snapshot.error && toolCount() > withdrawn.size) return "unknown";
      if (!snapshot.error && foreground.some((id) => !withdrawn.has(id)))
        return "running";
      const active = snapshot.tasks.filter(
        (task) => task.info.status !== "completed",
      );
      if (
        active.some(
          (task) =>
            task.available &&
            !snapshot.error &&
            ["running", "offloaded"].includes(task.info.status),
        )
      )
        return "running";
      if (checkedTools !== toolCount())
        return snapshot.error ? "unknown" : "checking";
      if (active.length || foreground.length) return "unknown";
      return undefined;
    },
    subscribe(listener: () => void) {
      listeners.add(listener);
      return () => {
        listeners.delete(listener);
      };
    },
    refresh,
    setObserving(enabled: boolean) {
      observing = enabled;
      if (!enabled) {
        read?.abort();
        read = undefined;
        closeOutput();
        publish({ checking: false });
      }
    },
    openOutput,
    closeOutput,
    async cancel(id: string) {
      const task = snapshot.tasks.find((item) => taskKey(item.info) === id);
      if (disposed || !task || !canCancelBackgroundTask(task))
        throw new Error("后台任务不可取消或取消结果仍待确认");
      const lease = gate.begin(owner, "stop");
      if (!lease) throw new Error("正在切换对话版本，请稍后操作");
      read?.abort();
      read = undefined;
      const controller = new AbortController();
      commands.set(id, controller);
      publish({ checking: false });
      update(id, { cancel: "pending", error: undefined });
      try {
        const result = await transport.cancel(id, controller.signal);
        update(id, {
          cancel:
            result.status === "accepted" &&
            result.tool_call_id === task.info.tool_call_id
              ? "accepted"
              : "unknown",
        });
      } catch (error) {
        const rejected =
          error instanceof ApiError &&
          error.status >= 400 &&
          error.status < 500 &&
          error.status !== 408;
        update(id, {
          cancel:
            error instanceof BackgroundCancelNotSent
              ? "notSent"
              : rejected
              ? "rejected"
              : "unknown",
          error,
        });
        throw error;
      } finally {
        commands.delete(id);
        lease.release();
        void refresh();
      }
    },
    removeFinished() {
      for (const task of snapshot.tasks) {
        if (task.info.status === "completed") {
          dismissed.add(taskKey(task.info));
          transport.forgetFinished?.(taskKey(task.info));
        }
      }
      if (snapshot.output && dismissed.has(snapshot.output.id)) closeOutput();
      publish({
        tasks: snapshot.tasks.filter(
          (task) => task.info.status !== "completed",
        ),
      });
    },
    dispose() {
      disposed = true;
      read?.abort();
      outputRequest?.abort();
      for (const controller of commands.values()) controller.abort();
      listeners.clear();
      // Commands retain their leases until their actual promises settle.
    },
  };
}
