import { buildAuthHeaders } from "../../../api/authHeaders";
import { getApiUrl } from "../../../api/config";
import { chatApi } from "../../../api/modules/chat";
import type { ConversationRef } from "../domain/history";

export interface ConversationSession extends ConversationRef {
  runtimeSessionId: string;
  userId: string;
  channel: string;
}

export interface ExecutionTransport {
  send(
    session: ConversationSession,
    payload: Record<string, unknown>,
    signal: AbortSignal,
  ): Promise<Response>;
  resume(
    session: ConversationSession,
    signal: AbortSignal,
    runId?: string,
  ): Promise<Response>;
  stop(
    session: ConversationSession,
    runId?: string,
    clientId?: string,
  ): Promise<{
    stopped: boolean;
    tool_scope_incomplete?: boolean;
  }>;
  status(
    session: ConversationSession,
    signal: AbortSignal,
  ): Promise<{
    status: "idle" | "running";
    run_id?: string | null;
    private_reply_id?: string;
  }>;
}

/** Only local encoding failures prove that fetch was never called. */
export class PayloadEncodingError extends Error {}

function openStream(
  session: ConversationSession,
  payload: Record<string, unknown>,
  signal: AbortSignal,
  reconnect: boolean,
  runId?: string,
) {
  let body: string;
  try {
    body = JSON.stringify({
      ...payload,
      session_id: session.runtimeSessionId,
      user_id: session.userId,
      channel: session.channel,
      expected_chat_id: session.chatId,
      stream: true,
      reconnect,
    });
  } catch {
    throw new PayloadEncodingError("Cannot encode chat payload");
  }
  const query = new URLSearchParams();
  if (reconnect) query.set("materialized_replay", "1");
  if (reconnect && runId) query.set("expected_run_id", runId);
  return fetch(getApiUrl(`/console/chat${query.size ? `?${query}` : ""}`), {
    method: "POST",
    headers: {
      ...buildAuthHeaders(),
      "Content-Type": "application/json",
      "X-Agent-Id": session.agentId,
    },
    signal,
    body,
  });
}

/** Session routing remains the existing backend tuple, never a chatId alias. */
export const executionTransport: ExecutionTransport = {
  send: (session, payload, signal) =>
    openStream(session, payload, signal, false),
  resume: (session, signal, runId) =>
    openStream(session, {}, signal, true, runId),
  stop: (session, runId, clientId) =>
    runId
      ? chatApi.stopChat(session.chatId, session.agentId, runId)
      : clientId
      ? chatApi.stopChat(session.chatId, session.agentId, undefined, clientId)
      : Promise.resolve({ stopped: false }),
  status: (session, signal) =>
    chatApi.getChatStatus(session.chatId, {
      agentId: session.agentId,
      signal,
      ...(session.channel !== "console" && { replyChannel: session.channel }),
    }),
};
