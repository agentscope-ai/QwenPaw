import { request } from "../../../api/request";
import type { ExtendResult } from "../../../api/modules/toolCalls";
import { conversationActivity } from "../../conversation-host/activityGate";
import {
  type createBackgroundTaskTransport,
  toolInstanceQuery,
} from "../transport/backgroundTasks";
import type { ConversationSession } from "../transport/execution";

/** Commands are admitted and attributed before touching a backend tool. */
export function createToolCallControls(
  session: ConversationSession,
  {
    ownsToolCall,
    getInfo,
  }: Pick<
    ReturnType<typeof createBackgroundTaskTransport>,
    "ownsToolCall" | "getInfo"
  >,
  gate = conversationActivity,
) {
  const scope = { agentId: session.agentId, chatId: session.chatId };
  const runtimeSessionId = session.runtimeSessionId;
  const options = (signal: AbortSignal) => ({
    headers: { "X-Agent-Id": scope.agentId },
    signal,
    cache: "no-store" as const,
    retries: 0,
  });
  async function command<T>(
    id: string,
    action: string,
    signal: AbortSignal,
    body?: Record<string, unknown>,
  ): Promise<T> {
    signal.throwIfAborted();
    if (!scope.agentId || !scope.chatId)
      throw new Error("Missing canonical tool owner");
    const lease = gate.begin(scope, "tool-control");
    if (!lease)
      throw new DOMException("Conversation version is switching", "AbortError");
    try {
      const info = await getInfo(id, signal);
      signal.throwIfAborted();
      if (!ownsToolCall(id))
        throw new Error("Tool no longer belongs to this chat");
      const result = await request<T>(
        `/tool-calls/${encodeURIComponent(
          runtimeSessionId,
        )}/${encodeURIComponent(id)}/${action}${toolInstanceQuery(
          scope.chatId,
          info.instance_id,
        )}`,
        {
          ...options(signal),
          method: "POST",
          ...(body ? { body: JSON.stringify(body) } : {}),
        },
      );
      signal.throwIfAborted();
      return result;
    } finally {
      lease.release();
    }
  }
  return {
    getInfo,
    async getOffloadPolicy(signal: AbortSignal) {
      signal.throwIfAborted();
      const result = await request<{ default_action: string }>(
        "/settings/offload-policy",
        options(signal),
      );
      signal.throwIfAborted();
      return result;
    },
    offload: (id: string, signal: AbortSignal) =>
      command(id, "offload", signal),
    cancel: (id: string, signal: AbortSignal) => command(id, "cancel", signal),
    preventOffload: (id: string, signal: AbortSignal) =>
      command<ExtendResult>(id, "extend-deadline", signal, {
        target: "offload",
        no_deadline: true,
      }),
    extendOffload: (id: string, signal: AbortSignal, seconds = 30) =>
      command<ExtendResult>(id, "extend-deadline", signal, {
        target: "offload",
        seconds,
      }),
    extendKill: (id: string, signal: AbortSignal, seconds = 30) =>
      command<ExtendResult>(id, "extend-deadline", signal, {
        target: "kill",
        seconds,
      }),
  };
}
