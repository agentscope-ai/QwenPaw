import { request } from "../../../api/request";
import type { ApprovalCommandResponse } from "../../../api/modules/commands";

/** Approval identity is not a canonical chat identity; see design limitation B08. */
export interface ApprovalTarget {
  agentId: string;
  rootSessionId: string;
  requestId: string;
  executorId: string;
  sessionId: string;
  toolName: string;
  createdAt: number;
}

interface PendingIdentity {
  request_id: string;
  root_session_id: string;
  owner_agent_id?: string;
  agent_id: string;
  session_id: string;
  tool_name: string;
  created_at: number;
}

export class ApprovalConflictError extends Error {
  constructor() {
    super("审批请求归属与当前操作不一致，请重新核对");
  }
}

export function approvalTarget(row: PendingIdentity): ApprovalTarget {
  return {
    requestId: row.request_id,
    agentId: row.owner_agent_id || row.agent_id,
    rootSessionId: row.root_session_id,
    executorId: row.agent_id,
    sessionId: row.session_id,
    toolName: row.tool_name,
    createdAt: row.created_at,
  };
}

export function matchesApproval(target: ApprovalTarget, row: PendingIdentity) {
  return (
    target.requestId === row.request_id &&
    target.rootSessionId === row.root_session_id &&
    target.agentId === (row.owner_agent_id || row.agent_id) &&
    target.executorId === row.agent_id &&
    target.sessionId === row.session_id &&
    target.toolName === row.tool_name &&
    target.createdAt === row.created_at
  );
}

export const approvalTransport = {
  async isPending(target: ApprovalTarget, signal: AbortSignal) {
    const query = new URLSearchParams({ session_id: target.rootSessionId });
    const { pending_approvals } = await request<{
      pending_approvals: PendingIdentity[];
    }>(`/approval/list?${query}`, {
      headers: { "X-Agent-Id": target.agentId },
      cache: "no-store",
      signal,
      timeout: 10000,
    });
    const pending = pending_approvals.filter(
      (item) => item.request_id === target.requestId,
    );
    if (!pending.length) return false;
    if (pending.length !== 1 || !matchesApproval(target, pending[0]))
      throw new ApprovalConflictError();
    return true;
  },

  async decide(
    target: ApprovalTarget,
    action: "approve" | "deny",
    signal: AbortSignal,
    scope?: "exact" | "similar",
  ) {
    const response = await request<ApprovalCommandResponse>(
      `/approval/${action}`,
      {
        method: "POST",
        headers: { "X-Agent-Id": target.agentId },
        signal,
        timeout: 10000,
        retries: 0,
        body: JSON.stringify({
          request_id: target.requestId,
          session_id: target.rootSessionId,
          scope: action === "approve" ? scope : undefined,
        }),
      },
    );
    if (!response.success) throw new Error(response.message);
    return response;
  },
};
