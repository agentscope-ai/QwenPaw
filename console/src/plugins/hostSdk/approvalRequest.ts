export interface ApprovalRequestOwner {
  agentId: string;
  sessionId: string;
  execute(send: (signal: AbortSignal) => Promise<Response>): Promise<Response>;
}

// A retired ID remains closed to late plugin callbacks until a new view owns it.
const owners = new Map<string, ApprovalRequestOwner | null>();

export function bindApprovalRequest(
  requestId: string,
  owner: ApprovalRequestOwner,
) {
  const binding = Object.freeze({ ...owner });
  owners.set(requestId, binding);
  return () => {
    if (owners.get(requestId) === binding) owners.set(requestId, null);
  };
}

export function getApprovalRequestOwner(init?: RequestInit) {
  if (
    (init?.method ?? "GET").toUpperCase() !== "POST" ||
    typeof init?.body !== "string"
  )
    return;
  let body: unknown;
  try {
    body = JSON.parse(init.body);
  } catch {
    return;
  }
  if (
    !body ||
    typeof body !== "object" ||
    !("request_id" in body) ||
    typeof body.request_id !== "string" ||
    !owners.has(body.request_id)
  )
    return;
  const owner = owners.get(body.request_id);
  if (!owner) throw new Error("审批页面已关闭，请重新打开并核对请求");
  if (!("session_id" in body) || body.session_id !== owner.sessionId)
    throw new Error("审批请求的执行会话不一致");
  return owner;
}
