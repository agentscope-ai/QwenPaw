import { ApiError } from "../../../api/request";
import {
  conversationActivity,
  type ConversationScope,
  type createActivityGate,
} from "../../conversation-host/activityGate";
import {
  ApprovalConflictError,
  approvalTransport,
  type ApprovalTarget,
} from "../transport/approval";

export interface ApprovalSnapshot {
  status:
    | "pending"
    | "submitting"
    | "approved"
    | "denied"
    | "resolved"
    | "unavailable"
    | "rejected"
    | "unknown";
  checking: boolean;
  conflict?: boolean | "missing";
  error?: unknown;
}

export class ApprovalExpiredError extends Error {}

/** Owns one approval's commands; its chat scope is local admission, not proof of B08 ownership. */
export function createApprovalDecision(
  scope: ConversationScope,
  approval: ApprovalTarget,
  dependencies: {
    deadline(): number;
    transport?: typeof approvalTransport;
    gate?: ReturnType<typeof createActivityGate>;
  },
) {
  const target = Object.freeze({ ...approval });
  const chat = Object.freeze({ ...scope });
  if (chat.agentId !== target.agentId) {
    throw new Error("审批所属 agent 与当前页面不一致");
  }
  const transport = dependencies.transport ?? approvalTransport;
  const gate = dependencies.gate ?? conversationActivity;
  let snapshot: ApprovalSnapshot = { status: "pending", checking: false };
  let conflictRevision = 0;
  let disposed = false;
  let pluginCanConfirm = false;
  let request: AbortController | undefined;
  const listeners = new Set<() => void>();
  const publish = (patch: Partial<ApprovalSnapshot>) => {
    if (disposed) return;
    snapshot = { ...snapshot, ...patch };
    listeners.forEach((listener) => listener());
  };
  const begin = () => {
    if (disposed || request) throw new Error("审批操作已结束或正在处理中");
    const controller = new AbortController();
    request = controller;
    const lease = gate.begin(chat, "approval");
    if (!lease || controller.signal.aborted) {
      request = undefined;
      lease?.release();
      controller.signal.throwIfAborted();
      throw new Error("正在切换对话版本，请稍后操作");
    }
    return {
      signal: controller.signal,
      finish() {
        request = undefined;
        lease.release();
      },
    };
  };
  const checkDecision = () => {
    if (snapshot.conflict) throw new ApprovalConflictError();
    const deadline = dependencies.deadline();
    if (!Number.isFinite(deadline) || Date.now() >= deadline)
      throw new ApprovalExpiredError("审批已过期");
  };
  const beginDecision = () => {
    const previous = snapshot.status;
    if (!["pending", "rejected"].includes(previous))
      throw new Error("请先核对审批状态，不能重复提交决定");
    checkDecision();
    const operation = begin();
    pluginCanConfirm = false;
    try {
      publish({ status: "submitting", error: undefined });
      // Synchronous subscribers may close the view or flag an identity conflict.
      operation.signal.throwIfAborted();
      checkDecision();
      return operation;
    } catch (error) {
      operation.finish();
      publish({ status: previous, error });
      throw error;
    }
  };
  return {
    reportConflict(reason: true | "missing" = true) {
      conflictRevision++;
      if (snapshot.conflict !== reason) publish({ conflict: reason });
    },
    getSnapshot: () => snapshot,
    subscribe(listener: () => void) {
      listeners.add(listener);
      return () => {
        listeners.delete(listener);
      };
    },
    async executePlugin(send: (signal: AbortSignal) => Promise<Response>) {
      const operation = beginDecision();
      try {
        const response = await send(operation.signal);
        pluginCanConfirm = response.ok;
        // The plugin owns its response schema and signals completion separately.
        publish({
          status:
            response.status === 404 || response.status === 409
              ? "unavailable"
              : response.status >= 400 &&
                response.status < 500 &&
                response.status !== 408
              ? "rejected"
              : "unknown",
        });
        return response;
      } catch (error) {
        publish({ status: "unknown", error });
        throw error;
      } finally {
        operation.finish();
      }
    },
    confirmPluginResolved() {
      if (pluginCanConfirm && !request && snapshot.status === "unknown")
        publish({ status: "resolved", error: undefined });
    },
    async decide(action: "approve" | "deny", rule?: "exact" | "similar") {
      const operation = beginDecision();
      try {
        await transport.decide(target, action, operation.signal, rule);
        publish({ status: action === "approve" ? "approved" : "denied" });
      } catch (error) {
        const code = error instanceof ApiError ? error.status : undefined;
        publish({
          status:
            code === 404 || code === 409
              ? "unavailable"
              : code !== undefined && code >= 400 && code < 500 && code !== 408
              ? "rejected"
              : "unknown",
          error,
        });
        throw error;
      } finally {
        operation.finish();
      }
    },
    async check() {
      if (
        ["approved", "denied", "resolved", "unavailable"].includes(
          snapshot.status,
        )
      ) {
        throw new Error("审批已结束，无需再次核对");
      }
      const operation = begin();
      const revision = conflictRevision;
      publish({ checking: true, error: undefined });
      try {
        operation.signal.throwIfAborted();
        const pending = await transport.isPending(target, operation.signal);
        if (revision !== conflictRevision) throw new ApprovalConflictError();
        // Absence cannot distinguish approved, denied or expired.
        publish({
          conflict: false,
          status: pending ? "pending" : "unavailable",
        });
        return pending;
      } catch (error) {
        publish({
          error,
          conflict: snapshot.conflict || error instanceof ApprovalConflictError,
        });
        throw error;
      } finally {
        publish({ checking: false });
        operation.finish();
      }
    },
    dispose() {
      disposed = true;
      listeners.clear();
      request?.abort();
      // Keep the lease until the actual promise settles, even after unmount.
    },
  };
}
