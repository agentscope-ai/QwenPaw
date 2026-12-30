import { afterEach, expect, it, vi } from "vitest";
import { approvalTransport } from "./approval";

afterEach(() => vi.restoreAllMocks());

const target = {
  agentId: "owner",
  executorId: "child",
  sessionId: "child-session",
  toolName: "execute",
  createdAt: 100,
  rootSessionId: "runtime / shared",
  requestId: "approval-id",
};
const signal = () => new AbortController().signal;
const json = (body: unknown) =>
  new Response(JSON.stringify(body), {
    headers: { "Content-Type": "application/json" },
  });

it("sends the captured approval identity and scope with an explicit owner", async () => {
  const fetch = vi
    .spyOn(globalThis, "fetch")
    .mockImplementation(async () =>
      json({ success: true, message: "resolved" }),
    );
  await approvalTransport.decide(target, "approve", signal(), "similar");
  await approvalTransport.decide(target, "deny", signal(), "similar");
  for (const [, options] of fetch.mock.calls) {
    expect(new Headers(options?.headers).get("X-Agent-Id")).toBe("owner");
  }
  expect(JSON.parse(String(fetch.mock.calls[0][1]?.body))).toEqual({
    request_id: "approval-id",
    session_id: "runtime / shared",
    scope: "similar",
  });
  expect(JSON.parse(String(fetch.mock.calls[1][1]?.body))).toEqual({
    request_id: "approval-id",
    session_id: "runtime / shared",
  });
});

it("checks request identity and owner, including child approvals, without treating absence as approval", async () => {
  const fetch = vi.spyOn(globalThis, "fetch");
  const pending = {
    request_id: target.requestId,
    root_session_id: target.rootSessionId,
    owner_agent_id: target.agentId,
    agent_id: "child",
    session_id: "child-session",
    tool_name: "execute",
    created_at: 100,
  };
  fetch.mockResolvedValueOnce(json({ pending_approvals: [pending] }));
  expect(await approvalTransport.isPending(target, signal())).toBe(true);
  expect(String(fetch.mock.calls[0][0])).toContain(
    `session_id=${encodeURIComponent(target.rootSessionId).replace(
      /%20/g,
      "+",
    )}`,
  );
  expect(fetch.mock.calls[0][1]?.cache).toBe("no-store");
  fetch.mockResolvedValueOnce(json({ pending_approvals: [] }));
  expect(await approvalTransport.isPending(target, signal())).toBe(false);
  fetch.mockResolvedValueOnce(
    json({ pending_approvals: [{ ...pending, owner_agent_id: "other" }] }),
  );
  await expect(approvalTransport.isPending(target, signal())).rejects.toThrow(
    "归属",
  );
});

it("surfaces rejection or uncertain network failure without replaying a decision", async () => {
  const fetch = vi.spyOn(globalThis, "fetch");
  fetch.mockResolvedValueOnce(json({ success: false, message: "expired" }));
  await expect(
    approvalTransport.decide(target, "approve", signal()),
  ).rejects.toThrow("expired");
  fetch.mockRejectedValueOnce(new TypeError("connection lost"));
  await expect(
    approvalTransport.decide(target, "approve", signal()),
  ).rejects.toThrow("connection lost");
  expect(fetch).toHaveBeenCalledTimes(2);
});

it("rejects ambiguous and reassigned approval records regardless of order", async () => {
  const fetch = vi.spyOn(globalThis, "fetch");
  const row = {
    request_id: target.requestId,
    root_session_id: target.rootSessionId,
    owner_agent_id: target.agentId,
    agent_id: "child",
    session_id: "child-session",
    tool_name: "execute",
    created_at: 100,
  };
  const other = { ...row, owner_agent_id: "other" };
  for (const rows of [
    [row, other],
    [other, row],
    [{ ...row, session_id: "another" }],
    [{ ...row, agent_id: "another" }],
    [{ ...row, tool_name: "another" }],
    [{ ...row, created_at: 101 }],
  ]) {
    fetch.mockResolvedValueOnce(json({ pending_approvals: rows }));
    await expect(approvalTransport.isPending(target, signal())).rejects.toThrow(
      "归属",
    );
  }
});
