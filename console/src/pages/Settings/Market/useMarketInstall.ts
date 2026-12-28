import { useCallback, useRef, useState } from "react";
import { operationScope } from "../../../utils/operationScope";
import { parseErrorDetail } from "../../../utils/error";
import api from "../../../api";
import { invalidateSkillCache } from "../../../api/modules/skill";
import type { MarketResult } from "../../../api/modules/market";
import { notifySkillChange } from "../../../utils/skillChangeEvents";

export type InstallTarget = "pool" | "workspace";

export type InstallStatus =
  | "queued"
  | "unverified"
  | "installing"
  | "cancelling"
  | "completed"
  | "failed"
  | "cancelled";

export interface InstallQueueItem {
  id: string;
  result: MarketResult;
  target: InstallTarget;
  agentId?: string;
  agentLabel?: string;
  status: InstallStatus;
  message: string;
  installedName?: string;
  resumeTaskId?: string;
  receipt?: { key: string; owner: string };
  canRelease?: boolean;
}

export interface UseMarketInstallOptions {
  selectedAgent: string;
  onSuccess?: (item: InstallQueueItem) => void;
  onError?: (item: InstallQueueItem, err: unknown) => void;
}

const POLL_MS = 1000;
const TIMEOUT_MS = 90_000;

// Keep a reservation before sending. Never persist URLs, credentials or the queue.
async function receiptKey(item: InstallQueueItem) {
  const { source, slug, version } = item.result;
  const scope = await operationScope(item.agentId!);
  return (
    "qwenpaw:install:v1:" +
    JSON.stringify([scope, source, slug, version || null])
  );
}
function readReceipt(
  key: string,
): { owner: string; taskId?: string } | undefined {
  const raw = localStorage.getItem(key);
  if (raw === null) return;
  const saved = JSON.parse(raw);
  if (
    typeof saved?.owner !== "string" ||
    !saved.owner ||
    (saved.taskId !== undefined && typeof saved.taskId !== "string")
  )
    throw new Error("Invalid receipt");
  return saved;
}
async function locked(
  key: string,
  work: () => Promise<void>,
  blocked: (message: string) => void,
) {
  if (typeof navigator.locks?.request !== "function")
    return blocked("__NO_WEB_LOCKS__");
  return navigator.locks.request(key, { ifAvailable: true }, (lock) =>
    lock ? work() : blocked("__GUARD__"),
  );
}
function failureMessage(error: unknown) {
  const detail: unknown = parseErrorDetail(error);
  if (typeof detail === "string") return detail;
  return error instanceof Error ? error.message : String(error);
}

export function isActive(item: InstallQueueItem) {
  return ["queued", "installing", "cancelling", "unverified"].includes(
    item.status,
  );
}

export function findActive(
  queue: InstallQueueItem[],
  result: MarketResult,
  target: InstallTarget,
  agentId?: string,
) {
  return queue.find(
    (item) =>
      isActive(item) &&
      item.target === target &&
      (target === "pool" || item.agentId === agentId) &&
      item.result.source === result.source &&
      item.result.slug === result.slug &&
      (item.result.version || null) === (result.version || null),
  );
}

export function useMarketInstall(opts: UseMarketInstallOptions) {
  const [queue, setQueueState] = useState<InstallQueueItem[]>([]);
  const queueRef = useRef<InstallQueueItem[]>([]);
  const runningRef = useRef(false);
  const [reveal, setReveal] = useState<{ id: string; focus: boolean }>();
  const selectedAgent = opts.selectedAgent || "default";
  const cancelRunning = useRef<(() => void) | null>(null);

  const setQueue = useCallback((next: InstallQueueItem[]) => {
    queueRef.current = next;
    setQueueState(next);
  }, []);

  const updateItem = useCallback(
    (id: string, patch: Partial<InstallQueueItem>) => {
      const next = queueRef.current.map((it) =>
        it.id === id ? { ...it, ...patch } : it,
      );
      setQueue(next);
    },
    [setQueue],
  );

  const installWorkspace = useCallback(
    async (
      item: InstallQueueItem,
      overrideName: string | undefined,
      key: string,
      owner: string,
      previousTask?: string,
    ) => {
      const agentId = item.agentId;
      if (!agentId) throw new Error("Missing workspace agent");
      const markUnknown = (resumeTaskId?: string) =>
        updateItem(item.id, {
          status: "unverified",
          resumeTaskId,
          message: "",
        });
      let taskId = previousTask;
      if (!taskId) {
        try {
          const response = await api.startHubSkillInstall(
            {
              bundle_url: item.result.source_url,
              provider_key: item.result.source,
              version: item.result.version || undefined,
              enable: true,
              target_name: overrideName,
            },
            agentId,
          );
          if (typeof response?.task_id !== "string" || !response.task_id.trim())
            return markUnknown();
          taskId = response.task_id.trim();
          try {
            if (readReceipt(key)?.owner === owner)
              localStorage.setItem(key, JSON.stringify({ owner, taskId }));
          } catch {
            // The start was accepted. Keep polling with the in-memory receipt
            // even if the browser can no longer persist the identifier.
          }
        } catch (error) {
          // Only definitive rejection permits another start. A missing
          // receipt can mean the server is already installing the skill.
          const status = (error as { status?: number } | null)?.status;
          if (status && [400, 401, 403, 404, 422].includes(status)) throw error;
          return markUnknown();
        }
      }
      const task = { task_id: taskId };
      const startedAt = Date.now();
      // A cancel can arrive before start returns or during an in-flight poll.
      const requestCancel = async () => {
        try {
          return await api.cancelHubSkillInstall(task.task_id, agentId);
        } catch (error) {
          return { error };
        }
      };
      let cancellation: ReturnType<typeof requestCancel> | undefined;
      cancelRunning.current = () => {
        cancellation ??= requestCancel();
      };
      try {
        while (true) {
          if (
            queueRef.current.some(
              (q) => q.id === item.id && q.status === "cancelling",
            )
          ) {
            const response = await (cancellation ??= requestCancel());
            cancellation = undefined;
            if ("error" in response) {
              // The remote task may still be running. Keep its identity reserved.
              updateItem(item.id, {
                status: "installing",
                message: failureMessage(response.error),
              });
            } else if (response.status === "cancelled") {
              updateItem(item.id, { status: "cancelled", message: "" });
              return;
            } else {
              // The task may have completed before the server received cancel.
              updateItem(item.id, { status: "installing" });
            }
          }
          // A failed read says nothing about whether the write succeeded.
          let status;
          try {
            status = await api.getHubSkillInstallStatus(task.task_id, agentId);
          } catch (error) {
            // Expired tasks still require an explicit workspace check.
            const expired =
              (error as { status?: number } | null)?.status === 404;
            markUnknown(expired ? undefined : task.task_id);
            return;
          }
          if (status.status === "completed" && status.result?.installed) {
            const installedName = String(status.result.name || "");
            invalidateSkillCache({ agentId, workspaces: true });
            updateItem(item.id, {
              status: "completed",
              installedName,
              message: installedName,
            });
            notifySkillChange(agentId);
            opts.onSuccess?.({ ...item, status: "completed" });
            return;
          }
          if (status.status === "failed") {
            // Throw with the server's message (already localized
            // upstream when possible). Empty string means installer
            // gave no detail — let the status tag stand alone.
            throw new Error(status.error || "");
          }
          if (status.status === "cancelled") {
            updateItem(item.id, { status: "cancelled", message: "" });
            return;
          }
          if (!cancellation && Date.now() - startedAt > TIMEOUT_MS) {
            updateItem(item.id, { status: "cancelling" });
            const reply = await requestCancel();
            if ("error" in reply) return markUnknown(task.task_id);
            if (reply.status === "completed" || reply.status === "failed") {
              updateItem(item.id, { status: "installing" });
              continue;
            }
            if (reply.status !== "cancelled") return markUnknown(task.task_id);
            updateItem(item.id, {
              status: "failed",
              message: "__TIMED_OUT__",
            });
            return;
          }
          await new Promise((res) => window.setTimeout(res, POLL_MS));
        }
      } finally {
        cancelRunning.current = null;
      }
    },
    [opts, updateItem],
  );

  const installOne = useCallback(
    async (item: InstallQueueItem, overrideName: string | undefined) => {
      updateItem(item.id, {
        status: "installing",
        message: "",
      });
      try {
        if (item.target === "pool") {
          const result = await api.importPoolSkillFromHub({
            bundle_url: item.result.source_url,
            provider_key: item.result.source,
            version: item.result.version || undefined,
            target_name: overrideName,
          });
          if (
            queueRef.current.some(
              (q) => q.id === item.id && q.status === "cancelling",
            )
          ) {
            updateItem(item.id, { status: "cancelled", message: "" });
            return;
          }
          invalidateSkillCache({ pool: true });
          updateItem(item.id, {
            status: "completed",
            installedName: result.name,
            message: result.name,
          });
          opts.onSuccess?.({ ...item, status: "completed" });
        } else {
          const unavailable = (message = "__GUARD__") =>
            updateItem(item.id, {
              status: item.resumeTaskId ? "unverified" : "failed",
              message,
            });
          try {
            const key = await receiptKey(item);
            if (item.receipt && item.receipt.key !== key) return unavailable();
            await locked(
              key,
              async () => {
                const saved = readReceipt(key);
                if (
                  item.resumeTaskId &&
                  (!saved ||
                    saved.owner !== item.receipt?.owner ||
                    (saved.taskId && saved.taskId !== item.resumeTaskId))
                ) {
                  updateItem(item.id, {
                    status: "unverified",
                    message: "__GUARD__",
                    resumeTaskId: undefined,
                    canRelease: true,
                  });
                  return;
                }
                const owner = saved?.owner ?? item.id;
                const receipt = { owner, key };
                if (saved && !saved.taskId && !item.resumeTaskId) {
                  updateItem(item.id, {
                    status: "unverified",
                    receipt,
                    canRelease: true,
                  });
                  return;
                }
                if (!saved) {
                  // Cancellation can arrive while resolving identity or the lock.
                  // Only a fresh start can finish locally without a remote task.
                  const current = queueRef.current.find(
                    (q) => q.id === item.id,
                  );
                  if (current?.status === "cancelling") {
                    updateItem(item.id, { status: "cancelled", message: "" });
                    return;
                  }
                  if (current?.status !== "installing") return;
                  localStorage.setItem(key, JSON.stringify({ owner }));
                }
                if (readReceipt(key)?.owner !== owner) return unavailable();
                updateItem(item.id, {
                  receipt,
                  canRelease: false,
                  resumeTaskId: undefined,
                });
                try {
                  await installWorkspace(
                    item,
                    overrideName,
                    key,
                    owner,
                    saved?.taskId ?? item.resumeTaskId,
                  );
                } catch (error) {
                  if (readReceipt(key)?.owner === owner)
                    localStorage.removeItem(key);
                  updateItem(item.id, {
                    status: "failed",
                    message: failureMessage(error),
                  });
                  opts.onError?.({ ...item, status: "failed" }, error);
                  return;
                }
                const row = queueRef.current.find((q) => q.id === item.id);
                if (row?.status === "unverified") {
                  updateItem(item.id, { canRelease: !row.resumeTaskId });
                } else if (readReceipt(key)?.owner === owner)
                  localStorage.removeItem(key);
              },
              unavailable,
            );
          } catch {
            unavailable();
          }
        }
      } catch (err) {
        const msg = failureMessage(err);
        updateItem(item.id, { status: "failed", message: msg });
        opts.onError?.({ ...item, status: "failed" }, err);
      }
    },
    [installWorkspace, opts, updateItem],
  );

  const runQueue = useCallback(async () => {
    if (runningRef.current) return;
    runningRef.current = true;
    try {
      while (true) {
        const next = queueRef.current.find((it) => it.status === "queued");
        if (!next) break;
        await installOne(next, undefined);
      }
    } finally {
      runningRef.current = false;
    }
  }, [installOne]);

  const enqueue = useCallback(
    (results: MarketResult[], target: InstallTarget, agentLabel?: string) => {
      const next = [...queueRef.current];
      const items = results.map((result) => {
        const existing = findActive(next, result, target, selectedAgent);
        if (existing) {
          setReveal({ id: existing.id, focus: true });
          return existing;
        }
        const item: InstallQueueItem = {
          id: `${Date.now()}:${Math.random()}`,
          result,
          target,
          agentLabel: target === "workspace" ? agentLabel : undefined,
          agentId: target === "workspace" ? selectedAgent : undefined,
          status: "queued",
          message: "",
        };
        next.push(item);
        setReveal({ id: item.id, focus: false });
        return item;
      });
      if (next.length !== queueRef.current.length) {
        setQueue(next);
        void runQueue();
      }
      return items;
    },
    [runQueue, setQueue, selectedAgent],
  );

  const cancel = useCallback(
    (id: string) => {
      const item = queueRef.current.find((q) => q.id === id);
      if (item?.status === "queued" && !item.resumeTaskId)
        updateItem(id, { status: "cancelled", message: "" });
      if (item?.status === "installing") {
        updateItem(id, { status: "cancelling", message: "" });
        cancelRunning.current?.();
      }
    },
    [updateItem],
  );

  const retry = useCallback(
    (id: string, verified = false) => {
      const item = queueRef.current.find((q) => q.id === id);
      if (!item) return;
      if (
        verified &&
        item.status === "unverified" &&
        item.canRelease &&
        item.receipt
      ) {
        const { key, owner } = item.receipt;
        const blocked = (message = "__GUARD__") => updateItem(id, { message });
        void receiptKey(item)
          .then((current) =>
            current !== key
              ? blocked()
              : locked(
                  key,
                  async () => {
                    const saved = readReceipt(key);
                    if (saved?.owner === owner) localStorage.removeItem(key);
                    setQueue(queueRef.current.filter((q) => q.id !== id));
                  },
                  blocked,
                ),
          )
          .catch(() => blocked());
        return;
      }
      if (item.status === "unverified" && item.resumeTaskId) {
        updateItem(id, { status: "queued" });
        setReveal({ id, focus: true });
        void runQueue();
        return;
      }
      if (!["cancelled", "failed"].includes(item.status)) return;
      const existing = findActive(
        queueRef.current,
        item.result,
        item.target,
        item.agentId,
      );
      if (existing) {
        setReveal({ id: existing.id, focus: true });
        return;
      }
      updateItem(id, { status: "queued", message: "" });
      setReveal({ id, focus: true });
      void runQueue();
    },
    [runQueue, updateItem, setQueue],
  );

  const clearFinished = useCallback(
    () => setQueue(queueRef.current.filter(isActive)),
    [setQueue],
  );

  return {
    queue,
    enqueue,
    cancel,
    retry,
    clearFinished,
    reveal,
    selectedAgent,
  };
}

export type MarketInstallController = ReturnType<typeof useMarketInstall>;
