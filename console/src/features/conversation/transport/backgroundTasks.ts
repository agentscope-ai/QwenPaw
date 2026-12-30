import { ApiError, request } from "../../../api/request";
import { buildAuthHeaders } from "../../../api/authHeaders";
import { getApiUrl } from "../../../api/config";
import type {
  ToolCallInfo,
  ToolCallListResponse,
  ToolCallOutput,
} from "../../../api/modules/toolCalls";
import type { ConversationSession } from "./execution";
import {
  backgroundTaskHints,
  instanceKey,
  taskKey,
} from "./backgroundTaskHints";
import { consumeConversationStream, discardResponseBody } from "./stream";

export class BackgroundCancelNotSent extends Error {
  readonly cause: unknown;
  constructor(cause: unknown) {
    super("Cancellation not sent");
    this.cause = cause;
  }
}

export function toolInstanceQuery(chatId: string, instanceId?: string) {
  const params = new URLSearchParams({ chat_id: chatId });
  if (instanceId) params.set("instance_id", instanceId);
  return `?${params}`;
}

/** Require local evidence even when the server supplies an execution ID. */
export function createBackgroundTaskTransport(
  session: ConversationSession,
  ownsToolCall: (id: string, toolName?: string) => boolean,
  onConflict?: (id: string) => void,
) {
  const agentId = session.agentId;
  const chatId = session.chatId;
  const sessionId = session.runtimeSessionId;
  const hints = backgroundTaskHints(session);
  const base = `/tool-calls/${encodeURIComponent(sessionId)}`;
  const options = (signal: AbortSignal) => ({
    headers: { "X-Agent-Id": agentId },
    signal,
    cache: "no-store" as const,
    retries: 0,
  });
  // started_at is a server monotonic value, comparable only within this visit.
  // A changed value disproves identity. A match alone never proves ownership.
  const observed = new Map<
    string,
    { name: string; start?: number; instance?: string } | null
  >();
  // A card may only know the provider ID. Background rows additionally
  // carry a server instance and remain addressable after ID reuse.
  const addresses = new Map<string, string>();
  const single = new Map<string, string | null>();
  const rawId = (key: string) => addresses.get(key) ?? key;
  const known = (id: string) => {
    const previous = observed.get(id);
    return !!id && previous !== null && ownsToolCall(rawId(id), previous?.name);
  };
  const cardOwned = (id: string) =>
    single.get(id) !== null &&
    !addresses.has(id) &&
    known(single.get(id) ?? id);
  const belongs = (info: ToolCallInfo) => {
    const id = taskKey(info);
    if (
      info.agent_id !== agentId ||
      info.session_id !== sessionId ||
      (info.chat_id !== undefined && info.chat_id !== chatId) ||
      (info.instance_id !== undefined &&
        (!info.instance_id || info.chat_id !== chatId)) ||
      !ownsToolCall(info.tool_call_id) ||
      observed.get(id) === null
    )
      return false;
    const previous = observed.get(id);
    const { tool_name: name, started_at: start } = info;
    if (typeof name !== "string" || !name) return false;
    if (
      !ownsToolCall(info.tool_call_id, name) ||
      (previous && previous.name !== name) ||
      (previous && previous.instance !== info.instance_id) ||
      (previous?.start !== undefined && previous.start !== start)
    ) {
      observed.set(id, null);
      hints.forget(id);
      onConflict?.(id);
      return false;
    }
    if (start !== undefined && !Number.isFinite(start)) return false;
    const raw = info.tool_call_id;
    if (info.instance_id) addresses.set(id, raw);
    single.set(raw, !single.has(raw) || single.get(raw) === id ? id : null);
    observed.set(id, { name, start, instance: info.instance_id });
    return true;
  };
  const assertKnown = (id: string, signal: AbortSignal) => {
    signal.throwIfAborted();
    if (!agentId || !chatId || !sessionId || !known(id))
      throw new Error("无法确认后台任务属于当前会话");
  };
  const path = (id: string, action: string, instance?: string) =>
    `${base}/${encodeURIComponent(rawId(id))}${action}${toolInstanceQuery(
      chatId,
      instance,
    )}`;

  async function getInfo(id: string, signal: AbortSignal) {
    if (single.get(id) === null) throw new Error("Ambiguous tool instance");
    id = single.get(id) ?? id;
    assertKnown(id, signal);
    const info = await request<ToolCallInfo>(
      path(id, "", observed.get(id)?.instance),
      options(signal),
    );
    assertKnown(id, signal);
    if (
      info.tool_call_id !== rawId(id) ||
      (observed.has(id) && taskKey(info) !== id) ||
      !belongs(info)
    )
      throw new Error("后台任务归属与当前会话不一致");
    return info;
  }

  return {
    forgetFinished: hints.forget,
    clearEvidence: () => {
      observed.clear();
      addresses.clear();
      single.clear();
    },
    ownsToolCall: cardOwned,
    hasEvidence: known,
    async list(signal: AbortSignal, tracked: readonly string[] = []) {
      signal.throwIfAborted();
      if (!agentId || !chatId || !sessionId)
        throw new Error("缺少后台任务的运行身份");
      const result = await request<ToolCallListResponse>(
        base + toolInstanceQuery(chatId),
        options(signal),
      );
      signal.throwIfAborted();
      const items = result.items
        .filter(belongs)
        .filter((item) => known(taskKey(item)));
      const unassignedCount = result.items.length - items.length;
      // Finalization removes the entry from the active list immediately.
      // Detail can still confirm it from the coordinator's short-lived cache.
      const present = new Set(items.map(taskKey));
      const missing = tracked.filter(
        (id) =>
          !present.has(id) &&
          observed.get(id)?.start !== undefined &&
          known(id),
      );
      if (missing.length) {
        const details = await Promise.allSettled(
          missing.map((id) => getInfo(id, signal)),
        );
        signal.throwIfAborted();
        for (const detail of details) {
          if (
            detail.status === "fulfilled" &&
            detail.value.status === "completed" &&
            known(taskKey(detail.value))
          )
            items.push(detail.value);
        }
      }
      hints.remember(items);
      // A reload loses the tracked set. Only query absent, locally owned
      // calls, and never let a saved instance override a live observation.
      const candidates = hints
        .read()
        .filter(
          ({ id, name, instance }) =>
            !present.has(instanceKey(id, instance)) &&
            !observed.has(instanceKey(id, instance)) &&
            ownsToolCall(id, name),
        );
      if (!candidates.length) return { items, unassignedCount };
      const recovered = await Promise.allSettled(
        candidates.map(({ id, instance }) =>
          request<ToolCallInfo>(path(id, "", instance), options(signal)),
        ),
      );
      signal.throwIfAborted();
      recovered.forEach((result, index) => {
        const { id, name, instance } = candidates[index];
        if (result.status === "rejected") {
          if (
            result.reason instanceof ApiError &&
            [404, 409].includes(result.reason.status)
          )
            hints.forget(instanceKey(id, instance));
          return;
        }
        const info = result.value;
        if (
          !observed.has(instanceKey(id, instance)) &&
          Date.now() < candidates[index].expires &&
          info.agent_id === agentId &&
          info.session_id === sessionId &&
          info.chat_id === chatId &&
          info.tool_call_id === id &&
          info.instance_id === instance &&
          info.tool_name === name &&
          info.status === "completed" &&
          info.offload_reason &&
          belongs(info)
        )
          items.push(info);
        else hints.forget(instanceKey(id, instance));
      });
      return { items, unassignedCount };
    },
    getInfo,
    async readStream(
      id: string,
      signal: AbortSignal,
      onChunk: (data: unknown) => void,
      onOpen?: () => void,
    ): Promise<"closed" | "disconnected"> {
      const info = await getInfo(id, signal);
      assertKnown(id, signal);
      const response = await fetch(
        getApiUrl(path(id, "/stream", info.instance_id)),
        {
          ...options(signal),
          headers: { ...buildAuthHeaders(), "X-Agent-Id": agentId },
        },
      );
      if (!response.ok) {
        discardResponseBody(response);
        throw new Error(`后台任务输出请求失败 (${response.status})`);
      }
      let closed = false;
      await consumeConversationStream(
        response,
        signal,
        (event) => {
          assertKnown(id, signal);
          if (closed) return;
          if (event.type === "done") closed = true;
          else if (event.type === "chunk") onChunk(event.data);
        },
        () => {
          assertKnown(id, signal);
          onOpen?.();
        },
      );
      assertKnown(id, signal);
      // A closed output stream still requires getInfo to determine task outcome.
      return closed ? "closed" : "disconnected";
    },
    async getOutput(id: string, signal: AbortSignal) {
      const info = await getInfo(id, signal);
      assertKnown(id, signal);
      const output = await request<ToolCallOutput>(
        path(id, "/output", info.instance_id),
        options(signal),
      );
      assertKnown(id, signal);
      if (output.tool_call_id !== rawId(id))
        throw new Error("后台任务输出身份不一致");
      return output;
    },
    async cancel(id: string, signal: AbortSignal) {
      let info: ToolCallInfo;
      try {
        info = await getInfo(id, signal);
        assertKnown(id, signal);
        if (info.status !== "running" && info.status !== "offloaded")
          throw new Error("Task is no longer running");
      } catch (cause) {
        throw new BackgroundCancelNotSent(cause);
      }
      // Acceptance is not terminal completion; callers must refresh task state.
      return request<{ status: string; tool_call_id: string }>(
        path(id, "/cancel", info.instance_id),
        { ...options(signal), method: "POST" },
      );
    },
  };
}
